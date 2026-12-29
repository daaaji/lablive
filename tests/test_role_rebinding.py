import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from lablive.core.driver import DriverRegistry
from lablive.core.flow import FlowEngine, FlowGraph, FlowGroup, FlowNode, PortSpec, WorkflowExecutor, offline_iv_flow
from lablive.core.group_library import GroupLibrary
from lablive.core.modes import ModeRegistry
from lablive.core.safety import LimitsStore
from lablive.core.store import LabStore


def install_sim_probe(home):
    drivers, modes = home / "drivers", home / "modes"
    drivers.mkdir(exist_ok=True)
    modes.mkdir(exist_ok=True)
    (drivers / "probe.yaml").write_text(
        "name: other_smu\nmodel: Lab Example SMU\nroles: [source_meter]\n", encoding="utf-8")
    (modes / "probe.py").write_text("""
from lablive.core import modes

class Probe(modes.InstrumentMode):
    driver = "other_smu"
    name = "iv_sweep"
    label = "Simulated I-V"
    params = modes.K2400IvSweepMode.params
    outputs = ["volts", "amps", "target"]
    output_units = {"volts": "V", "amps": "A", "target": "V"}
    output_metadata = {
        "volts": {"quantity": "voltage", "value_kind": "measurement"},
        "amps": {"quantity": "current", "value_kind": "measurement"},
        "target": {"quantity": "voltage", "value_kind": "setpoint"},
    }

    def run(self, ctx):
        assert ctx.sim
        ctx.emit({"volts": -0.5, "amps": 0.001, "target": 2})
        return {}
""", encoding="utf-8")
    return drivers, modes


def design():
    g = offline_iv_flow()
    for key in ("iv", "sweep"):
        g.nodes[key].config.update(driver="keithley2400")
    g.nodes["iv"].config["address"] = "GPIB0::23::INSTR"
    g.add_group(FlowGroup("outer", "Loop", loop_mode="for", for_var="trial", for_values="1,2"))
    g.groups["measure"].parent_group_id = "outer"
    g.add_group(FlowGroup("gate", "Gate", order=2, parent_group_id="outer",
                          loop_mode="if", while_expr="iv.meas_I_A > 0 and analysis.abs_V < 1"))
    g.nodes["sweep"].group_id = "gate"
    g.nodes["sweep"].config["param_bindings"] = {"segments": {
        "start": "iv.meas_V - 0.1", "stop": "iv.meas_V + 0.1", "points": 5, "min": -1, "max": 1}}
    return g


class TestRoleRebinding(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        drivers, modes = install_sim_probe(self.home)
        self.drivers = DriverRegistry().load_all(extra_dirs=(drivers,))
        self.modes = ModeRegistry().load_all(extra_dirs=(modes,))
        self.store = LabStore(self.home / "db.sqlite")
        self.graph = design()
        self.cfg = self.graph.nodes["iv"].config
        self.cfg.update(driver="other_smu", address="SIM-OTHER",
                        output_map={"meas_V": "volts", "meas_I_A": "amps"})

    def executor(self):
        return WorkflowExecutor(self.graph, FlowEngine(self.graph), self.drivers, self.modes, self.store,
                                LimitsStore(self.home / "limits.json", self.drivers.limits_defaults()),
                                self.home / "bench.yaml", log=lambda _: None)

    def test_rebound_loop_wire_branch_and_dynamic_parameter(self):
        self.graph = FlowGraph.load_json(self.graph.save_json(self.home / "rebound.json"))
        ex = self.executor()
        rid, summary, status = ex.execute(sim=True)
        self.assertEqual(status, "completed")
        self.assertEqual([r["verdict"] for r in summary["branch_results"]], ["PASS", "PASS"])
        self.assertEqual([r["inputs"] for r in summary["applied_params"]], [{"iv.meas_V": -0.5}] * 2)
        self.assertEqual(ex.engine.variables.resolve("analysis", "abs_V"), 0.5)
        binding = self.store.get_run(rid)["params"]["bindings"]["iv"]
        self.assertEqual(binding["output_map"], self.cfg["output_map"])
        self.assertEqual(binding["driver"], "other_smu")
        original = [s for s in self.store.get_series(rid) if "volts" in s["columns"]]
        self.assertEqual([dict(zip(s["columns"], row)) for s in original for row in s["rows"]],
                         [{"volts": -0.5, "amps": 0.001, "target": 2}] * 2)

    def test_yaml_empty_metadata_inherits_but_empty_mapping_clears(self):
        (self.home / "modes" / "aliases.yaml").write_text("""
- driver: keithley2400
  name: inherit
  base_mode: iv_sweep
  output_metadata:
- driver: keithley2400
  name: reset
  base_mode: iv_sweep
  output_metadata: {}
- driver: other_smu
  name: blank
  output_metadata: null
""", encoding="utf-8")
        self.modes.load_all(extra_dirs=(self.home / "modes",))
        base = self.modes.get("keithley2400", "iv_sweep")
        self.assertEqual(self.modes.get("keithley2400", "inherit").output_metadata, base.output_metadata)
        self.assertEqual(self.modes.get("keithley2400", "reset").output_metadata, {})
        self.assertEqual(self.modes.get("other_smu", "blank").output_metadata, {})

    def test_plain_scope_array_reference_before_open(self):
        self.graph = FlowGraph()
        self.graph.add_node(FlowNode("scope", "instrument", "Scope", outputs=["V"],
                                    config={"driver": "agilent_dso6104a", "mode": "scope_capture"}))
        self.graph.add_node(FlowNode("calc", "math", "Calc", outputs=["y"],
                                    config={"expr": "y = scope.V + 1"}))
        self.assertIn("scope.V", str(self.graph.describe_plan(self.modes)["errors"]))
        with patch("lablive.core.bench.resolve_devices") as resolve:
            with self.assertRaisesRegex(ValueError, "scope.V"):
                self.executor().execute(sim=True)
            resolve.assert_not_called()

    def test_duplicate_and_non_role_mapping_before_open(self):
        with patch("lablive.core.bench.resolve_devices") as resolve:
            self.cfg["output_map"]["meas_I_A"] = "volts"
            with self.assertRaisesRegex(RuntimeError, "중복 연결"):
                self.executor().execute(sim=True)
            self.cfg["output_map"]["meas_I_A"] = "amps"
            self.cfg.pop("required_role")
            with self.assertRaisesRegex(RuntimeError, "역할 노드"):
                self.executor().execute(sim=True)
            resolve.assert_not_called()

    def test_unsupported_outputs_block_before_open(self):
        mode = self.modes.get("other_smu", "iv_sweep")
        self.graph.nodes["sweep"].config.pop("param_bindings")
        with patch("lablive.core.bench.resolve_devices") as resolve:
            for field, value, reason in [("quantity", "potential_offset", "물리량"),
                                         ("value_kind", "setpoint", "값 구분"), ("shape", "array", "형태")]:
                with patch.dict(mode.output_metadata["volts"], {field: value}):
                    error = ValueError if field == "shape" else RuntimeError
                    with self.assertRaisesRegex(error, reason):
                        self.executor().execute(sim=True)
            with patch.dict(mode.output_units, {"volts": "mV"}):
                with self.assertRaisesRegex(RuntimeError, "단위"):
                    self.executor().execute(sim=True)
            self.cfg["output_map"].pop("meas_V")
            with self.assertRaisesRegex(RuntimeError, "출력 누락"):
                self.executor().execute(sim=True)
            self.graph.edges.clear()
            with self.assertRaisesRegex(ValueError, "필수 입력"):
                self.executor().execute(sim=True)
            resolve.assert_not_called()

    def test_mapping_preview_and_legacy_library(self):
        plan = self.graph.compile_plan(self.modes).snapshot()
        self.cfg["output_map"]["meas_V"] = "target"
        with self.assertRaisesRegex(ValueError, "미리보기"):
            self.executor().execute(sim=True, expected_plan=plan)
        lib = GroupLibrary(self.home / "groups")
        g = design()
        lib.save(g, "outer", "Original")
        path = lib.directory / "Original.v1.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        for port in data["ports"]:
            for k in ("quantity", "value_kind", "shape"):
                port["spec"].pop(k)
        for node in data["graph"]["nodes"]:
            for direction in ("input_specs", "output_specs"):
                for spec in node[direction].values():
                    for k in ("quantity", "value_kind", "shape"):
                        spec.pop(k)
        path.write_text(json.dumps(data), encoding="utf-8")
        lib.load("Original", 1)

    def test_scope_requires_array_port(self):
        self.graph = FlowGraph()
        scope = self.graph.add_node(FlowNode("scope", "instrument", "Scope", outputs=["signal"],
            config={"required_role": "oscilloscope", "driver": "agilent_dso6104a",
                    "mode": "scope_capture", "params": {"channel": 1, "points": 100},
                    "output_map": {"signal": "V"}},
            output_specs={"signal": PortSpec("number", "V", quantity="voltage", value_kind="measurement")}))
        self.graph.add_node(FlowNode("out", "sink", "Waveform"))
        self.graph.add_edge("scope", "signal", "out", "in")
        with patch("lablive.core.bench.resolve_devices") as resolve:
            with self.assertRaisesRegex(RuntimeError, "형태"):
                self.executor().execute(sim=True)
            resolve.assert_not_called()
        scope.output_specs["signal"] = PortSpec("number", "V", quantity="voltage",
                                                value_kind="measurement", shape="array")
        ex = self.executor()
        self.assertEqual(ex.execute(sim=True)[2], "completed")
        self.assertTrue(ex.engine.sink_rows("out")[0]["signal"])

    @patch.dict(os.environ, {"QT_QPA_PLATFORM": "offscreen"})
    @patch("lablive.config._home", None)
    def test_studio_reconnect_preserves_design(self):
        try:
            from PySide6.QtWidgets import QApplication, QComboBox, QLabel, QPushButton
            from lablive.core.studio import StudioWindow
        except ImportError as exc:
            self.skipTest(str(exc))
        app = QApplication.instance() or QApplication([])
        win = StudioWindow(home=str(self.home), sim=True)
        try:
            graph = design()
            before = graph.to_dict()
            win.load_graph(graph)
            win._rebuild_inspector("iv")
            form = win.insp_layout.itemAt(0).widget()
            combos = form.findChildren(QComboBox)
            driver = next(c for c in combos if c.findData("other_smu") >= 0)
            driver.setCurrentIndex(driver.findData("other_smu"))
            self.assertTrue(any("출력 누락" in l.text() for l in form.findChildren(QLabel)))
            for selector, key in zip([c for c in combos if c.findData("volts") >= 0], ["volts", "amps"]):
                selector.setCurrentIndex(selector.findData(key))
            next(b for b in form.findChildren(QPushButton) if "장비 연결 설정" in b.text()).click()
            after = graph.to_dict()
            for k in ("groups", "edges"):
                self.assertEqual(before[k], after[k])
            self.assertEqual(graph.nodes["iv"].config["address"], "")
            self.assertEqual(graph.nodes["iv"].config["output_map"], self.cfg["output_map"])
            self.assertFalse(win.binding_errors(graph))
        finally:
            win.close()
            app.processEvents()
