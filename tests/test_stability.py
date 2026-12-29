import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from lablive.core.driver import DriverRegistry
from lablive.core.flow import FlowEngine, FlowGraph, FlowGroup, FlowNode, WorkflowExecutor
from lablive.core.group_library import GroupLibrary
from lablive.core.modes import ModeRegistry
from lablive.core.safety import LimitsStore
from lablive.core.stability import StabilityWindow, WhileLimitReached
from lablive.core.store import LabStore


def wait_graph():
    g = FlowGraph("stability")
    g.add_group(FlowGroup("root", "Parent"))
    g.add_group(FlowGroup("inner", "Stabilize", parent_group_id="root"))
    g.add_node(FlowNode("bias", "instrument", "Sensor", group_id="inner", outputs=["meas_V"],
                        config={"driver": "keithley2400", "mode": "dc_bias_hold",
                                "params": {"voltage_v": 1, "settle_s": 0}}))
    g.add_node(FlowNode("wait", "control", "Stable", group_id="inner", step_order=2,
                        config={"driver": "control", "mode": "wait_until", "params": {
                            "source_id": "bias", "field": "meas_V", "target": 1.0,
                            "tolerance": 0.05, "stable_s": 0.1, "timeout_s": 2, "max_gap_s": 1}}))
    g.add_node(FlowNode("next", "control", "Success", group_id="root", step_order=3,
                        config={"driver": "control", "mode": "wait_delay", "params": {"seconds": 0}}))
    return g


class TestStability(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.graph = wait_graph()
        self.store = LabStore(self.home / "test.db")
        self.modes = ModeRegistry().load_all()
        self.log = []

    def executor(self):
        return WorkflowExecutor(self.graph, FlowEngine(self.graph), DriverRegistry().load_all(),
                                self.modes, self.store, LimitsStore(self.home / "limits.json"),
                                self.home / "bench.yaml", log=self.log.append)

    def test_window_resets_on_excursion_missing_and_gap(self):
        window = StabilityWindow(10, 1, 2, 1)
        for t, value in enumerate([9, 11, 12, 10, None, 10, float("nan"), 10, 10]):
            self.assertIsNone(window.observe(t, value))
        self.assertIsNone(window.observe(12, 10))
        self.assertIsNone(window.observe(13, 11))
        self.assertEqual(window.observe(14, 9), 2)
        self.assertEqual(StabilityWindow(1, 0.1, 0, 1).observe(0, 1.1), 0)

    def test_fresh_polls_and_group_remap(self):
        library = GroupLibrary(self.home / "groups")
        library.save(self.graph, "root", "Stable")
        self.graph = FlowGraph()
        library.place(self.graph, "Stable", 1, "A")
        self.assertEqual(self.graph.nodes["A__wait"].config["params"]["source_id"], "A__bias")
        self.graph.add_node(FlowNode("sink", "sink", "Result"))
        self.graph.add_edge("A__wait", "record", "sink", "in")
        ex = self.executor()
        values = iter([1.0, 1.3, 1.0, 1.01])
        def poll(ctx, meta, is_on):
            ctx.emit({"meas_V": next(values)})
        with patch.object(self.modes.get("keithley2400", "dc_bias_hold"), "poll_once", side_effect=poll) as p:
            rid, summary, status = ex.execute(sim=True)
        self.assertEqual(status, "completed")
        self.assertEqual(p.call_count, 4)
        events = self.store.get_timeline(rid)["events"]
        self.assertEqual([e["key"] for e in events if e["kind"] == "poll"], ["A__bias"] * 4)
        self.assertEqual([e["status"] for e in events if e["kind"] == "branch"], ["CONDITION_MET"])
        self.assertEqual(summary["started_batches"][-1], ["A__next"])
        row, = ex.engine.sink_buffers["sink"]
        self.assertEqual(row["value"], 1.01)
        self.assertGreaterEqual(row["stable_s"], 0.1)

    def test_silent_sensor_timeout_does_not_reuse_initial_hold_value(self):
        self.graph.nodes["wait"].config["params"].update(timeout_s=0.15, stable_s=0.02)
        with patch.object(self.modes.get("keithley2400", "dc_bias_hold"), "poll_once", return_value=None), \
                self.assertRaisesRegex(RuntimeError, "TIMEOUT"):
            self.executor().execute(sim=True)
        run, = self.store.list_runs()
        self.assertEqual(run["status"], "failed")
        summary = run["summary"]
        self.assertEqual(summary["failure"]["code"], "TIMEOUT")
        self.assertEqual(summary["failure"]["group_path"], ["root", "inner"])
        self.assertEqual(summary["started_batches"], [["bias"], ["wait"]])
        self.assertEqual(summary["shutdown"]["keithley2400"], "verified_off")

    def test_same_bus_wait_resumes_after_last_instrument(self):
        self.graph.nodes["bias"].config["address"] = "GPIB0::24::INSTR"
        for i in (1, 2):
            self.graph.add_node(FlowNode(f"lcr{i}", "instrument", "LCR", group_id="inner",
                                        step_order=2, config={"driver": "hioki3532", "mode": "spot_measure",
                                                              "address": f"GPIB0::{i}::INSTR"}))
        ex = self.executor()
        polling = threading.Event()
        waiting = threading.Event()
        wait = self.modes.get("control", "wait_until")
        original = wait.run

        def start_wait(ctx):
            waiting.set()
            return original(ctx)

        def measure(ctx):
            if ctx.node_id == "lcr2":
                self.assertTrue(waiting.wait(1))
                self.assertFalse(polling.wait(0.3))
            return {}

        def poll(ctx, meta, is_on):
            polling.set()
            ctx.emit({"meas_V": 1})

        with patch.object(wait, "run", side_effect=start_wait), \
                patch.object(self.modes.get("hioki3532", "spot_measure"), "run", side_effect=measure), \
                patch.object(self.modes.get("keithley2400", "dc_bias_hold"), "poll_once", side_effect=poll):
            _, summary, status = ex.execute(sim=True)
        self.assertEqual(status, "completed")
        self.assertTrue(polling.is_set())
        self.assertEqual(summary["started_batches"][1], ["lcr1", "lcr2", "wait"])
        self.assertFalse(ex._paused_drivers)

    def test_yaml_hold_delegates_poll_to_base(self):
        (self.home / "modes.yaml").write_text(
            "- {driver: keithley2400, name: custom_bias, base_mode: dc_bias_hold}\n"
            "- {driver: keithley2400, name: plain, hold: true, outputs: [meas_V]}\n",
            encoding="utf8")
        self.modes.load_all((self.home,))
        self.graph.nodes["bias"].config["mode"] = "plain"
        with self.assertRaisesRegex((ValueError, RuntimeError), "폴링"):
            self.executor().execute(sim=True)
        self.graph.nodes["bias"].config["mode"] = "custom_bias"
        self.assertEqual(self.executor().execute(sim=True)[2], "completed")

    def test_pulse_hold_rejected_before_open(self):
        sensor = self.graph.nodes["bias"]
        sensor.config = {"driver": "agilent81110a", "mode": "pulse_hold"}
        sensor.outputs = ["high_v"]
        self.graph.nodes["wait"].config["params"]["field"] = "high_v"
        with patch("lablive.core.bench.resolve_devices") as resolve:
            with self.assertRaisesRegex((ValueError, RuntimeError), "폴링"):
                self.executor().execute(sim=True)
            resolve.assert_not_called()

    def test_wait_cancel(self):
        abort = threading.Event()
        def cancel(ctx, meta, is_on):
            abort.set()
        with patch.object(self.modes.get("keithley2400", "dc_bias_hold"), "poll_once", side_effect=cancel), \
                self.assertRaisesRegex(RuntimeError, "중단"):
            self.executor().execute(sim=True, abort_event=abort)
        run, = self.store.list_runs()
        self.assertEqual(run["status"], "aborted")
        self.assertEqual(run["summary"]["cancellation"]["node_id"], "wait")

    def test_reject_invalid_wait_before_open(self):
        params = self.graph.nodes["wait"].config["params"]
        for key, bad in (("source_id", "missing"), ("field", "bad"), ("stable_s", -1),
                         ("tolerance", -1), ("timeout_s", 0.1), ("max_gap_s", 0)):
            with self.subTest(key=key), patch.dict(params, {key: bad}), \
                    patch("lablive.core.bench.resolve_devices") as resolve:
                with self.assertRaisesRegex((ValueError, RuntimeError), "wait"):
                    self.executor().execute(sim=True)
                resolve.assert_not_called()

    def while_graph(self, expr):
        self.graph.remove_node("bias")
        self.graph.nodes["wait"].config = {"driver": "control", "mode": "wait_delay", "params": {"seconds": 0}}
        group = self.graph.groups["inner"]
        group.loop_mode, group.while_expr, group.max_iters = "while", expr, 2

    def test_wait_result_decides_final_while_check(self):
        group = self.graph.groups["inner"]
        group.loop_mode, group.while_expr, group.max_iters = "while", "iter_idx == 1 or value > 0.5", 1
        with self.assertRaisesRegex(WhileLimitReached, "LIMIT_REACHED"):
            self.executor().execute(sim=True)
        run, = self.store.list_runs()
        summary = run["summary"]
        self.assertEqual(summary["started_batches"], [["bias"], ["wait"]])
        self.assertEqual(summary["shutdown"]["keithley2400"], "verified_off")

    def test_wait_implicit_fields_in_qualified_math_and_while(self):
        self.assertFalse(self.graph.nodes["wait"].outputs)
        group = self.graph.groups["inner"]
        group.loop_mode, group.while_expr, group.max_iters = "while", "iter_idx == 1 or wait.value > 2", 1
        self.graph.add_node(FlowNode("calc", "math", "Timing", group_id="inner", outputs=["y"],
                                    config={"expr": "y = wait.waited_s - wait.stable_s"}))
        ex = self.executor()
        self.assertEqual(ex.execute(sim=True)[2], "completed")
        self.assertGreaterEqual(ex.engine.variables.resolve("calc", "y"), 0)
        group.while_expr = "iter_idx == 1 or wait.invalid > 2"
        self.assertIn("wait.invalid", str(self.graph.describe_plan()["errors"]))

    def test_condition_met_on_last_iteration(self):
        self.while_graph("iter_idx <= 2")
        _, summary, status = self.executor().execute(sim=True)
        self.assertEqual(status, "completed")
        self.assertEqual(summary["started_batches"], [["wait"], ["wait"], ["next"]])
        self.assertEqual(summary["while_results"], [
            {"group_id": "inner", "iterations": 2, "outcome": "CONDITION_MET"}])

    def test_limit_reached_propagates_without_success_path(self):
        self.while_graph("iter_idx <= 3")
        with self.assertRaisesRegex(WhileLimitReached, "LIMIT_REACHED"):
            self.executor().execute(sim=True)
        run, = self.store.list_runs()
        self.assertEqual(run["status"], "failed")
        summary = run["summary"]
        self.assertEqual(summary["started_batches"], [["wait"], ["wait"]])
        self.assertEqual(summary["failure"]["code"], "LIMIT_REACHED")
        self.assertEqual(summary["failure"]["group_path"], ["root", "inner"])
        self.assertEqual(summary["while_results"][0]["outcome"], "LIMIT_REACHED")
        self.assertIn("root / inner", "\n".join(self.log))

    @patch.dict(os.environ, {"QT_QPA_PLATFORM": "offscreen"})
    def test_studio_sensor_and_field_selection(self):
        try:
            from PySide6.QtWidgets import QApplication, QComboBox
            from lablive.core.studio import StudioWindow, PlanPreviewDialog
        except ImportError as exc:
            self.skipTest(str(exc))
        app = QApplication.instance() or QApplication([])
        with patch("lablive.config._home", None):
            win = StudioWindow(home=str(self.home), sim=True)
            try:
                self.graph.add_node(FlowNode("pulse", "instrument", "Pulse", outputs=["high_v"],
                                            config={"driver": "agilent81110a", "mode": "pulse_hold"}))
                win.load_graph(self.graph)
                win._rebuild_inspector("wait")
                boxes = win.insp_layout.itemAt(0).widget().findChildren(QComboBox)
                self.assertIn("bias", [b.currentText() for b in boxes])
                self.assertEqual(next(b for b in boxes if b.currentText() == "bias").findText("pulse"), -1)
                self.assertIn("meas_V", [b.currentText() for b in boxes])
                dlg = PlanPreviewDialog(win, self.graph, win.mode_reg)
                self.assertTrue(dlg.run_button.isEnabled(), dlg.warn_lbl.text())
                self.assertIn("bias.meas_V", dlg.plan_txt.toPlainText())
            finally:
                win.close()
                app.processEvents()
