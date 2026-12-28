import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from lablive.core.flow import FlowGraph, FlowGroup, FlowNode, PortSpec
from lablive.core.group_library import GroupLibrary, device_roles, public_ports


class TestGroupLibrary(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.library = GroupLibrary(self.home / "groups")
        self.source = g = FlowGraph()
        g.add_group(FlowGroup("root", "Bias", x=10, y=20))
        g.add_group(FlowGroup("inner", "Measure", parent_group_id="root", x=30))
        g.add_node(FlowNode("smu", "instrument", "SMU", x=50, group_id="inner",
                            config={"driver": "keithley2400", "mode": "dc_bias_hold",
                                    "group_role": "bias", "address": "SIM-A", "params": {"voltage_v": 1}},
                            outputs=["record", "meas_V"], output_specs={
                                "meas_V": PortSpec("number", "V", description="측정 전압")}))
        g.add_node(FlowNode("calc", "math", "Calc", group_id="root", inputs=["in"],
                            outputs=["record", "value"], config={"expr": "value = meas_V"},
                            input_specs={"in": PortSpec("number", "V", True)}))
        g.add_edge("smu", "meas_V", "calc", "in")
        g.add_node(FlowNode("external", "sink", "Outside", inputs=["in"]))
        g.add_edge("calc", "value", "external", "in")
        self.library.save(g, "root", "Bias")

    def test_independent_instances_roundtrip(self):
        graph = FlowGraph()
        self.library.place(graph, "Bias", 1, "A", x=100)
        self.library.place(graph, "Bias", 1, "B", x=900)
        self.assertEqual(graph.groups["A__inner"].parent_group_id, "A")
        self.assertEqual(graph.nodes["A__smu"].x, 140)
        self.assertEqual(len(graph.edges), 2)
        a = graph.nodes[device_roles(graph, "A")["bias"]]
        a.config["params"]["voltage_v"] = 2
        a.config["address"] = "SIM-B"
        loaded = FlowGraph.load_json(graph.save_json(self.home / "flow.json"))
        self.assertEqual(loaded.port_errors(), [])
        self.assertEqual(loaded.nodes["A__smu"].config, a.config)
        template, root = self.library.load("Bias", 1)
        self.assertEqual(loaded.nodes["B__smu"].config, template.nodes["smu"].config)
        self.assertEqual(template.nodes["smu"].config["address"], "SIM-A")
        self.assertEqual(template.nodes["smu"].config["params"]["voltage_v"], 1)
        self.assertEqual(loaded.groups["B"].library_version, 1)
        ports = public_ports(template, root)
        self.assertEqual(next(p.spec for p in ports if p.key == "meas_V").unit, "V")
        self.assertTrue(next(p.spec for p in ports if p.direction == "input").required)
        self.assertEqual([e.dst_node for e in loaded.outgoing("A__smu")], ["A__calc"])

    def test_replace_preview_keeps_compatible_wires_and_local_binding(self):
        graph = FlowGraph()
        for key in ("A", "B"):
            self.library.place(graph, "Bias", 1, key)
        graph.add_node(FlowNode("outside", "sink", "Sink", inputs=["in"]))
        broken = graph.add_edge("A__calc", "value", "outside", "in")
        keep = graph.add_edge("A__smu", "meas_V", "outside", "in")
        draft = FlowGraph.from_dict(graph.to_dict())
        draft.nodes["A__calc"].outputs = ["record", "new"]
        draft.nodes["A__calc"].config["expr"] = "new = meas_V * 2"
        self.assertEqual(self.library.save(draft, "A", "Bias"), 2)
        graph.nodes["A__smu"].config["address"] = "SIM-B"
        updated, lost = self.library.preview_replace(graph, "A", 2)
        self.assertEqual(lost, [broken])
        self.assertIn(broken, graph.edges)
        self.assertNotIn(broken, updated.edges)
        self.assertIn(keep, updated.edges)
        self.assertEqual(updated.groups["A"].library_version, 2)
        self.assertEqual(updated.groups["B"].library_version, 1)
        self.assertEqual(updated.nodes["A__smu"].config["address"], "SIM-B")
        self.assertEqual(updated.nodes["B__calc"].outputs, ["record", "value"])
        self.assertEqual(updated.port_errors(), [])
        self.assertEqual(self.library.versions(), [("Bias", 1), ("Bias", 2)])

    def test_nested_instances_scope_identical_roles(self):
        bundle = FlowGraph()
        bundle.add_group(FlowGroup("parent", "Parent"))
        for name in ("left", "right"):
            self.library.place(bundle, "Bias", 1, name).parent_group_id = "parent"
        self.library.save(bundle, "parent", "Pair")
        dest = FlowGraph()
        self.library.place(dest, "Pair", 1, "P")
        self.assertEqual(device_roles(dest, "P"), {
            "left/bias": "P__left__smu", "right/bias": "P__right__smu",
        })

    def test_implicit_ports_survive_same_version_and_legacy_files(self):
        g = FlowGraph()
        g.add_group(FlowGroup("root", "Implicit"))
        g.add_node(FlowNode("send", "control", "Send", group_id="root"))
        g.add_node(FlowNode("recv", "sink", "Receive", group_id="root"))
        self.library.save(g, "root", "Implicit")
        path = self.library.directory / "Implicit.v1.json"
        for legacy in (False, True):
            with self.subTest(legacy=legacy):
                if legacy:
                    data = json.loads(path.read_text(encoding="utf-8"))
                    data["ports"] = []
                    path.write_text(json.dumps(data), encoding="utf-8")
                graph = FlowGraph()
                self.library.place(graph, "Implicit", 1, "A")
                graph.add_node(FlowNode("outside", "math", "Outside"))
                graph.add_edge("A__send", "record", "outside", "in")
                graph.add_edge("outside", "record", "A__recv", "in")
                updated, lost = self.library.preview_replace(graph, "A", 1)
                self.assertEqual(lost, [])
                self.assertEqual(updated.edges, graph.edges)
                self.assertEqual(updated.port_errors(), [])

    def test_duplicate_role_recovery_and_case_insensitive_versions(self):
        self.assertEqual(self.library.save(self.source, "root", "bias"), 2)
        self.assertEqual(self.library.versions("BIAS"), [("Bias", 1), ("Bias", 2)])
        graph = FlowGraph()
        self.library.place(graph, "BIAS", 1, "A")
        graph.nodes["A__smu"].config["address"] = "SIM-B"
        graph.add_node(FlowNode("other", "instrument", "Other", group_id="A",
                                config={"driver": "keithley2400", "group_role": "bias", "address": "SIM-C"}))
        with self.assertRaisesRegex(ValueError, "중복 장비 역할"):
            self.library.save(graph, "A", "Bias")
        warnings = []
        restored, _ = self.library.preview_replace(graph, "A", 1, warnings=warnings)
        self.assertIn("bias", warnings[0])
        self.assertEqual(restored.nodes["A__smu"].config["address"], "SIM-A")
        self.assertIn("other", graph.nodes)
        self.assertNotIn("other", restored.nodes)

    @patch.dict(os.environ, {"QT_QPA_PLATFORM": "offscreen"})
    def test_parent_dialog_respects_nested_role_and_socket_directions(self):
        try:
            from PySide6.QtWidgets import QApplication
            from lablive.core.studio import GroupSaveDialog
        except ImportError as exc:
            self.skipTest(str(exc))
        app = QApplication.instance() or QApplication([])
        smu = self.source.nodes["smu"]
        smu.config.pop("group_role")
        smu.inputs = ["bad"]
        smu.outputs = ["meas_V", "meas_V"]
        self.library.save(self.source, "root", "Auto")
        self.library.save(self.source, "root", "Auto")
        g = FlowGraph()
        g.add_group(FlowGroup("parent", "Parent"))
        self.library.place(g, "Auto", 1, "inst_1").parent_group_id = "parent"
        g.add_node(FlowNode("sink", "sink", "Sink", group_id="parent", outputs=["bad"]))
        dlg = GroupSaveDialog(None, g, "parent")
        try:
            dlg.apply_to(g)
            ports = public_ports(g, "parent")
            self.assertEqual([p.key for p in ports if p.node == "inst_1__smu"], ["meas_V", "record"])
            self.assertEqual([p.key for p in ports if p.node == "sink"], ["in"])
            self.assertEqual(g.nodes["inst_1__smu"].config["group_role"], "smu")
            self.library.save(g, "parent", "Pair")
            g.nodes["inst_1__smu"].config["address"] = "SIM-B"
            updated, _ = self.library.preview_replace(g, "inst_1", 2)
            self.assertEqual(updated.nodes["inst_1__smu"].config["address"], "SIM-B")
        finally:
            dlg.close()
            app.processEvents()

    def test_required_boundary_and_cycle(self):
        g = self.source
        g.nodes["smu"].group_id = None
        self.library.save(g, "root", "Math")
        dest = FlowGraph()
        self.library.place(dest, "Math", 1, "M")
        self.assertIn("필수 입력", dest.port_errors()[0])
        g.groups["root"].parent_group_id = "inner"
        with self.assertRaisesRegex(ValueError, "순환"):
            self.library.save(g, "root", "Loop")
        self.assertEqual(self.library.versions("Loop"), [])

    @patch.dict(os.environ, {"QT_QPA_PLATFORM": "offscreen"})
    def test_studio_save_place_and_cancel_replace(self):
        try:
            from PySide6.QtWidgets import QApplication, QDialog, QInputDialog, QMessageBox
            from lablive.core.studio import GroupSaveDialog, StudioWindow
        except ImportError as exc:
            self.skipTest(str(exc))
        app = QApplication.instance() or QApplication([])
        with patch("lablive.config._home", None):
            win = StudioWindow(home=str(self.home), sim=True)
            try:
                win.load_graph(self.source)
                win.engine.sink_buffers["external"] = [{"value": 2}]
                with patch.object(GroupSaveDialog, "exec", return_value=QDialog.Accepted):
                    win._save_group_version("root")
                self.assertEqual(win.graph.groups["root"].library_version, 2)
                with patch.object(QInputDialog, "getItem", return_value=("Bias v1", True)):
                    win._choose_group_version()
                    self.assertEqual(win._selected_group_id, "inst_1")
                    self.assertIs(win.engine.graph, win.graph)
                    self.assertEqual(win.engine.sink_buffers["external"], [{"value": 2}])
                    before = win.graph.to_dict()
                    with patch.object(QMessageBox, "question", return_value=QMessageBox.No):
                        win._choose_group_version("root")
                    self.assertEqual(win.graph.to_dict(), before)
                    win.delete_selected()
                    self.assertNotIn("inst_1", win.graph.groups)
                    self.assertIn("inst_1__smu", win.graph.nodes)
                    with patch.object(QMessageBox, "warning", side_effect=AssertionError):
                        win._choose_group_version()
                    self.assertEqual(win._selected_group_id, "inst_2")
            finally:
                win.close()
                app.processEvents()
