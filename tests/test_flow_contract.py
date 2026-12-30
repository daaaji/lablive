"""Public graph, preview, execution and history contracts across the module split."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from lablive.core import flow
from lablive.core.driver import DriverRegistry
from lablive.core.modes import ModeRegistry
from lablive.core.safety import LimitsStore
from lablive.core.store import LabStore


class TestFlowContract(unittest.TestCase):
    def test_preset_preview_and_legacy_batches(self):
        modes = ModeRegistry().load_all()
        graphs = [flow.PresetLibrary.load_preset(p["name"]) for p in flow.PresetLibrary.list_presets()]
        graphs.extend([flow.default_cf_flow(), flow.default_iv_flow()])
        for graph in graphs:
            original = graph.to_dict()
            loaded = flow.FlowGraph.from_dict(original)
            for hybrid in (False, True):
                with self.subTest(graph=graph.name, hybrid=hybrid):
                    plan = graph.compile_plan(modes, hybrid_live=hybrid)
                    self.assertIsInstance(plan, flow.ExecutionPlan)
                    self.assertTrue(all(isinstance(b, flow.PlanBlock) for b in plan.blocks))
                    info = loaded.describe_plan(modes, hybrid_live=hybrid)
                    self.assertEqual(info["execution_plan"], plan.snapshot())
                    self.assertEqual(info["errors"], graph.port_errors() + graph.dependency_errors(plan))
                    legacy = graph.execution_plan(hybrid_live=hybrid)
                    self.assertEqual([(g.id if g else None, [n.id for n in batch])
                                      for g, batches in legacy for batch in batches],
                                     [(g.id if g else None, [n.id for n in batch])
                                      for block in plan.blocks for g, batch in block.batches()])
            self.assertEqual(graph.to_dict(), original)
            self.assertEqual(loaded.structure_hash(), graph.structure_hash())

    def test_preflight_execution_and_stored_snapshot(self):
        path = Path(__file__).resolve().parents[1] / "docs/workflow/example.v1.json"
        graph = flow.FlowGraph.load_json(path)
        modes = ModeRegistry().load_all()
        preview = graph.describe_plan(modes)["execution_plan"]
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            store = LabStore(root / "runs.db")
            engine = flow.FlowEngine(graph)
            executor = flow.WorkflowExecutor(graph, engine, DriverRegistry().load_all(), modes,
                                             store, LimitsStore(root / "limits.json"),
                                             root / "bench.yaml", log=lambda _: None)
            with patch("lablive.core.bench.resolve_devices") as resolve:
                with self.assertRaisesRegex(ValueError, "미리보기"):
                    executor.execute(sim=True, expected_plan={})
                resolve.assert_not_called()
                self.assertEqual(store.list_runs(), [])
            rid, summary, status = executor.execute(sim=True, expected_plan=preview)
            self.assertIs(engine.graph, graph)
            self.assertEqual(status, "completed")
            self.assertEqual(engine.sink_rows("result"), [{"ms": 10.0}])
            saved = LabStore(root / "runs.db")
            run = saved.get_run(rid)
            self.assertEqual(run["params"]["execution_plan"], preview)
            self.assertEqual(run["params"]["workflow_snapshot"]["graph"], graph.to_dict())
            self.assertEqual(run["summary"]["node_runs"], summary["node_runs"])
            self.assertEqual(saved.get_analysis(rid)[0]["values"], {"ms": 10.0})
            self.assertEqual(saved.get_timeline(rid)["events"][-1]["status"], status)
            self.assertEqual(saved.get_series(rid)[0]["name"], "raw_pause")
