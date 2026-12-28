import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from lablive.core.binding import check_bindings
from lablive.core.driver import DriverRegistry
from lablive.core.flow import FlowEngine, FlowGraph, FlowGroup, FlowNode, PortSpec, WorkflowExecutor, offline_iv_flow
from lablive.core.group_library import GroupLibrary
from lablive.core.modes import ModeRegistry
from lablive.core.recipe import RecipeRegistry
from lablive.core.safety import HardLimitError, LimitsStore
from lablive.core.store import LabStore


class TestOfflineBinding(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.graph = offline_iv_flow()

    def executor(self):
        self.drivers = DriverRegistry().load_all()
        self.modes = ModeRegistry().load_all()
        self.store = LabStore(self.home / "db.sqlite")
        self.limits = LimitsStore(self.home / "limits.json", self.drivers.limits_defaults())
        self.status = {}
        return WorkflowExecutor(self.graph, FlowEngine(self.graph), self.drivers, self.modes,
                                self.store, self.limits, self.home / "bench.yaml", log=lambda _: None,
                                status_callback=self.status.__setitem__)

    def bind(self):
        for nid in ("iv", "sweep"):
            self.graph.nodes[nid].config["driver"] = "keithley2400"

    def test_offline_roundtrip_and_dependency_order(self):
        with patch.object(DriverRegistry, "load_all", side_effect=AssertionError):
            graph = FlowGraph.load_json(self.graph.save_json(self.home / "offline.json"))
            self.assertFalse(graph.describe_plan()["errors"])
            graph.nodes["analysis"].config["expr"] = "abs_V = abs(missing_V)"
            self.assertIn("missing_V", graph.describe_plan()["errors"][0])
            graph.nodes["sweep"].step_order = 1
            graph.nodes["analysis"].input_specs["in"] = PortSpec("number", "A", True)
            errors = "\n".join(graph.describe_plan()["errors"])
            self.assertIn("단위 불일치", errors)
            self.assertIn("이전 스텝", errors)
            graph.nodes["sweep"].config["depends_on"] = "missing"
            self.assertIn("missing", graph.describe_plan()["errors"][-1])
            library = GroupLibrary(self.home / "groups")
            library.save(self.graph, "measure", "Offline")
            placed = FlowGraph()
            library.place(placed, "Offline", 1, "A")
            self.assertEqual(placed.nodes["A__sweep"].config["depends_on"], "A__analysis")
            self.assertFalse(placed.describe_plan()["errors"])

    def test_unbound_role_mode_and_range_fail_before_open(self):
        ex = self.executor()
        with patch("lablive.core.bench.resolve_devices") as resolve:
            with self.assertRaisesRegex(RuntimeError, "미연결"):
                ex.execute(sim=True)
            self.assertEqual(set(self.status), {"iv", "sweep"})
            self.bind()
            sweep = self.graph.nodes["sweep"].config
            sweep["driver"] = "hioki3532"
            with self.assertRaisesRegex(RuntimeError, "역할"):
                ex.execute(sim=True)
            sweep["driver"] = "keithley2400"
            sweep["mode"] = "missing"
            with self.assertRaisesRegex(RuntimeError, "missing"):
                ex.execute(sim=True)
            sweep["mode"] = "voltage_segment_sweep"
            sweep["params"]["segments"] = "0,25"
            with self.assertRaisesRegex(HardLimitError, "sweep"):
                ex.execute(sim=True)
            sweep["params"]["segments"] = "0,1"
            group = self.graph.groups["measure"]
            group.loop_mode, group.for_var, group.for_values = "for", "ilim_a", "0.001,2"
            with self.assertRaisesRegex(HardLimitError, "sweep"):
                ex.execute(sim=True)
            resolve.assert_not_called()
        report = check_bindings(self.graph, self.graph.compile_plan(), self.drivers, self.modes,
                                self.limits, sim=False)
        self.assertIn("주소", report.errors["iv"])

    def test_bound_sim_and_failed_analysis_gate(self):
        self.bind()
        ex = self.executor()
        rid, summary, status = ex.execute(sim=True)
        self.assertEqual(status, "completed")
        self.assertEqual(summary["started_batches"], [["iv"], ["sweep"]])
        self.assertEqual(self.store.get_run(rid)["params"]["bindings"]["iv"]["role"], "source_meter")
        self.assertTrue(self.store.get_run(rid)["params"]["bindings"]["iv"]["address"])
        self.graph.nodes["analysis"].config["expr"] = "abs_V = 1 / 0"
        with patch.object(self.modes.get("keithley2400", "voltage_segment_sweep"), "run") as run:
            with self.assertRaisesRegex(RuntimeError, "선행 분석 미완료"):
                ex.execute(sim=True)
            run.assert_not_called()

    def test_plugin_role_and_operation_without_manufacturer_table(self):
        self.graph = FlowGraph()
        cfg = {"driver": "test_probe", "address": "SIM-PROBE", "required_role": "test_sensor",
               "mode": "read_identity"}
        self.graph.add_node(FlowNode("probe", "instrument", "Probe", config=cfg, outputs=["*IDN?"],
                                     output_specs={"*IDN?": PortSpec("string")}))
        ex = self.executor()
        drivers = self.home / "drivers"
        modes = self.home / "modes"
        drivers.mkdir()
        modes.mkdir()
        (drivers / "probe.yaml").write_text("name: test_probe\nroles: [test_sensor]\n", encoding="utf-8")
        (modes / "read.yaml").write_text(
            "driver: test_probe\nname: read_identity\ncommands: ['*IDN?']\n"
            "outputs: ['*IDN?']\noutput_types: {'*IDN?': string}\n", encoding="utf-8")
        self.drivers.load_all(extra_dirs=(drivers,))
        self.modes.load_all(extra_dirs=(modes,))
        rid, _, status = ex.execute(sim=True)
        self.assertEqual(status, "completed")
        binding = self.store.get_run(rid)["params"]["bindings"]["probe"]
        self.assertEqual((binding["driver"], binding["role"]), ("test_probe", "test_sensor"))
        self.graph.nodes["probe"].output_specs["*IDN?"] = PortSpec("number")
        with self.assertRaisesRegex(RuntimeError, "자료형"):
            ex.execute(sim=True)

    def test_skipped_child_cannot_reuse_prior_iteration(self):
        self.bind()
        parent = self.graph.groups["measure"]
        parent.loop_mode, parent.for_var, parent.for_values = "for", "cycle", "1,2"
        self.graph.add_group(FlowGroup("pre", "Pre", parent_group_id="measure", loop_mode="while",
                                       while_expr="cycle == 1 and iter_idx == 1", max_iters=1))
        self.graph.nodes["iv"].group_id = "pre"
        ex = self.executor()
        mode = self.modes.get("keithley2400", "voltage_segment_sweep")
        with patch.object(mode, "run", wraps=mode.run) as sweep:
            with self.assertRaisesRegex(RuntimeError, "선행 분석 미완료"):
                ex.execute(sim=True)
            self.assertEqual(sweep.call_count, 1)

    def test_hold_conflict_read_only_and_loop_reentry(self):
        self.graph = FlowGraph()
        group = self.graph.add_group(FlowGroup("seq", "Sequence"))
        for key, step, mode in (("hold", 1, "dc_bias_hold"), ("other", 2, "iv_sweep")):
            self.graph.add_node(FlowNode(key, "instrument", key, group_id="seq", step_order=step,
                                        config={"driver": "keithley2400", "mode": mode}))
        ex = self.executor()
        with patch("lablive.core.bench.resolve_devices") as resolve:
            with self.assertRaisesRegex(RuntimeError, "Hold"):
                ex.execute(sim=True)
            self.assertEqual(set(self.status), {"hold", "other"})
            group.repeat = 2
            self.graph.nodes["hold"].step_order = 3
            with self.assertRaisesRegex(RuntimeError, "다음 반복"):
                ex.execute(sim=True)
            resolve.assert_not_called()
        self.graph.nodes["hold"].step_order = 1
        self.graph.nodes["other"].config["mode"] = "status_check"
        self.assertEqual(ex.execute(sim=True)[2], "completed")

    def test_loop_defaults_match_executor_for_hold_claims(self):
        self.graph = FlowGraph()
        group = self.graph.add_group(FlowGroup("seq", "Loop", for_values="1,2", max_iters=0))
        for step, mode in enumerate(("iv_sweep", "dc_bias_hold"), 1):
            self.graph.add_node(FlowNode(mode, "instrument", mode, group_id="seq", step_order=step,
                                        config={"driver": "keithley2400", "mode": mode}))
        ex = self.executor()
        for kind in ("For", "while", "WHILE"):
            with self.subTest(kind=kind), patch("lablive.core.bench.resolve_devices") as resolve:
                group.loop_mode = kind
                with self.assertRaisesRegex(RuntimeError, "다음 반복"):
                    ex.execute(sim=True)
                resolve.assert_not_called()
        group.loop_mode = None
        report = check_bindings(self.graph, self.graph.compile_plan(), self.drivers, self.modes,
                                self.limits, sim=True)
        self.assertFalse(report.errors)

    def test_preview_and_runtime_pause_only_same_gpib_board(self):
        self.graph = FlowGraph()
        self.graph.add_group(FlowGroup("group", "Group"))
        self.graph.add_node(FlowNode("sweep", "instrument", "Sweep", group_id="group",
                                    config={"driver": "hioki3532", "mode": "cf_sweep",
                                            "address": "GPIB0::10::INSTR"}))
        addresses = ["GPIB0::23::INSTR", "GPIB1::24::INSTR", "COM3", "ASRL4::INSTR"]
        for idx, addr in enumerate(addresses):
            self.graph.add_node(FlowNode(f"hold{idx}", "instrument", "Hold", config={
                "driver": "keithley2400", "mode": "dc_bias_hold", "address": addr}))
        ex = self.executor()
        for registry in (None, self.drivers):
            warnings = self.graph.describe_plan(self.modes, hybrid_live=True, driver_registry=registry)["warnings"]
            self.assertEqual(len(warnings), 1)
            self.assertIn(addresses[0], warnings[0])
        paused = set()
        abort = threading.Event()

        def observe(ctx):
            paused.update(ex._paused_drivers)
            abort.set()
            return {}

        with patch.object(self.modes.get("keithley2400", "dc_bias_hold"), "run", return_value={"hold": True}), \
                patch.object(self.modes.get("hioki3532", "cf_sweep"), "run", side_effect=observe):
            ex.execute(sim=True, hybrid_live=True, abort_event=abort)
        self.assertEqual(paused, {"hioki3532@GPIB0::10::INSTR", "keithley2400@GPIB0::23::INSTR"})
        self.graph.nodes["hold0"].config = {"driver": "newport1936", "mode": "live_monitor"}
        for registry in (None, self.drivers):
            self.assertFalse(self.graph.describe_plan(self.modes, driver_registry=registry)["warnings"])

    def test_optional_recipe_claim_matches_executor_regardless_of_order(self):
        recipes = RecipeRegistry().load_all()
        for names in (("cf_sweep", "smu_iv"), ("smu_iv", "cf_sweep")):
            with self.subTest(names=names):
                self.graph = FlowGraph()
                for idx, name in enumerate(names):
                    self.graph.add_node(FlowNode(str(idx), "source", name, config={"recipe": name}))
                ex = self.executor()
                plan = self.graph.compile_plan(self.modes, hybrid_live=True)
                report = check_bindings(self.graph, plan, self.drivers, self.modes, self.limits,
                                        sim=True, recipe_registry=recipes)
                self.assertEqual(set(report.errors), {"0", "1"})
                self.assertNotIn("detector", report.required_roles)
                with patch("lablive.core.bench.resolve_devices") as resolve:
                    with self.assertRaisesRegex(RuntimeError, "제어 충돌: smu"):
                        ex.execute(sim=True, hybrid_live=True, recipe_registry=recipes)
                    resolve.assert_not_called()
                self.assertEqual(self.status, report.errors)

    def test_channel_range_and_conflict(self):
        self.graph = FlowGraph()
        for key in ("a", "b"):
            self.graph.add_node(FlowNode(key, "instrument", key, config={
                "required_role": "oscilloscope", "mode": "scope_capture", "driver": "agilent_dso6104a",
                "params": {"channel": 1},
            }))
        ex = self.executor()
        with patch("lablive.core.bench.resolve_devices") as resolve:
            with self.assertRaisesRegex(RuntimeError, "제어 충돌"):
                ex.execute(sim=True)
            self.assertEqual(set(self.status), {"a", "b"})
            self.graph.nodes["b"].config["params"]["channel"] = 5
            with self.assertRaisesRegex(RuntimeError, "channel"):
                ex.execute(sim=True)
            resolve.assert_not_called()

    @patch.dict(os.environ, {"QT_QPA_PLATFORM": "offscreen"})
    def test_studio_unbound_design_and_binding(self):
        try:
            from PySide6.QtWidgets import QApplication, QComboBox, QPushButton, QMessageBox, QLabel
            from lablive.core.studio import StudioWindow, PlanPreviewDialog
        except ImportError as exc:
            self.skipTest(str(exc))
        app = QApplication.instance() or QApplication([])
        with patch("lablive.config._home", None):
            win = StudioWindow(home=str(self.home), sim=True)
            try:
                self.graph.nodes["iv"].config.update(driver=None, address=None, depends_on=None)
                self.graph.groups["measure"].library_name = "Offline"
                win.load_graph(self.graph)
                win._rebuild_group_inspector("measure")
                labels = win.insp_layout.itemAt(0).widget().findChildren(QLabel)
                self.assertTrue(any("미연결 주소" in label.text() for label in labels))
                with patch.object(QMessageBox, "information") as info:
                    win.check_offline()
                    self.assertIn("미연결", info.call_args.args[2])
                dlg = PlanPreviewDialog(win, self.graph, win.mode_reg)
                self.assertFalse(dlg.run_button.isEnabled())
                for nid in ("iv", "sweep"):
                    win._rebuild_inspector(nid)
                    form = win.insp_layout.itemAt(0).widget()
                    combo = next(c for c in form.findChildren(QComboBox) if c.findData("keithley2400") >= 0)
                    self.assertEqual(combo.currentData(), "")
                    if nid == "iv":
                        self.assertTrue(all(c.currentIndex() >= 0 for c in form.findChildren(QComboBox)))
                    combo.setCurrentIndex(combo.findData("keithley2400"))
                    next(b for b in form.findChildren(QPushButton) if "장비 연결 설정" in b.text()).click()
                dlg.refresh()
                self.assertTrue(dlg.run_button.isEnabled(), dlg.warn_lbl.text())
                sources = FlowGraph()
                for nid in ("left", "right"):
                    sources.add_node(FlowNode(nid, "source", nid, config={"recipe": "smu_iv"}))
                win.load_graph(sources)
                conflict = PlanPreviewDialog(win, sources, win.mode_reg)
                self.assertFalse(conflict.run_button.isEnabled())
                self.assertIn("제어 충돌: smu", conflict.warn_lbl.text())
                with patch("lablive.core.bench.resolve_devices") as resolve, \
                        patch.object(QMessageBox, "warning") as warning:
                    win.start_run(skip_preview=True)
                    self.assertIn("제어 충돌: smu", warning.call_args.args[2])
                    resolve.assert_not_called()
            finally:
                win.close()
                app.processEvents()
