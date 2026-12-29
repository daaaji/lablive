import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import Mock, patch

from lablive.cli import platform
from lablive.core.driver import DriverRegistry
from lablive.core.flow import FlowEngine, FlowGraph, FlowNode, WorkflowExecutor, offline_iv_flow
from lablive.core.group_library import GroupLibrary
from lablive.core.modes import ModeRegistry
from lablive.core.recipe import Recipe
from lablive.core.safety import LimitsStore
from lablive.core.store import LabStore


class TestWorkflowSnapshot(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name)
        self.db = self.home / "history.db"
        self.store = LabStore(self.db)
        self.drivers = DriverRegistry().load_all()
        self.modes = ModeRegistry().load_all()
        self.limits = LimitsStore(self.home / "limits.json", defaults=self.drivers.limits_defaults())
        self.graph = offline_iv_flow()
        for key in ("iv", "sweep"):
            self.graph.nodes[key].config["driver"] = "keithley2400"
        self.iv = self.modes.get("keithley2400", "iv_sweep")

    def execute(self, **kwargs):
        return WorkflowExecutor(self.graph, FlowEngine(self.graph), self.drivers, self.modes, self.store,
                                self.limits, self.home / "bench.yaml", log=lambda _: None).execute(sim=True, **kwargs)

    def test_reload_after_library_change(self):
        lib = GroupLibrary(self.home / "groups")
        original = self.graph
        original.groups["measure"].repeat = 2
        lib.save(original, "measure", "Adaptive")
        self.graph = FlowGraph("snapshot")
        lib.place(self.graph, "Adaptive", 1, "A")
        before = json.loads(json.dumps(self.graph.to_dict()))
        values = iter([-0.3, 0.4])

        def acquire(ctx):
            self.graph.nodes["A__analysis"].config["expr"] = "abs_V = 0"
            ctx.emit({"meas_V": next(values)})
            return {}

        self.limits.data["admin_pin_hash"] = "secret"
        with patch.object(self.iv, "run", side_effect=acquire):
            rid, _, status = self.execute()
        self.assertEqual(status, "completed")
        original.nodes["analysis"].config["expr"] = "abs_V = 1"
        self.assertEqual(lib.save(original, "measure", "Adaptive"), 2)
        store = LabStore(self.db)
        run = store.get_run(rid)
        self.assertNotIn("secret", json.dumps(run))
        snap = run["params"]["workflow_snapshot"]
        self.assertTrue(snap["sim"])
        self.assertEqual(snap["graph"], before)
        self.assertEqual(snap["graph"]["groups"][0]["library_version"], 1)
        dev, = run["instruments"].values()
        self.assertEqual(len(dev["yaml_sha256"]), 64)
        self.assertEqual(len(dev["hook_sha256"]), 64)
        self.assertTrue(dev["driver_version"])
        self.assertEqual(dev["address"], run["params"]["bindings"]["A__iv"]["address"])
        records = store.get_analysis(rid)
        self.assertEqual([r["values"]["abs_V"] for r in records], [0.3, 0.4])
        self.assertEqual([r["inputs"]["A__iv"]["attempt"] for r in records], [1, 2])
        nodes = run["summary"]["node_runs"]
        self.assertEqual([n["attempt"] for n in nodes], [1, 1, 2, 2])
        self.assertEqual(nodes[0]["params"]["points"], 4)
        self.assertEqual([n["first_sample"] for n in nodes[::2]], [1, 2])
        refs = run["summary"]["raw_data"]
        self.assertEqual({r["id"] for r in refs}, {s["id"] for s in store.get_series(rid)})
        self.assertIn(nodes[-1]["series_id"], [r["id"] for r in refs])

    def test_failed_partial_and_analysis_batches(self):
        def fail(ctx):
            for i in range(130):
                ctx.emit({"meas_V": -i})
            raise TimeoutError("simulated")

        with patch.object(self.iv, "run", side_effect=fail), self.assertRaises(RuntimeError):
            self.execute()
        run, = self.store.list_runs()
        self.assertEqual(run["status"], "failed")
        self.assertEqual(run["summary"]["node_runs"][0]["status"], "failed")
        self.assertTrue(run["summary"]["analysis_saved"])
        self.assertEqual(run["summary"]["raw_data"], [{"kind": "partial", "id": None, "name": "iv"}])
        records = self.store.get_analysis(run["id"])
        self.assertEqual([r["seq"] for r in records], list(range(1, 131)))
        self.assertEqual(records[-1]["inputs"]["iv"]["sample"], 130)
        self.assertEqual(records[-1]["values"], {"abs_V": 129})

    def test_midrun_analysis_failure_preserves_acquisition_and_tail(self):
        save = self.store.save_analysis

        def acquire(ctx):
            for i in range(130):
                ctx.emit({"meas_V": -i})
            return {}

        for recover in (True, False):
            calls = []

            def flaky_write(rid, rows):
                calls.append(len(rows))
                if len(rows) == 128 and (not recover or len(calls) == 1):
                    raise OSError("offline")
                save(rid, rows)

            with self.subTest(recover=recover), patch.object(self.iv, "run", side_effect=acquire), \
                    patch.object(self.store, "save_analysis", side_effect=flaky_write):
                rid, _, status = self.execute()
                self.assertEqual(status, "completed")
                self.assertEqual(calls, [128, 128, 2])
                summary = self.store.get_run(rid)["summary"]
                self.assertEqual(summary["analysis_count"], 130)
                self.assertEqual(summary["analysis_saved"], recover)
                self.assertEqual([r["seq"] for r in self.store.get_analysis(rid)],
                                 list(range(1 if recover else 129, 131)))
                raw, = [s for s in self.store.get_series(rid) if s["name"] == "raw_iv"]
                self.assertEqual(len(raw["rows"]), 130)

    def test_analysis_write_failure_keeps_raw_and_marks_incomplete(self):
        self.graph = FlowGraph.load_json(Path(__file__).resolve().parents[1] / "docs/workflow/example.v1.json")
        with patch.object(self.store, "save_analysis", side_effect=OSError("offline")):
            rid, _, _ = self.execute()
        summary = self.store.get_run(rid)["summary"]
        self.assertFalse(summary["analysis_saved"])
        self.assertEqual(summary["analysis_count"], 1)
        self.assertTrue(summary["raw_data"])

    def test_recipe_data_refs(self):
        class Capture(Recipe):
            name = "capture"

            def run(self, ctx):
                ctx.add_series("table", ["volts"], [[1.0]])
                ctx.add_waveform("wave", [0, 1], [1, 2])

        registry = Mock()
        registry.create.return_value = Capture()
        self.graph = FlowGraph()
        self.graph.add_node(FlowNode("src", "source", "Capture", config={"recipe": "capture"}))
        rid, _, _ = self.execute(recipe_registry=registry)
        summary = self.store.get_run(rid)["summary"]
        record, = summary["node_runs"]
        self.assertEqual(record["recipe"], "capture")
        self.assertEqual(record["data_refs"], summary["raw_data"])
        self.assertEqual([ref["kind"] for ref in record["data_refs"]], ["series", "waveform"])

    def test_driver_revision_is_captured_at_load(self):
        driver = self.home / "probe.yaml"
        driver.write_text("name: probe\nversion: '1.0'", encoding="utf-8")
        self.drivers.load_all(extra_dirs=(self.home,))
        spec = self.drivers.get("probe")
        driver.write_text("name: probe\nversion: '2.0'", encoding="utf-8")
        current = DriverRegistry().load_all(extra_dirs=(self.home,)).get("probe")
        self.assertEqual(spec.version, "1.0")
        self.assertNotEqual(spec.yaml_sha256, current.yaml_sha256)
        self.assertEqual(spec.hook_sha256, "")

    def test_cli_without_plugins_and_legacy(self):
        self.graph = FlowGraph.load_json(Path(__file__).resolve().parents[1] / "docs/workflow/example.v1.json")
        rid, _, _ = self.execute()
        target = self.home / "copy.json"
        self.store.create_run("old", "studio_flow")
        out = io.StringIO()
        with patch.object(platform.config, "db_file", return_value=self.db), \
                patch.object(DriverRegistry, "load_all", side_effect=AssertionError), \
                patch.object(platform.common, "_utf8_console"), redirect_stdout(out), redirect_stderr(io.StringIO()):
            args = ["runs", "show", rid, "--workflow-out", str(target)]
            self.assertEqual(platform.main(args), 0)
            record = json.loads(out.getvalue())
            self.assertEqual(record["analysis_results"][0]["values"], {"ms": 10})
            self.assertEqual(platform.main(args), 1)
            self.assertEqual(platform.main(["runs", "show", "old"]), 0)
            self.assertEqual(platform.main(["runs", "show", "old", "--workflow-out", str(target)+"2"]), 1)
        self.assertEqual(FlowGraph.load_json(target).to_dict(), self.graph.to_dict())
