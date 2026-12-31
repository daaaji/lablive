import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from lablive import config
from lablive.cli.platform import main
from lablive.core.bus import SimBusTransport
from lablive.core.store import LabStore


class TestVerify(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.addCleanup(config.set_home, config._home)

    def run_check(self, *args):
        rc = main(["--home", str(self.root), "verify", "--sim", "--out", str(self.root), *args])
        self.assertTrue((self.root / "reservations.db").is_file())
        path, = self.root.glob("*/report.json")
        self.assertTrue(path.with_name("summary.csv").exists())
        data = json.loads(path.read_text(encoding="utf8"))
        self.assertEqual(data["mode"], "sim")
        self.assertEqual(data["remaining_workers"], [])
        return rc, data["devices"]

    def test_read_only_does_not_write_or_scan(self):
        with patch.object(SimBusTransport, "write") as write, patch("lablive.core.bench.scan_all_buses") as scan:
            rc, devices = self.run_check()
            write.assert_not_called()
            scan.assert_not_called()
        self.assertEqual(rc, 1)
        results = {d["alias"]: d["result"] for d in devices}
        self.assertEqual(
            results,
            dict(smu="PASS", pulser="PASS", scope="PASS", detector="PASS", lcr="UNVERIFIED", mono="PASS"),
        )

    def test_pulser_off_and_readback(self):
        rc, (dev,) = self.run_check("--device", "pulser", "--off")
        self.assertEqual(rc, 0)
        self.assertEqual(dev["after"], ["OFF", "OFF"])
        self.assertGreaterEqual(dev["off_query_ms"], 0)
        self.assertEqual([e["command"] for e in dev["events"]],
                         ["open", "*IDN?", ":OUTP1?", ":OUTP2?", ":OUTP1 OFF", ":OUTP2 OFF",
                          ":OUTP1?", ":OUTP2?", "close"])

    def test_wrong_model_cannot_send_off(self):
        with patch.object(SimBusTransport, "query", return_value="OTHER,MODEL,0,0"), \
                patch.object(SimBusTransport, "write") as write:
            rc, (dev,) = self.run_check("--device", "smu", "--off")
            write.assert_not_called()
        self.assertEqual(rc, 1)
        self.assertEqual(dev["events"][-1]["command"], "close")

    def test_configured_target_with_fake_visa_only(self):
        entries = {"slot": {"driver": "keithley2400", "address": "GPIB0::24::INSTR"},
                   "unused": {"driver": "hioki3532", "address": "GPIB0::1::INSTR"}}
        with patch("lablive.core.verify.load_bench", return_value={"devices": entries}), \
                patch("lablive.core.driver.VisaBusTransport") as transport:
            transport.return_value.query.side_effect = ["KEITHLEY,MODEL 2400,TEST123,1", "1"]
            rc = main(["--home", str(self.root), "verify", "--live", "--device", "slot", "--out", str(self.root)])
            self.assertTrue((self.root / "reservations.db").is_file())
            transport.assert_called_once()
            self.assertEqual(transport.call_args.args[0], entries["slot"]["address"])
            transport.return_value.write.assert_not_called()
            transport.return_value.close.assert_called_once()
            self.assertEqual(rc, 1)

    def test_bad_readback_is_not_off(self):
        with patch.object(SimBusTransport, "query", side_effect=["KEITHLEY,MODEL 2400,SIMULATOR,1", "1", "10"]):
            rc, (dev,) = self.run_check("--device", "smu", "--off")
        self.assertEqual((rc, dev["result"]), (1, "UNVERIFIED"))

    def test_require_explicit_target(self):
        with patch("lablive.core.driver.DriverRegistry.open_driver") as opened:
            for args in ([], ["--live"], ["--sim", "--off"], ["--sim", "--live"]):
                with self.assertRaises(SystemExit):
                    main(["--home", str(self.root), "verify", *args])
            self.assertEqual(main(["--home", str(self.root), "verify", "--sim", "--device", "lcr", "--off"]), 2)
            opened.assert_not_called()

    def test_notice_hook_after_commit_and_isolated(self):
        notices = []

        def callback(notice):
            notices.append((notice, store.get_run(notice.run_id)["status"]))
            raise RuntimeError("offline")

        store = LabStore(self.root / "test.db", on_failure=callback)
        store.create_run("demo", "mock")
        store.finish_run("demo", "failed", {"error": "TimeoutError: private", "shutdown": {"a": "unverified"}})
        self.assertEqual(notices, [(("demo", "run", "TimeoutError", False), "failed")])

    def test_newport1936_idn_recovers_from_echo_on(self):
        from lablive.core.driver import DriverRegistry

        class EchoTransport:
            transport = "rs232"
            io_errors = (OSError,)

            def __init__(self):
                self.echo = True
                self.writes = []
                self.worker = None

            def clear(self, priority=None):
                pass

            def write(self, cmd, pause=0.0, priority=None):
                self.writes.append(cmd)
                if cmd.strip().upper() == "ECHO 0":
                    self.echo = False

            def query(self, cmd, priority=None):
                if self.echo:
                    return cmd
                return "NEWPORT 1936-R v1.2.4 (SIMULATOR)"

            def close(self):
                pass

        reg = DriverRegistry().load_all()
        spec = reg.get("newport1936")
        tr = EchoTransport()
        from lablive.drivers.newport1936 import Driver as N1936Driver

        dev = N1936Driver(spec, "COM7", tr)
        self.assertEqual(dev.idn(), "NEWPORT 1936-R v1.2.4 (SIMULATOR)")
        self.assertEqual(tr.writes, ["ECHO 0"])
        # 두 번째 조회에서는 추가 ECHO 0 전송 없음
        self.assertEqual(dev.idn(), "NEWPORT 1936-R v1.2.4 (SIMULATOR)")
        self.assertEqual(tr.writes, ["ECHO 0"])
