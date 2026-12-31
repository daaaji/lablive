import http.client
import io
import json
import os
import sqlite3
import threading
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from lablive.cli import platform
from lablive.core import monitor
from lablive.core.bus import BusWorker
from lablive.core.driver import DriverRegistry
from lablive.core.store import LabStore


class MonitorTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.db = self.home / "lablive.db"
        self.store = LabStore(self.db)
        self.token = "test-only-" * 4

    def start(self):
        server = monitor.MonitorServer(self.db, self.token, port=0)
        self.addCleanup(server.server_close)
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 2)
        self.addCleanup(server.shutdown)
        self.server = server

    def request(self, path="/api/status", method="GET", auth=True, body=None):
        connection = http.client.HTTPConnection(*self.server.server_address, timeout=3)
        try:
            headers = {"Authorization": "Bearer " + self.token} if auth else {}
            connection.request(method, path, body, headers)
            response = connection.getresponse()
            return response.status, dict(response.headers), response.read()
        finally:
            connection.close()

    def test_live_snapshot_and_ended_run(self):
        self.store.create_run("one", "studio_flow", operator="PRIVATE", note="PRIVATE",
                              params={"pin": "PRIVATE"}, instruments={"smu": "PRIVATE"})
        self.store.save_sample("one", "stage", {"temp_c": 24.5, "raw": "PRIVATE", "G": float("nan")})
        self.start()
        status, headers, body = self.request()
        self.assertEqual(status, 200)
        self.assertEqual(headers["Cache-Control"], "no-store")
        self.assertNotIn(b"PRIVATE", body)
        run, = json.loads(body)["runs"]
        self.assertEqual(run["values"], {"temp_c": 24.5})
        self.assertEqual((run["status"], run["sample"]), ("running", 1))
        self.store.save_sample("one", "stage", {"temp_c": 29.9})
        self.server._until = 0
        current, = json.loads(self.request()[2])["runs"]
        self.assertEqual(current["sample"], 2)
        self.assertEqual(current["values"]["temp_c"], 29.9)
        self.store.finish_run("one", "completed", {"shutdown": {"PRIVATE": "verified_off"}},
                              preserve_streams=["stage"])
        self.server._until = 0
        end, = json.loads(self.request()[2])["runs"]
        self.assertEqual(end["values"]["temp_c"], 29.9)
        self.assertEqual(end["status"], "completed")
        self.assertEqual(end["shutdown"], "confirmed")
        self.assertNotIn("PRIVATE", str(end))

    def test_control_requests_never_reach_devices_or_store(self):
        self.store.create_run("one", "studio_flow")
        before = self.store.get_run("one")
        with patch.object(DriverRegistry, "load_all", side_effect=AssertionError) as load, \
                patch.object(BusWorker, "submit", side_effect=AssertionError) as submit, \
                patch.object(platform, "emergency_shutdown", side_effect=AssertionError) as stop, \
                patch.object(LabStore, "_connect", side_effect=AssertionError) as writable:
            self.start()
            for method in ("POST", "PUT", "DELETE", "PATCH", "OPTIONS", "HEAD"):
                status, headers, _ = self.request(method=method, body='{"command":"estop"}')
                self.assertEqual((status, headers["Allow"]), (405, "GET"))
            for path in ("/api/estop", "/run", "/api/status?command=stop", "/lablive.db", "/bench.yaml"):
                self.assertEqual(self.request(path)[0], 404)
            self.assertEqual(self.request(body="control")[0], 400)
            self.assertEqual(self.request()[0], 200)
            for call in (load, submit, stop, writable):
                call.assert_not_called()
        self.assertEqual(self.store.get_run("one"), before)
        self.assertFalse(self.store.list_audit_logs())

    def test_login_and_asset_allowlist(self):
        self.start()
        self.assertEqual(self.request(auth=False)[0], 401)
        self.assertEqual(self.request("/api/status?token=" + self.token, auth=False)[0], 404)
        for route in ("/", "/monitor.css", "/monitor.js"):
            status, headers, body = self.request(route, auth=False)
            self.assertEqual(status, 200)
            self.assertIn("frame-ancestors 'none'", headers["Content-Security-Policy"])
            self.assertNotIn(self.token.encode(), body)
            self.assertNotIn("Access-Control-Allow-Origin", headers)
        self.token = "invalid"
        self.assertEqual(self.request()[0], 401)

    def test_database_read_only_even_without_query_only(self):
        original = sqlite3.connect

        def read_only(*args, **kwargs):
            conn = original(*args, **kwargs)
            self.assertEqual(conn.execute("PRAGMA query_only").fetchone()[0], 0)
            with self.assertRaises(sqlite3.OperationalError):
                conn.execute("CREATE TABLE forbidden(n)")
            return conn

        with patch.object(sqlite3, "connect", side_effect=read_only):
            self.assertFalse(monitor.snapshot(self.db)["runs"])
        missing = self.home / "missing.db"
        with self.assertRaises(sqlite3.OperationalError):
            monitor.snapshot(missing)
        self.assertFalse(missing.exists())

    def test_limits_and_failed_shutdown(self):
        self.store.create_run("active", "studio_flow")
        for i in range(13):
            self.store.create_run(str(i), "studio_flow")
            self.store.finish_run(str(i), "failed", {"shutdown": {"smu": "unverified"},
                                                    "error": "PRIVATE"})
        runs = monitor.snapshot(self.db)["runs"]
        self.assertEqual(len(runs), 12)
        self.assertEqual(runs[0]["id"], "active")
        self.assertEqual(runs[1]["shutdown"], "unconfirmed")
        self.assertNotIn("PRIVATE", str(runs))

    def test_cli_no_plugins_and_no_token_logging(self):
        with patch.object(platform.config, "_home", str(self.home)), \
                patch.object(platform.common, "_utf8_console"), \
                patch.dict(os.environ, {"LABLIVE_MONITOR_TOKEN": self.token}), \
                patch.object(platform, "_init_env", side_effect=AssertionError), \
                patch.object(monitor.MonitorServer, "serve_forever") as serve, \
                redirect_stdout(io.StringIO()) as output, redirect_stderr(io.StringIO()):
            self.assertEqual(platform.main(["monitor", "--port", "0"]), 0)
            serve.assert_called_once()
            self.assertNotIn(self.token, output.getvalue())
            self.assertEqual(platform.main(["monitor", "--sim"]), 1)
            self.assertFalse((self.home / "sim").exists())

    def test_ctrl_c_closes_monitor_cleanly(self):
        with patch.object(platform.config, "_home", str(self.home)), \
                patch.object(platform.common, "_utf8_console"), \
                patch.dict(os.environ, {"LABLIVE_MONITOR_TOKEN": self.token}), \
                patch.object(monitor.MonitorServer, "serve_forever", autospec=True,
                             side_effect=KeyboardInterrupt) as serve, \
                redirect_stdout(io.StringIO()) as output, redirect_stderr(io.StringIO()) as errors:
            self.assertEqual(platform.main(["monitor", "--port", "0"]), 0)
            server = serve.call_args.args[0]
            self.assertEqual(server.socket.fileno(), -1)
            self.assertIn("모니터를 종료합니다.", output.getvalue())
            self.assertEqual(errors.getvalue(), "")

    def test_unavailable_database_and_recovery(self):
        self.start()
        self.server._until = 0
        with patch.object(monitor, "snapshot", side_effect=sqlite3.OperationalError("PRIVATE")):
            status, _, body = self.request()
            self.assertEqual(status, 503)
            self.assertNotIn(b"PRIVATE", body)
        self.assertEqual(self.request()[0], 200)

    def test_partial_sample_and_large_series(self):
        self.store.create_run("partial", "studio_flow")
        self.store.save_sample("partial", "light", {"power_W": 0.125, "lambda_nm": 510})
        self.store.finish_run("partial", "aborted", {"error": "PRIVATE"})
        self.store.create_run("large", "studio_flow")
        self.store.add_series("large", "wave", ["temp_c", "blob"], [[25, "x" * 600000]])
        large, partial = monitor.snapshot(self.db)["runs"]
        self.assertFalse(large["values"])
        self.assertEqual(partial["values"], {"power_W": 0.125, "lambda_nm": 510})
        self.assertEqual(partial["status"], "aborted")

    def test_remote_requires_tls(self):
        for args in ({"bind": "0.0.0.0"}, {"bind": "192.0.2.1"}, {"cert": "only.pem"}, {"key": "key.pem"}):
            with self.subTest(args=args), self.assertRaisesRegex(ValueError, "cert"):
                monitor.MonitorServer(self.db, self.token, port=0, **args)
        with self.assertRaises(ValueError):
            monitor.MonitorServer(self.db, "short", port=0)
