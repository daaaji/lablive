import math
import threading
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from lablive.core.bus import BusManager
from lablive.core.driver import ROLES, DriverRegistry
from lablive.core.flow import FlowEngine, WorkflowExecutor, preset_temperature_flow
from lablive.core.modes import ModeRegistry
from lablive.core.safety import LimitsStore
from lablive.core.store import LabStore


class TemperatureTests(unittest.TestCase):
    def setUp(self):
        home = TemporaryDirectory()
        self.addCleanup(home.cleanup)
        path = Path(home.name)
        self.graph = preset_temperature_flow()
        self.drivers = DriverRegistry().load_all()
        self.modes = ModeRegistry().load_all()
        self.store = LabStore(path / "runs.db")
        self.engine = FlowEngine(self.graph)
        limits = LimitsStore(path / "limits.json", defaults=self.drivers.limits_defaults())
        self.executor = WorkflowExecutor(self.graph, self.engine, self.drivers, self.modes,
                                         self.store, limits, path / "bench.yaml", log=lambda _: None)
        self.stage = self.graph.nodes["stage"].config["params"]
        self.wait = self.graph.nodes["stable"].config["params"]

    def test_retarget_from_current_temperature(self):
        bus = BusManager()
        self.addCleanup(bus.close_all)
        with patch("lablive.drivers.sim_temperature.monotonic", return_value=0) as clock:
            dev = self.drivers.open_driver("sim_temperature", "SIM-TEMP", bus, sim=True)
            self.assertEqual(dev.set_target(35, 1)["temp_c"], 25)
            clock.return_value = math.log(2)
            self.assertAlmostEqual(dev.set_target(20, 1)["temp_c"], 30)
            clock.return_value *= 2
            self.assertAlmostEqual(dev.read_temperature()["temp_c"], 25)
            self.assertTrue(dev.safe_off())
            self.assertEqual(dev.read_temperature()["out_on"], 0)

    def test_temperature_role_registered(self):
        roles = self.drivers.get("sim_temperature").roles
        self.assertIn("temperature_controller", roles)
        self.assertIn("temperature_controller", ROLES)

    def test_direct_safe_off_bus_failure(self):
        bus = BusManager()
        self.addCleanup(bus.close_all)
        dev = self.drivers.open_driver("sim_temperature", "SIM-TEMP", bus, sim=True)
        self.assertTrue(dev.safe_off())
        dev.set_target(30, 1)
        with patch.object(dev.transport.worker, "submit", side_effect=OSError("bus failure")):
            self.assertIs(dev.safe_off(), False)
            self.assertEqual(dev.last_safe_off_status, "failed")
        self.assertTrue(dev.safe_off())
        self.assertEqual(dev.last_safe_off_status, "verified_off")

    def test_preview_shows_loop_target(self):
        preview = "\n".join(self.graph.describe_plan(self.modes)["lines"])
        self.assertIn("For target=[30,27]", preview)
        self.assertIn("stage.temp_c · For target ± 0.1", preview)

    def test_stabilize_heating_and_cooling(self):
        rid, summary, status = self.executor.execute(sim=True)
        self.assertEqual(status, "completed")
        self.assertEqual(summary["started_batches"], [["stage"], ["stable"], ["read"]] * 2)
        self.assertEqual(summary["shutdown"]["sim_temperature"], "verified_off")
        info = self.store.get_run(rid)["instruments"]["sim_temperature"]
        self.assertIs(info["hardware_trigger_supported"], False)
        series = {s["name"]: [dict(zip(s["columns"], r)) for r in s["rows"]]
                  for s in self.store.get_series(rid)}
        self.assertEqual([r["setpoint_c"] for r in series["raw_read"]], [30, 27])
        self.assertEqual(len(series["raw_stable"]), 2)
        for wait, read in zip(series["raw_stable"], series["raw_read"]):
            self.assertGreaterEqual(wait["stable_s"], self.wait["stable_s"])
            for value in (wait["value"], read["temp_c"]):
                self.assertAlmostEqual(value, read["setpoint_c"], delta=self.wait["tolerance"])
        for row in series["raw_stage"] + series["raw_read"]:
            self.assertEqual(datetime.fromisoformat(row["software_command_utc"]).utcoffset(), timedelta(0))
        events = self.store.get_timeline(rid)["events"]
        self.assertEqual([e["status"] for e in events if e["kind"] == "branch"], ["CONDITION_MET"] * 2)

    def assert_stopped(self, status, field, code):
        run = self.store.list_runs()[0]
        self.assertEqual(run["status"], status)
        self.assertEqual(run["summary"][field]["code"], code)
        self.assertEqual(run["summary"]["shutdown"]["sim_temperature"], "verified_off")
        names = {s["name"] for s in self.store.get_series(run["id"])}
        self.assertIn("partial_stage", names)
        self.assertTrue(names.isdisjoint({"raw_read", "partial_read"}))
        self.assertNotIn(["read"], run["summary"]["started_batches"])
        self.assertFalse(self.engine.sink_rows("result"))

    def test_timeout_preserves_partial_samples(self):
        self.stage["tau_s"] = 100
        self.wait.update(timeout_s=0.3, stable_s=0.05)
        with self.assertRaises(RuntimeError):
            self.executor.execute(sim=True)
        self.assert_stopped("failed", "failure", "TIMEOUT")

    def test_cancel_during_wait(self):
        abort = threading.Event()
        mode = self.modes.get("sim_temperature", "temperature_hold")
        poll = mode.poll_once

        def cancel_after_poll(*args, **kwargs):
            row = poll(*args, **kwargs)
            abort.set()
            return row

        with patch.object(mode, "poll_once", side_effect=cancel_after_poll):
            with self.assertRaises(RuntimeError):
                self.executor.execute(sim=True, abort_event=abort)
        self.assertTrue(abort.is_set())
        self.assert_stopped("aborted", "cancellation", "CANCELLED")

    def test_sim_only_before_device_resolution(self):
        with patch("lablive.core.bench.resolve_devices") as resolve:
            with self.assertRaisesRegex(RuntimeError, "--sim"):
                self.executor.execute(sim=False)
            resolve.assert_not_called()
        bus = Mock()
        with self.assertRaisesRegex(ValueError, "--sim"):
            self.drivers.open_driver("sim_temperature", "SIM-TEMP", bus, sim=False)
        bus.worker_for.assert_not_called()

    def test_invalid_for_target_tau_and_setpoint_sensor(self):
        with patch("lablive.core.bench.resolve_devices") as resolve:
            self.graph.groups["cycle"].for_values = "30,-274"
            with self.assertRaisesRegex(RuntimeError, "절대영도"):
                self.executor.execute(sim=True)
            self.graph.groups["cycle"].for_values = "30,27"
            self.stage["tau_s"] = 0
            with self.assertRaisesRegex(RuntimeError, "시정수"):
                self.executor.execute(sim=True)
            self.stage["tau_s"] = 0.25
            self.wait["field"] = "setpoint_c"
            with self.assertRaisesRegex(RuntimeError, "temp_c"):
                self.executor.execute(sim=True)
            resolve.assert_not_called()
