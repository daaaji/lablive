import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import Mock, patch

from lablive import config
from lablive.cli import platform
from lablive.core.bench import EstopRequest, SIM_DEVICES, emergency_shutdown
from lablive.core.bus import BusManager
from lablive.core.driver import DriverRegistry
from lablive.core.estop import EstopReport, perform_estop
from lablive.core.flow import FlowEngine, FlowGraph, WorkflowExecutor
from lablive.core.reservations import DeviceLease
from lablive.core.store import LabStore


SMU = dict(SIM_DEVICES[0], roles=["source_meter"])
PULSER = dict(SIM_DEVICES[2], roles=["pulse_generator"])


class EstopReportTests(unittest.TestCase):
    def setUp(self):
        home = tempfile.TemporaryDirectory()
        self.addCleanup(home.cleanup)
        self.root = Path(home.name)
        home_patch = patch.object(config, "_home", str(self.root))
        home_patch.start()
        self.addCleanup(home_patch.stop)

    def cli(self, hits):
        output = StringIO()
        scan = hits if callable(hits) else lambda *a, **k: hits
        with patch("lablive.core.bench.scan_all_buses", side_effect=scan), redirect_stdout(output):
            rc = platform.main(["--home", str(self.root), "estop", "--sim"])
        return rc, output.getvalue()

    def audit(self):
        row, = LabStore(config.db_file()).list_audit_logs()
        self.assertEqual(row["event_type"], "estop")
        return row["new"]

    def test_no_targets(self):
        rc, text = self.cli([])
        self.assertEqual(rc, 1)
        self.assertIn("대상 0건", text)
        result = self.audit()
        self.assertFalse(result["ok"])
        self.assertEqual(result["target_count"], 0)
        self.assertIn("no_targets", result["reasons"])

    def test_search_failure_is_not_a_device(self):
        rc, text = self.cli(Mock(side_effect=OSError("no bus")))
        self.assertEqual(rc, 1)
        self.assertIn("검색 실패", text)
        result = self.audit()
        self.assertIn("scan_failed", result["reasons"])
        self.assertEqual(result["devices"], [])

    def test_partial_search_still_stops_detected_device(self):
        def scan(*args, warn, **kwargs):
            warn("VISA unavailable")
            return [SMU]
        rc, text = self.cli(scan)
        self.assertEqual(rc, 1)
        self.assertIn("OFF 확인", text)
        self.assertIn("scan_failed", self.audit()["reasons"])

    def test_device_confirmation_only(self):
        rc, text = self.cli([SMU, PULSER])
        self.assertEqual(rc, 0)
        self.assertIn("다른 프로세스", text)
        self.assertIn("대상 2건", text)
        result = self.audit()
        self.assertTrue(result["ok"])
        self.assertEqual(result["target_count"], 2)
        self.assertEqual(result["scope"], "device_off")
        self.assertEqual([d["status"] for d in result["devices"]], ["verified_off"] * 2)

    def external_claim(self, *addresses, current=123):
        lease = DeviceLease(config.bench_file(), True)
        lease.claim({"address:" + a for a in addresses})
        self.addCleanup(lease.release)
        with lease.book.transaction() as db:
            db.execute("UPDATE allocations SET pid=987654321, pid_start=123")
        probe = patch("lablive.core.reservations._process_start", return_value=current)
        probe.start()
        self.addCleanup(probe.stop)

    def test_active_address_missing(self):
        self.external_claim(PULSER["address"])
        rc, text = self.cli([SMU])
        self.assertEqual(rc, 1)
        self.assertIn(PULSER["address"], text)
        result = self.audit()
        self.assertIn("active_missing", result["reasons"])
        self.assertEqual(result["target_count"], 2)
        self.assertEqual(result["devices"][-1]["status"], "unverified")

    def test_active_process_not_confirmed_by_readback(self):
        self.external_claim(SMU["address"], current=None)
        rc, text = self.cli([SMU])
        self.assertEqual(rc, 1)
        self.assertIn("OFF 확인", text)
        result = self.audit()
        self.assertIn("process_unconfirmed", result["reasons"])
        self.assertEqual(result["devices"][0]["status"], "verified_off")

    def test_local_not_yet_open_is_not_external(self):
        lease = DeviceLease(config.bench_file(), True)
        lease.claim({"address:" + PULSER["address"]})
        self.addCleanup(lease.release)
        ok, _ = self.local([("keithley2400", SMU["address"], "verified_off")])
        self.assertTrue(ok)
        self.assertEqual(self.audit()["external_addresses"], [])

    def test_stale_claim(self):
        self.external_claim(PULSER["address"], current=0)
        self.assertEqual(self.cli([SMU])[0], 0)

    def test_reused_pid(self):
        self.external_claim(PULSER["address"], current=456)
        self.assertEqual(self.cli([SMU])[0], 0)

    def test_external_passive_devices_excluded(self):
        meters = [dict(SIM_DEVICES[i], roles=["detector"]) for i in (1, 3, 5)]
        self.external_claim(SMU["address"], *(m["address"] for m in meters))
        rc, text = self.cli([SMU, *meters])
        self.assertEqual(rc, 1)
        self.assertNotIn("SIM-PM", text)
        result = self.audit()
        self.assertEqual(result["reasons"], ["process_unconfirmed"])
        self.assertEqual(result["target_count"], 1)

    def test_temperature_controller_is_stopped(self):
        self.external_claim("SIM-TEMP")
        rc, _ = self.cli([dict(driver="sim_temperature", address="SIM-TEMP", roles=["temperature_controller"])])
        self.assertEqual(rc, 1)
        result = self.audit()
        self.assertEqual(result["reasons"], ["process_unconfirmed"])
        self.assertEqual(result["devices"][0]["status"], "verified_off")

    def test_toolbar_requires_unambiguous_readback(self):
        report = EstopReport(False, "", [
            dict(driver="keithley2400", address=SMU["address"], status="verified_off"),
            dict(driver="keithley2400", address="GPIB0::23::INSTR", status="failed")])
        self.assertIs(report.output_state("keithley2400@GPIB24"), False)
        self.assertIsNone(report.output_state("keithley2400@GPIB23"))
        self.assertIsNone(report.output_state("keithley2400"))
        self.assertIsNone(report.output_state("agilent81110a"))

    def test_user_driver_directory_unreadable(self):
        builtin = DriverRegistry().load_all()
        with patch.object(DriverRegistry, "load_all", side_effect=[PermissionError("denied"), builtin]):
            rc, text = self.cli([SMU])
        self.assertEqual(rc, 1)
        self.assertIn("OFF 확인", text)
        self.assertIn("registry_failed", self.audit()["reasons"])

    def test_partial_failure(self):
        with patch("lablive.drivers.agilent81110a.Driver.safe_off", return_value=False):
            rc, text = self.cli([SMU, PULSER])
        self.assertEqual(rc, 1)
        self.assertIn("실패 (미확인)", text)
        result = self.audit()
        self.assertEqual([d["status"] for d in result["devices"]], ["verified_off", "failed"])

    def test_audit_unavailable_does_not_block_off(self):
        with patch.object(platform, "LabStore", side_effect=OSError("read only")):
            rc, text = self.cli([SMU])
        self.assertEqual(rc, 1)
        self.assertIn("OFF 확인", text)
        self.assertIn("감사 기록 실패", text)

    def test_claims_and_audit_errors_preserve_device_results(self):
        with patch("lablive.core.reservations.ReservationBook.active_addresses", side_effect=OSError), \
                patch.object(LabStore, "log_audit", side_effect=OSError):
            rc, text = self.cli([SMU])
        self.assertEqual(rc, 1)
        self.assertIn("활성 장비 목록 미확인", text)
        self.assertIn("감사 기록 실패", text)
        self.assertIn("OFF 확인", text)

    def local(self, rows):
        request = EstopRequest({SMU["address"]}, lambda: rows)
        with patch("lablive.core.bench.scan_all_buses", return_value=[]):
            report = perform_estop(emergency_shutdown, None, True, request, bench_path=config.bench_file(),
                                   store_factory=lambda: LabStore(config.db_file()), operator="studio")
            return report.ok, report.summary

    def test_passive_only_is_not_off_confirmation(self):
        ok, text = self.local([("meter", SMU["address"], "passive")])
        self.assertFalse(ok)
        self.assertIn("대상 0건", text)
        self.assertEqual(self.audit()["reasons"], ["no_targets"])

    def test_local_missing_is_counted_once(self):
        ok, text = self.local([])
        self.assertFalse(ok)
        self.assertIn("대상 1건", text)
        self.assertIn("미확인", text)
        self.assertEqual(self.audit()["reasons"], ["active_missing"])

    def test_local_lease_and_readback(self):
        lease = DeviceLease(config.bench_file(), True)
        lease.claim({"address:" + SMU["address"]})
        self.addCleanup(lease.release)
        ok, text = self.local([("keithley2400", SMU["address"], "verified_off")])
        self.assertTrue(ok)
        self.assertIn("중단 요청", text)
        self.assertTrue(self.audit()["local_stop_requested"])

    def test_estop_during_restore_never_calls_output(self):
        graph = FlowGraph()
        reg = DriverRegistry().load_all()
        ex = WorkflowExecutor(graph, FlowEngine(graph), reg, None, None, None, config.bench_file())
        bus = BusManager()
        self.addCleanup(bus.close_all)
        dev = reg.open_driver("keithley2400", SMU["address"], bus, sim=True)
        self.addCleanup(dev.close)
        ex._active_bus_manager = bus
        ex._active_devices["smu"] = dev
        ex._manual_control_ready = True
        mode = Mock()
        mode.restore_output.side_effect = lambda *args: ex.latch_emergency_stop().shutdown()
        ex._hold_nodes["hold"] = ("smu", mode, {}, {})
        with patch.object(dev, "output") as output:
            self.assertFalse(ex.set_device_output("smu", True))
            output.assert_not_called()
        ex.limits = Mock(data={})
        mode.safety_checks.return_value = []
        self.assertFalse(ex.update_node_params("hold", {})[0])
        mode.update_live.assert_not_called()
