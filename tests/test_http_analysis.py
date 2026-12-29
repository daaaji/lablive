import json
import multiprocessing
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from extras.iv_analyzer import analyze, response
from lablive.core.driver import DriverRegistry
from lablive.core.flow import FlowEngine, FlowGraph, FlowGroup, WorkflowExecutor, offline_iv_flow
from lablive.core.modes import ModeRegistry
from lablive.core.safety import LimitsStore
from lablive.core.store import LabStore


def stalled_process(pipe):
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            pipe.send("received")
            threading.Event().wait(10)

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        pipe.send(server.server_port)
        server.serve_forever()


class TestHttpAnalysis(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.store = LabStore(self.root / "runs.db")
        self.drivers = DriverRegistry().load_all()
        self.modes = ModeRegistry().load_all()
        self.graph = offline_iv_flow()
        for key in ("iv", "sweep"):
            self.graph.nodes[key].config["driver"] = "keithley2400"
        node = self.graph.nodes["analysis"]
        node.outputs.append("found")
        node.config["expr"] = "abs_V = abs(meas_V)\nfound = abs(iv.meas_I_A) >= 0.0005"
        self.cfg = node.config
        self.graph.add_group(FlowGroup("gate", "Gate", order=2, loop_mode="if",
                                       while_expr="analysis.found == 1"))
        sweep = self.graph.nodes["sweep"]
        sweep.group_id = "gate"
        sweep.config["param_bindings"] = {"segments": {
            "start": "analysis.abs_V - 0.1", "stop": "analysis.abs_V + 0.1",
            "points": 5, "min": -1, "max": 1}}
        self.samples = [dict(meas_V=0.1, meas_I_A=0.0001), dict(meas_V=-0.5, meas_I_A=0.001)]

        def measure(ctx):
            for sample in self.samples:
                ctx.emit(dict(sample, private_data="must not leave"))
            return {}

        for mode, fn in [("iv_sweep", measure), ("voltage_segment_sweep", lambda ctx: {})]:
            p = patch.object(self.modes.get("keithley2400", mode), "run", side_effect=fn)
            self.output = p.start()
            self.addCleanup(p.stop)

    def executor(self):
        g = FlowGraph.from_dict(self.graph.to_dict())
        return WorkflowExecutor(g, FlowEngine(g), self.drivers, self.modes, self.store,
                                LimitsStore(self.root / "limits.json", defaults=self.drivers.limits_defaults()),
                                self.root / "bench.yaml", log=lambda _: None)

    def enable(self, port, timeout=3):
        self.cfg["http_analysis"] = dict(port=port, timeout_s=timeout)

    def serve(self, reply):
        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = reply(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
                try:
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(json.dumps(body).encode())
                except OSError:
                    pass

            def log_message(self, *args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.enable(server.server_port)

    def test_process_parity_and_unavailable(self):
        child = subprocess.Popen([sys.executable, "-B", "extras/iv_analyzer.py", "--port", "0"],
                                 stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        self.addCleanup(child.stdout.close)
        self.addCleanup(child.wait, timeout=5)
        self.addCleanup(child.kill)
        port = int(child.stdout.readline())
        for current in (0.001, 0.0001):
            self.samples[-1]["meas_I_A"] = current
            self.cfg.pop("http_analysis", None)
            local = self.executor()
            _, baseline, _ = local.execute(sim=True)
            self.enable(port)
            rid, result, status = self.executor().execute(sim=True)
            self.assertEqual(status, "completed")
            entry = self.store.get_run(rid)["summary"]["http_analysis"][0]
            self.assertEqual(entry["samples"], 2)
            self.assertEqual(entry["values"], analyze(self.samples))
            saved = [r for r in self.store.get_analysis(rid) if r["node_id"] == "analysis"]
            self.assertEqual([r["values"] for r in saved], [entry["values"]])
            local_values = {k: local.engine.variables.resolve("analysis", k) for k in entry["values"]}
            self.assertEqual(entry["values"], local_values)
            self.assertEqual(result["branch_results"], baseline["branch_results"])
            self.assertEqual(result.get("applied_params"), baseline.get("applied_params"))
        self.assertEqual(self.output.call_count, 2)
        child.kill()
        child.wait(timeout=5)
        with self.assertRaisesRegex(RuntimeError, "HTTP_FAILED"):
            self.executor().execute(sim=True)
        self.assertEqual(self.output.call_count, 2)

    def test_killed_during_request(self):
        ctx = multiprocessing.get_context("spawn")
        reader, writer = ctx.Pipe(False)
        self.addCleanup(reader.close)
        child = ctx.Process(target=stalled_process, args=(writer,), daemon=True)
        child.start()
        writer.close()
        self.addCleanup(child.join, 5)
        self.addCleanup(child.kill)
        self.assertTrue(reader.poll(5))
        self.enable(reader.recv(), 8)
        with ThreadPoolExecutor(1) as pool:
            future = pool.submit(self.executor().execute, sim=True)
            self.assertTrue(reader.poll(4))
            self.assertEqual(reader.recv(), "received")
            child.kill()
            with self.assertRaisesRegex(RuntimeError, "HTTP_FAILED"):
                future.result(timeout=3)
        self.output.assert_not_called()

    def test_replay_within_run_and_fresh_samples(self):
        seen = []

        def replay(req):
            seen.append(req)
            return response(seen[0])

        self.serve(replay)
        self.graph.groups["measure"].repeat = 2
        with self.assertRaisesRegex(RuntimeError, "INVALID_RESPONSE"):
            self.executor().execute(sim=True)
        self.assertEqual(seen[0]["run_id"], seen[1]["run_id"])
        self.assertNotEqual(seen[0]["request_id"], seen[1]["request_id"])
        self.assertEqual(seen[1]["samples"], self.samples)
        self.output.assert_not_called()

    @patch.dict(os.environ, {"QT_QPA_PLATFORM": "offscreen"})
    @patch("lablive.config._home", None)
    def test_studio_invalid_http_requires_explicit_repair(self):
        try:
            from PySide6.QtWidgets import QApplication, QCheckBox, QLabel, QPushButton
            from lablive.core.studio import StudioWindow
        except ImportError as exc:
            self.skipTest(str(exc))
        app = QApplication.instance() or QApplication([])
        win = StudioWindow(home=str(self.root), sim=True)
        try:
            for bad, choice in [("bad", "HTTP 기본값으로 다시 설정"),
                                ({"port": 0, "timeout_s": 3}, "내부 수식 사용")]:
                self.cfg["http_analysis"] = bad
                graph = FlowGraph.from_dict(self.graph.to_dict())
                win.load_graph(graph)
                win._rebuild_inspector("analysis")
                form = win.insp_layout.itemAt(0).widget()
                buttons = {b.text(): b for b in form.findChildren(QPushButton)}
                checkbox = next(c for c in form.findChildren(QCheckBox) if "HTTP" in c.text())
                self.assertFalse(checkbox.isChecked())
                self.assertFalse(buttons["수식 적용"].isEnabled())
                self.assertTrue(any("HTTP 설정 오류" in s.text() for s in form.findChildren(QLabel)))
                buttons[choice].click()
                cfg = graph.nodes["analysis"].config
                self.assertEqual(cfg["http_analysis"], bad)
                buttons["수식 적용"].click()
                if choice.startswith("HTTP"):
                    self.assertEqual(cfg["http_analysis"], {"port": 8765, "timeout_s": 3})
                else:
                    self.assertNotIn("http_analysis", cfg)
        finally:
            win.close()
            app.processEvents()

    def test_contract_preflight(self):
        for cfg in ({"port": 80, "timeout_s": 1, "host": "example.com"},
                    {"port": True, "timeout_s": 1}, {"port": 1, "timeout_s": 0}):
            self.cfg["http_analysis"] = cfg
            with patch("lablive.core.bench.resolve_devices") as resolve:
                with self.assertRaisesRegex(ValueError, "HTTP"):
                    self.executor().execute(sim=True)
                resolve.assert_not_called()

    def test_missing_earlier_field_does_not_send_partial_series(self):
        self.enable(8765)
        del self.samples[0]["meas_I_A"]
        with patch("lablive.core.http_analysis._post") as post:
            with self.assertRaisesRegex(RuntimeError, "MISSING"):
                self.executor().execute(sim=True)
            post.assert_not_called()
        self.output.assert_not_called()

    def test_http_preview_change_before_open(self):
        self.enable(8765)
        plan = self.graph.compile_plan(self.modes).snapshot()
        self.enable(8766)
        with patch("lablive.core.bench.resolve_devices") as resolve:
            with self.assertRaisesRegex(ValueError, "미리보기"):
                self.executor().execute(sim=True, expected_plan=plan)
            resolve.assert_not_called()

    def test_invalid_response_replay_and_limits(self):
        requests = []

        def reply(req):
            requests.append(req)
            obj = response(req)
            mutate(obj)
            return obj

        self.serve(reply)
        for mutate in [lambda r: r.update(api_version=2), lambda r: r.update(run_id="old"),
                       lambda r: r.update(request_id="old"), lambda r: r["values"].pop("found"),
                       lambda r: r["outputs"]["abs_V"].update(unit="mV"),
                       lambda r: r["values"].update(abs_V=float("nan")),
                       lambda r: r["values"].update(abs_V=True),
                       lambda r: r["values"].update(command="ON")]:
            with self.assertRaisesRegex(RuntimeError, "INVALID_RESPONSE"):
                self.executor().execute(sim=True)
        mutate = lambda r: r["values"].update(abs_V=20)
        with self.assertRaisesRegex(RuntimeError, "INVALID_PARAMETER"):
            self.executor().execute(sim=True)
        self.assertEqual(len(set(r["request_id"] for r in requests)), len(requests))
        self.assertTrue(all(r["samples"] == self.samples for r in requests))
        self.output.assert_not_called()

    def test_timeout_and_estop_discard_late_result(self):
        entered, release = threading.Event(), threading.Event()

        def slow(req):
            entered.set()
            release.wait(8)
            return response(req)

        self.serve(slow)
        self.addCleanup(release.set)
        self.cfg["http_analysis"]["timeout_s"] = 0.1
        with self.assertRaisesRegex(RuntimeError, "TIMEOUT"):
            self.executor().execute(sim=True)
        self.cfg["http_analysis"]["timeout_s"] = 10
        entered.clear()
        ex = self.executor()
        with ThreadPoolExecutor(2) as pool:
            future = pool.submit(ex.execute, sim=True)
            try:
                self.assertTrue(entered.wait(3))
                pool.submit(ex.emergency_stop).result(timeout=2)
                with self.assertRaisesRegex(RuntimeError, "CANCELLED"):
                    future.result(timeout=2)
            finally:
                release.set()
        self.assertEqual(self.store.list_runs()[0]["status"], "aborted")
        self.assertNotIn("analysis", ex.engine.variables.records)
        self.output.assert_not_called()
