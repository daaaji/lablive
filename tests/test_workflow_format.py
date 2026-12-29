import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from jsonschema import Draft202012Validator

from lablive.core.driver import DriverRegistry
from lablive.core.flow import (FlowEngine, FlowGraph, PresetLibrary, WorkflowExecutor,
                               default_cf_flow, default_iv_flow, offline_iv_flow)
from lablive.core.group_library import GroupLibrary
from lablive.core.modes import ModeRegistry
from lablive.core.safety import LimitsStore
from lablive.core.store import LabStore
from lablive.core.workflow_catalog import builtin_catalog
from lablive.core.workflow_format import FORMAT_VERSION, SCHEMA_PATH


PUBLIC = Path(__file__).resolve().parents[1] / "docs" / "workflow"
EXAMPLE = PUBLIC / "example.v1.json"


class TestWorkflowFormat(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.path = self.home / "design.json"

    def test_schema_catalog_and_builtin_roundtrips(self):
        schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
        Draft202012Validator.check_schema(schema)
        validator = Draft202012Validator(schema)
        catalog = json.loads((PUBLIC / "ports.v1.json").read_text(encoding="utf-8"))
        self.assertEqual(catalog, builtin_catalog())
        self.assertEqual(set(catalog["kinds"]), set(schema["$defs"]["node"]["properties"]["kind"]["enum"]))
        self.assertEqual(catalog["format_version"], FORMAT_VERSION)
        graphs = [PresetLibrary.load_preset(p["name"]) for p in PresetLibrary.list_presets()]
        for graph in graphs + [default_cf_flow(), default_iv_flow()]:
            with self.subTest(graph=graph.name):
                graph.save_json(self.path)
                raw = json.loads(self.path.read_text(encoding="utf-8"))
                validator.validate(raw)
                self.assertEqual(raw["format_version"], 1)
                self.assertEqual(FlowGraph.load_json(self.path).to_dict(), raw)

    def test_external_example_executes_without_instruments(self):
        graph = FlowGraph.load_json(EXAMPLE)
        self.assertEqual(graph.port_errors(), [])
        self.assertEqual(graph.describe_plan()["errors"], [])
        engine = FlowEngine(graph)
        drivers = DriverRegistry().load_all()
        ex = WorkflowExecutor(graph, engine, drivers, ModeRegistry().load_all(),
                              LabStore(self.home / "test.db"), LimitsStore(self.home / "limits.json"),
                              self.home / "bench.yaml", log=lambda _: None)
        with patch.object(drivers, "open_driver", side_effect=AssertionError):
            self.assertEqual(ex.execute(sim=True)[2], "completed")
        self.assertEqual(engine.sink_rows("result"), [{"ms": 10.0}])
        self.assertEqual(FlowGraph.load_json(graph.save_json(self.path)).to_dict(), graph.to_dict())

    def test_legacy_upgrade_and_nested_version(self):
        data = offline_iv_flow().to_dict()
        del data["format_version"]
        data["groups"][0]["loop_mode"] = "REPEAT"
        del data["edges"][0]["dst_port"]
        self.path.write_text(json.dumps(data), encoding="utf-8-sig")
        graph = FlowGraph.load_json(self.path)
        self.assertEqual(graph.edges[0].dst_port, "in")
        self.assertNotIn("format_version", json.loads(self.path.read_text(encoding="utf-8-sig")))
        upgraded = json.loads(graph.save_json(self.path).read_text(encoding="utf-8"))
        self.assertEqual(upgraded["format_version"], 1)
        self.assertEqual(upgraded["groups"][0]["loop_mode"], "repeat")
        library = GroupLibrary(self.home)
        library.save(graph, "measure", "Example")
        path = self.home / "Example.v1.json"
        wrapper = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(wrapper["format"], 1)
        self.assertEqual(wrapper["graph"].pop("format_version"), 1)
        path.write_text(json.dumps(wrapper), encoding="utf-8")
        library.load("Example", 1)
        wrapper["graph"]["format_version"] = 2
        path.write_text(json.dumps(wrapper), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "버전"):
            library.load("Example", 1)

    def test_reject_unsupported_versions_and_ambiguous_designs(self):
        data = offline_iv_flow().to_dict()
        for version in (None, True, False, 0, -1, 1.0, 2, "1"):
            with self.subTest(version=version), self.assertRaisesRegex(ValueError, "버전"):
                FlowGraph.from_dict(dict(data, format_version=version))
        for change, reason in [
            (lambda g: g["nodes"].append(g["nodes"][0]), "중복 ID"),
            (lambda g: g["groups"].append(g["groups"][0]), "중복 ID"),
            (lambda g: g["nodes"][0].update(kind="unsupported"), "kind"),
            (lambda g: g["nodes"][0].update(group_id="unknown"), "그룹 없음"),
            (lambda g: g["edges"][0].pop("src_port"), "src_port"),
            (lambda g: g["edges"][0].update(dst_port=""), "dst_port"),
            (lambda g: g["nodes"][0].update(outpts=["V"]), "outpts"),
            (lambda g: g["groups"][0].update(muted="false"), "muted"),
        ]:
            raw = offline_iv_flow().to_dict()
            change(raw)
            with self.subTest(reason=reason), self.assertRaisesRegex(ValueError, reason):
                FlowGraph.from_dict(raw)
        self.path.write_text('{"format_version":2,"format_version":1,"nodes":[],"edges":[]}', encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "중복 JSON"):
            FlowGraph.load_json(self.path)

    def test_dangling_edges_survive_and_block_execution(self):
        raw = offline_iv_flow().to_dict()
        raw["edges"][0]["src_port"] = "missing_voltage"
        self.path.write_text(json.dumps(raw), encoding="utf-8")
        graph = PresetLibrary.load_preset("design", self.home)
        self.assertIn("iv.missing_voltage", str(graph.port_errors()))
        graph.save_json(self.path)
        self.assertEqual(json.loads(self.path.read_text(encoding="utf-8"))["edges"], raw["edges"])
        ex = WorkflowExecutor(graph, FlowEngine(graph), None, None, None, None, "")
        with patch("lablive.core.bench.resolve_devices") as resolve:
            with self.assertRaisesRegex(ValueError, "missing_voltage"):
                ex.execute(sim=True)
            resolve.assert_not_called()

    @patch.dict(os.environ, {"QT_QPA_PLATFORM": "offscreen"})
    @patch("lablive.config._home", None)
    def test_studio_rejection_preserves_open_graph_and_warns_on_missing_port(self):
        try:
            from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox
            from lablive.core.studio import StudioWindow
        except ImportError as exc:
            self.skipTest(str(exc))
        app = QApplication.instance() or QApplication([])
        win = StudioWindow(home=str(self.home), sim=True)
        try:
            original = win.graph
            data = offline_iv_flow().to_dict()
            with patch.object(QFileDialog, "getOpenFileName", return_value=(str(self.path), "")), \
                    patch.object(QMessageBox, "warning") as warn:
                self.path.write_text(json.dumps(dict(data, format_version=99)), encoding="utf-8")
                win.load_graph_dialog()
                self.assertIs(win.graph, original)
                self.assertIn("99", warn.call_args.args[2])
                data["edges"][0]["dst_port"] = "lost"
                self.path.write_text(json.dumps(data), encoding="utf-8")
                win.load_graph_dialog()
                self.assertIn("analysis.lost", warn.call_args.args[2])
                self.assertEqual(win.graph.edges[0].dst_port, "lost")
        finally:
            win.close()
            app.processEvents()
