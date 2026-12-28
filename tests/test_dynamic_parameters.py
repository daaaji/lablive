import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from lablive.core.driver import DriverRegistry
from lablive.core.flow import FlowEngine, FlowGraph, FlowNode, PortSpec, WorkflowExecutor, offline_iv_flow
from lablive.core.group_library import GroupLibrary
from lablive.core.modes import ModeRegistry, parse_voltage_segments
from lablive.core.safety import HardLimitError, LimitsStore
from lablive.core.store import LabStore


class TestDynamicParameters(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.store = LabStore(self.home / "run.db")
        self.drivers = DriverRegistry().load_all()
        self.modes = ModeRegistry().load_all()
        self.limits = LimitsStore(self.home / "limits.json", defaults=self.drivers.limits_defaults())
        self.graph = offline_iv_flow()
        for key in ("iv", "sweep"):
            self.graph.nodes[key].config["driver"] = "keithley2400"
        self.cfg = self.graph.nodes["sweep"].config
        self.range = {"start": "analysis.abs_V - 0.1", "stop": "analysis.abs_V + 0.1",
                      "points": 5, "min": -1, "max": 1}
        self.cfg["param_bindings"] = {"segments": self.range}
        self.iv = self.modes.get("keithley2400", "iv_sweep")
        self.sweep = self.modes.get("keithley2400", "voltage_segment_sweep")

    def executor(self):
        return WorkflowExecutor(self.graph, FlowEngine(self.graph), self.drivers, self.modes, self.store,
                                self.limits, self.home / "bench.yaml", log=lambda _: None)

    @staticmethod
    def samples(*values):
        rows = iter(values)

        def run(ctx):
            value = next(rows)
            if value is not None:
                ctx.emit({"meas_V": value})
            return {}
        return run

    def bind_value(self, driver, mode, key, value, unit, **fixed):
        self.graph = FlowGraph()
        self.graph.add_node(FlowNode("source", "control", "Source", outputs=["waited_s"],
                                     config={"driver": "control", "mode": "wait_delay", "params": {"seconds": 0}}))
        self.graph.add_node(FlowNode("analysis", "math", "Analysis", outputs=["v"],
                                     config={"expr": f"v = {value}"},
                                     output_specs={"v": PortSpec("number", unit)}))
        self.graph.add_edge("source", "waited_s", "analysis", "in")
        self.graph.add_node(FlowNode("target", "instrument", "Target", step_order=2,
                                     config={"driver": driver, "mode": mode, "params": fixed,
                                             "param_bindings": {key: "analysis.v"}}))

    def test_branch_blocks_dynamic_sweep(self):
        from lablive.core.flow import FlowGroup
        self.graph.add_group(FlowGroup("gate", "Sweep", order=2, loop_mode="if",
                                       while_expr="analysis.abs_V > 0"))
        self.graph.nodes["sweep"].group_id = "gate"
        for sample, verdict in [(0, "FAIL"), (None, "PENDING"), (0.5, "PASS")]:
            with self.subTest(sample=sample), patch.object(self.iv, "run", side_effect=self.samples(sample)), \
                    patch.object(self.sweep, "run", return_value={}) as run:
                _, summary, status = self.executor().execute(sim=True, ack_warnings=True)
                self.assertEqual(status, "completed")
                self.assertEqual(summary["branch_results"][0]["verdict"], verdict)
                self.assertEqual(run.call_count, int(verdict == "PASS"))

    def test_spot_invalid_dynamic_values_never_start_driver(self):
        mode = self.modes.get("hioki3532", "spot_measure")
        for key, value, unit, message in [
            ("level_v", 50, "V", "신호 전압"), ("freq_hz", 1, "Hz", "주파수 범위"),
            ("freq_hz", 5000001, "Hz", "주파수 범위"), ("freq_hz", 2000000, "Hz", "신호 전압"),
            ("count", 0, "", "점 수"), ("count", 10000000, "", "점 수"), ("count", 1.5, "", "정수"),
        ]:
            self.bind_value("hioki3532", "spot_measure", key, value, unit,
                            **({"level_v": 1.5} if key == "freq_hz" else {}))
            with self.subTest(key=key, value=value), patch.object(mode, "run") as run:
                with self.assertRaisesRegex(RuntimeError, message):
                    self.executor().execute(sim=True, ack_warnings=True)
                run.assert_not_called()

    def test_spot_fixed_limits_still_checked_before_open(self):
        with patch("lablive.core.bench.resolve_devices") as resolve:
            for fixed in ({"count": 0}, {"count": 100001}, {"freq_hz": 41}):
                self.bind_value("hioki3532", "spot_measure", "level_v", 0.2, "V", **fixed)
                with self.subTest(fixed=fixed), self.assertRaisesRegex(RuntimeError, "target"):
                    self.executor().execute(sim=True)
            self.bind_value("keithley2400", "iv_sweep", "i_stop", 0.001, "A", i_start=2)
            with self.assertRaises(HardLimitError):
                self.executor().execute(sim=True)
            resolve.assert_not_called()

    def test_dynamic_defaults_do_not_trip_lower_local_limits(self):
        for driver, mode, key, unit, limit, hard, value, fixed in [
            ("agilent81110a", "pulse_hold", "high_v", "V", "high_V", 0.5, 0.25, {}),
            ("keithley2400", "iv_sweep", "i_stop", "A", "current_A", 0.005, 0.002, {}),
            ("keithley2400", "iv_sweep", "i_start", "A", "current_A", 0.00005, 0.00002, {"i_stop": 0.00003}),
            ("keithley2400", "iv_sweep", "compliance_v", "V", "voltage_V", 3, 2, {}),
            ("keithley2400", "voltage_segment_sweep", "ilim_a", "A", "current_A", 0.005, 0.002, {}),
            ("keithley2400", "dc_bias_hold", "ilim_a", "A", "current_A", 0.004, 0.002, {}),
            ("keithley2400", "cc_hold", "compliance_v", "V", "voltage_V", 3, 2, {}),
            ("hioki3532", "spot_measure", "level_v", "V", "voltage_V", 0.3, 0.2, {}),
            ("hioki3532", "spot_monitor_hold", "level_i", "A", "current_A", 0.005, 0.003, {"level_mode": "CC"}),
            ("hioki3532", "cf_sweep", "level_v", "V", "voltage_V", 0.3, 0.2, {}),
        ]:
            self.bind_value(driver, mode, key, value, unit, **fixed)
            bounds = self.limits.data["drivers"][driver][limit]
            with self.subTest(mode=mode, key=key), patch.dict(bounds, hard=hard), \
                    patch.object(self.modes.get(driver, mode), "run", return_value={}) as run:
                self.executor().execute(sim=True)
                self.assertEqual(run.call_args.args[0].params[key], value)
                self.graph.nodes["analysis"].config["expr"] = f"v = {hard * 1.1}"
                with self.assertRaisesRegex(RuntimeError, "DYNAMIC_LIMIT"):
                    self.executor().execute(sim=True)
                self.assertEqual(run.call_count, 1)

    def test_instrument_output_units_without_explicit_port_specs(self):
        for driver, mode, output, target, operation, param in [
            ("hioki3532", "cf_sweep", "freq_Hz", "hioki3532", "spot_measure", "freq_hz"),
            ("hioki3532", "spot_measure", "freq_Hz", "hioki3532", "spot_measure", "freq_hz"),
            ("hioki3532", "spot_monitor_hold", "freq_Hz", "hioki3532", "spot_measure", "freq_hz"),
            ("agilent81110a", "pulse_hold", "high_v", "keithley2400", "dc_bias_hold", "voltage_v"),
        ]:
            g = FlowGraph()
            g.add_node(FlowNode("src", "instrument", "Source", outputs=[output],
                                config={"driver": driver, "mode": mode, "address": "GPIB0::1::INSTR"}))
            g.add_node(FlowNode("dest", "instrument", "Target", step_order=2,
                                config={"driver": target, "mode": operation, "address": "GPIB0::2::INSTR",
                                        "param_bindings": {param: f"src.{output}"}}))
            with self.subTest(mode=mode):
                self.assertFalse(g.describe_plan(self.modes)["errors"])
        pulse = self.modes.get("agilent81110a", "pulse_hold")
        self.assertEqual(pulse.output_units, {p.name: p.unit for p in pulse.params})

    def test_adaptive_sweep_per_iteration_and_sqlite(self):
        self.graph.groups["measure"].repeat = 2
        self.range.pop("points")
        self.range["step"] = 0.05
        with patch.object(self.iv, "run", side_effect=self.samples(-0.3, 0.6)):
            rid, _, status = self.executor().execute(sim=True)
        self.assertEqual(status, "completed")
        run = self.store.get_run(rid)
        self.assertIn("analysis.abs_V", str(run["params"]["execution_plan"]["param_bindings"]))
        rows = run["summary"]["applied_params"]
        self.assertEqual([r["attempt"] for r in rows], [1, 2])
        for row, v in zip(rows, (0.3, 0.6)):
            self.assertEqual(row["status"], "completed")
            self.assertEqual(row["inputs"], {"analysis.abs_V": v})
            pts = parse_voltage_segments(row["params"]["segments"])
            self.assertEqual(len(pts), 5)
            self.assertAlmostEqual(pts[0][1], v - 0.1)
            self.assertAlmostEqual(pts[-1][1], v + 0.1)
        self.assertEqual(self.cfg["params"]["segments"], "0->1:0.25")

    def test_scalar_binding_group_roundtrip_and_remap(self):
        self.cfg.update(mode="dc_bias_hold", params={"voltage_v": 3, "settle_s": 0},
                        param_bindings={"voltage_v": {"expr": "analysis.abs_V", "max": 0.9}})
        lib = GroupLibrary(self.home / "groups")
        lib.save(self.graph, "measure", "Adaptive")
        placed = FlowGraph()
        lib.place(placed, "Adaptive", 1, "A")
        self.graph = FlowGraph.load_json(placed.save_json(self.home / "flow.json"))
        with patch.object(self.iv, "run", side_effect=self.samples(0.5)):
            _, summary, _ = self.executor().execute(sim=True)
        row, = summary["applied_params"]
        self.assertEqual(row["inputs"], {"A__analysis.abs_V": 0.5})
        self.assertEqual(row["params"]["voltage_v"], 0.5)

    def test_invalid_design_before_open(self):
        with patch("lablive.core.bench.resolve_devices") as resolve:
            for key, value, message in [
                ("points", 1, "점 수"), ("points", 2.5, "점 수"), ("points", 100001, "점 수"),
                ("start", "analysis.typo", "typo"), ("stop", "analysis.__class__", "공개"),
                ("start", "analysis.abs_V * 2", "덧셈"), ("start", "sweep.meas_I_A", "단위"),
                ("step", 0.1, "points"), ("start", "unknown.x", "unknown"),
            ]:
                with self.subTest(value=value), patch.dict(self.range, {key: value}):
                    with self.assertRaisesRegex(ValueError, message):
                        self.executor().execute(sim=True)
            for target in ("channel", "stop_on_trip", "unknown"):
                with patch.dict(self.cfg, param_bindings={target: "analysis.abs_V"}):
                    with self.assertRaisesRegex(ValueError, target):
                        self.executor().execute(sim=True)
            self.graph.nodes["analysis"].output_specs["abs_V"] = PortSpec("number", "mV")
            with self.assertRaisesRegex(ValueError, "단위"):
                self.executor().execute(sim=True)
            resolve.assert_not_called()

    def test_preflight_without_explicit_gate_and_preview_drift(self):
        self.cfg.pop("depends_on")
        plan = self.graph.compile_plan(self.modes).snapshot()
        self.range["max"] = 2
        with patch("lablive.core.bench.resolve_devices") as resolve:
            with self.assertRaisesRegex(ValueError, "미리보기"):
                self.executor().execute(sim=True, expected_plan=plan)
            self.graph.nodes["sweep"].step_order = 1
            with self.assertRaisesRegex(ValueError, "이전 스텝"):
                self.executor().execute(sim=True)
            resolve.assert_not_called()

    def test_invalid_results_block_entire_output_batch(self):
        self.cfg.pop("depends_on")
        self.graph.add_node(FlowNode("peer", "instrument", "Peer", group_id="measure", step_order=2,
                                     config={"driver": "hioki3532", "mode": "spot_measure"}))
        self.range.update(min=-30, max=30)
        for value, changes, error in [
            (None, {}, "MISSING"), (float("nan"), {}, "NAN"), (float("inf"), {}, "INFINITE"),
            (0.5, {"max": 0.55}, "시료"), (0.5, {"start": 0.8}, "시작"),
            (22, {}, "DYNAMIC_LIMIT"), (16, {}, "DYNAMIC_LIMIT"),
        ]:
            with self.subTest(value=value, changes=changes), patch.dict(self.range, changes), \
                    patch.object(self.iv, "run", side_effect=self.samples(value)), \
                    patch.object(self.sweep, "run") as sweep, \
                    patch.object(self.modes.get("hioki3532", "spot_measure"), "run") as peer:
                with self.assertRaisesRegex(RuntimeError, error):
                    self.executor().execute(sim=True, ack_warnings=True)
                sweep.assert_not_called()
                peer.assert_not_called()
        for row in self.store.list_runs():
            self.assertEqual(row["status"], "failed")
            self.assertEqual(row["summary"]["started_batches"], [["iv"]])
            self.assertNotIn("applied_params", row["summary"])

    def test_runtime_step_and_local_limits(self):
        self.range.pop("points")
        self.range.update(max=10, step=0.03)
        self.limits.data["drivers"]["keithley2400"]["voltage_V"]["hard"] = 6
        with patch.object(self.iv, "run", side_effect=self.samples(0.5, 6)), patch.object(self.sweep, "run") as out:
            with self.assertRaisesRegex(RuntimeError, "간격"):
                self.executor().execute(sim=True)
            self.range["step"] = 0.05
            with self.assertRaisesRegex(RuntimeError, "DYNAMIC_LIMIT"):
                self.executor().execute(sim=True)
            out.assert_not_called()

    def test_shadowed_defaults_and_decimal_interval(self):
        self.graph.nodes["iv"].config["params"]["compliance_v"] = 0.5
        self.limits.data["drivers"]["keithley2400"]["voltage_V"]["hard"] = 0.5
        self.cfg["params"]["segments"] = "0->25/10"
        self.cfg["param_bindings"]["segments"] = {
            "start": "analysis.abs_V - 0.1", "stop": "analysis.abs_V",
            "step": 0.1, "min": 0.2, "max": 0.3}
        with patch.object(self.iv, "run", side_effect=self.samples(0.3)):
            _, summary, _ = self.executor().execute(sim=True)
        row, = summary["applied_params"]
        self.assertEqual(parse_voltage_segments(row["params"]["segments"]), [(1, 0.2), (1, 0.3)])

    def test_missing_later_iteration_never_reuses_bound_params(self):
        self.cfg.pop("depends_on")
        self.graph.groups["measure"].repeat = 2
        with patch.object(self.iv, "run", side_effect=self.samples(0.5, None)), \
                patch.object(self.sweep, "run", wraps=self.sweep.run) as sweep:
            with self.assertRaisesRegex(RuntimeError, "MISSING"):
                self.executor().execute(sim=True)
            self.assertEqual(sweep.call_count, 1)
        run, = self.store.list_runs()
        self.assertEqual(len(run["summary"]["applied_params"]), 1)

    def test_dynamic_point_count_and_loop_collision(self):
        self.graph.nodes["analysis"].config["expr"] = "abs_V = abs(meas_V)\nn = meas_V * 10"
        self.graph.nodes["analysis"].outputs.append("n")
        self.graph.nodes["analysis"].output_specs["n"] = PortSpec("number")
        self.range["points"] = "analysis.n"
        with patch.object(self.iv, "run", side_effect=self.samples(0.5, 0.55)), \
                patch.object(self.sweep, "run", wraps=self.sweep.run) as sweep:
            _, summary, _ = self.executor().execute(sim=True)
            self.assertTrue(summary["applied_params"][0]["params"]["segments"].endswith("/5"))
            with self.assertRaisesRegex(RuntimeError, "점 수"):
                self.executor().execute(sim=True)
            self.assertEqual(sweep.call_count, 1)
        group = self.graph.groups["measure"]
        group.loop_mode, group.for_var, group.for_values = "for", "segments", "1,2"
        self.assertIn("루프 변수", str(self.graph.describe_plan(self.modes)["errors"]))

    @patch.dict(os.environ, {"QT_QPA_PLATFORM": "offscreen"})
    def test_studio_mode_change_clears_old_dynamic_settings(self):
        try:
            from PySide6.QtWidgets import QApplication, QComboBox, QPlainTextEdit, QPushButton
            from lablive.core.studio import StudioWindow
        except ImportError as exc:
            self.skipTest(str(exc))
        app = QApplication.instance() or QApplication([])
        self.cfg.pop("required_role")
        with patch("lablive.config._home", None):
            win = StudioWindow(home=str(self.home), sim=True)
            try:
                win.load_graph(self.graph)
                win._rebuild_inspector("sweep")
                form = win.insp_layout.itemAt(0).widget()
                box = next(c for c in form.findChildren(QComboBox) if c.findData("dc_bias_hold") >= 0)
                self.assertIn("segments", form.findChild(QPlainTextEdit, "param_bindings").toPlainText())
                box.setCurrentIndex(box.findData("dc_bias_hold"))
                next(b for b in form.findChildren(QPushButton) if "노드 설정 적용" in b.text()).click()
                cfg = win.graph.nodes["sweep"].config
                self.assertEqual(cfg["mode"], "dc_bias_hold")
                self.assertFalse(cfg.get("param_bindings"))
                self.assertNotIn("segments", cfg["params"])
                self.assertFalse(win.graph.describe_plan(win.mode_reg)["errors"])
            finally:
                win.close()
                app.processEvents()

    @patch.dict(os.environ, {"QT_QPA_PLATFORM": "offscreen"})
    def test_studio_binding_and_unit_preview(self):
        try:
            from PySide6.QtWidgets import QApplication, QPlainTextEdit, QPushButton, QMessageBox
            from lablive.core.studio import PlanPreviewDialog, StudioWindow
        except ImportError as exc:
            self.skipTest(str(exc))
        app = QApplication.instance() or QApplication([])
        with patch("lablive.config._home", None):
            win = StudioWindow(home=str(self.home), sim=True)
            try:
                cfg = self.cfg.pop("param_bindings")
                win.load_graph(self.graph)
                win._rebuild_inspector("sweep")
                form = win.insp_layout.itemAt(0).widget()
                form.findChild(QPlainTextEdit, "param_bindings").setPlainText(json.dumps(cfg))
                next(b for b in form.findChildren(QPushButton) if "장비 연결 설정" in b.text()).click()
                dlg = PlanPreviewDialog(win, win.graph, win.mode_reg)
                self.assertTrue(dlg.run_button.isEnabled(), dlg.warn_lbl.text())
                self.assertIn("analysis.abs_V", dlg.plan_txt.toPlainText())
                win.graph.nodes["analysis"].output_specs["abs_V"] = PortSpec("number", "A")
                dlg.refresh()
                self.assertFalse(dlg.run_button.isEnabled())
                with patch.object(QMessageBox, "warning") as warning:
                    win.start_run(skip_preview=True)
                    warning.assert_called_once()
                    self.assertFalse(win._running)
            finally:
                win.close()
                app.processEvents()
