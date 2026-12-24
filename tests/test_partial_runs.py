"""모의 통신 오류와 수동 재실행 후 SQLite 기록 확인."""
import sqlite3
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from lablive.core.driver import DriverRegistry
from lablive.core.flow import FlowEngine, FlowGraph, FlowGroup, FlowNode, WorkflowExecutor
from lablive.core.modes import ModeRegistry
from lablive.core.export import export_runs
from lablive.core.recipe import Recipe, RecipeRegistry, RecipeRunner, RunAbortedError
from lablive.core.safety import LimitsStore
from lablive.core.store import LabStore


class TestPartialRuns(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.db = root / "lab.db"
        self.store = LabStore(self.db)
        self.reg = DriverRegistry().load_all()
        self.limits = LimitsStore(root / "limits.yaml")
        self.bench = root / "bench.yaml"
        self.runner = RecipeRunner(self.reg, self.store, self.limits, self.bench, log=lambda _: None)
        self.recipe = RecipeRegistry().load_all().create("smu_iv")
        self.params = {"points": 4, "dwell_s": 0}

    def fail_third_read(self):
        return patch.object(self.reg.get("keithley2400").hook_cls, "read",
                            side_effect=[(1.5, .001), (2.5, .002), TimeoutError("mock transport timeout")])

    def test_recipe_timeout_reopen_and_manual_restart(self):
        with self.fail_third_read(), self.assertRaises(TimeoutError):
            self.runner.execute(self.recipe, self.params, sim=True)
        with patch.object(self.reg, "open_driver", side_effect=AssertionError("automatic restart")):
            reopened = LabStore(self.db)
            run, = reopened.list_runs()
            partial, = reopened.get_series(run["id"])
            self.assertEqual(run["status"], "failed")
            self.assertEqual([row[partial["columns"].index("meas_V")] for row in partial["rows"]], [1.5, 2.5])
            self.assertEqual(run["summary"]["last_saved"]["rows"], 2)
            self.assertEqual(run["summary"]["shutdown"]["smu"], "verified_off")
            self.assertIn("TimeoutError", run["summary"]["error"])
        fresh, _, status = self.runner.execute(self.recipe, self.params, sim=True)
        self.assertEqual(status, "completed")
        self.assertNotEqual(fresh, run["id"])
        series, = reopened.get_series(fresh)
        self.assertEqual(len(series["rows"]), 4)
        self.assertEqual(reopened.get_series(run["id"]), [partial])
        self.assertEqual(reopened.get_run(run["id"]), run)

    def test_nested_workflow_timeout_preserves_path_and_samples(self):
        graph = FlowGraph("nested")
        graph.add_group(FlowGroup("outer", "Outer"))
        graph.add_group(FlowGroup("inner", "Inner", parent_group_id="outer"))
        graph.add_node(FlowNode("iv", "instrument", "IV", group_id="inner", step_order=3,
                                config={"driver": "keithley2400", "mode": "iv_sweep", "params": self.params}))
        ex = WorkflowExecutor(graph, FlowEngine(graph), self.reg, ModeRegistry().load_all(),
                              self.store, self.limits, self.bench, log=lambda _: None)
        with self.fail_third_read(), self.assertRaisesRegex(RuntimeError, "mock transport timeout"):
            ex.execute(sim=True)
        run, = self.store.list_runs()
        data, = self.store.get_series(run["id"])
        self.assertEqual(len(data["rows"]), 2)
        summary = run["summary"]
        self.assertEqual(summary["failure"]["group_path"], ["outer", "inner"])
        self.assertEqual(summary["failure"]["node_id"], "iv")
        self.assertEqual(summary["failure"]["step"], 3)
        self.assertEqual(summary["failure"]["type"], "TimeoutError")
        self.assertEqual(summary["shutdown"]["keithley2400"], "verified_off")

    def test_abort_keeps_last_committed_record_before_ui_callback(self):
        abort = threading.Event()
        seen = []

        def stop(topic, data):
            reopened = LabStore(self.db)
            run, = reopened.list_runs()
            self.assertEqual(run["status"], "running")
            seen.append(reopened.get_series(run["id"])[0]["rows"])
            abort.set()

        with self.assertRaises(RunAbortedError):
            self.runner.execute(self.recipe, self.params, sim=True, abort_event=abort, emit_callback=stop)
        run, = self.store.list_runs()
        self.assertEqual(run["status"], "aborted")
        self.assertEqual(self.store.get_series(run["id"])[0]["rows"], seen[0])
        self.assertEqual(len(seen[0]), 1)
        with self.assertRaises(RuntimeError):
            self.store.save_sample(run["id"], "iv", {"x": 3})
        self.assertEqual(self.store.get_series(run["id"])[0]["rows"], seen[0])

    def test_live_poll_failure_stops_workflow_and_saves_samples(self):
        graph = FlowGraph("polling")
        graph.add_node(FlowNode("bias", "instrument", "Bias",
                                config={"driver": "keithley2400", "mode": "dc_bias_hold"}))
        ex = WorkflowExecutor(graph, FlowEngine(graph), self.reg, ModeRegistry().load_all(),
                              self.store, self.limits, self.bench, log=lambda _: None)
        abort = threading.Event()
        timeout = threading.Timer(4, abort.set)
        timeout.start()
        try:
            with self.fail_third_read(), self.assertRaisesRegex(RuntimeError, "mock transport timeout"):
                ex.execute(sim=True, hybrid_live=True, keep_alive_poll_s=.01, abort_event=abort)
        finally:
            timeout.cancel()
            timeout.join(1)
        run, = self.store.list_runs()
        self.assertEqual(run["status"], "failed")
        self.assertEqual(run["summary"]["failure"]["node_id"], "bias")
        self.assertEqual(len(self.store.get_series(run["id"])[0]["rows"]), 2)

    def test_repeat_preserves_completed_and_partial_iterations(self):
        graph = FlowGraph("repeat")
        graph.add_group(FlowGroup("batch", "Batch", repeat=3))
        graph.add_node(FlowNode("iv", "instrument", "IV", group_id="batch",
                                config={"driver": "keithley2400", "mode": "iv_sweep",
                                        "params": {"points": 2, "dwell_s": 0}}))
        ex = WorkflowExecutor(graph, FlowEngine(graph), self.reg, ModeRegistry().load_all(),
                              self.store, self.limits, self.bench, log=lambda _: None)
        reads = [(1.0, .001)] * 5 + [TimeoutError("sixth read")]
        with patch.object(self.reg.get("keithley2400").hook_cls, "read", side_effect=reads):
            with self.assertRaisesRegex(RuntimeError, "sixth read"):
                ex.execute(sim=True)
        run, = self.store.list_runs()
        self.assertEqual(run["summary"]["failure"]["attempt"], 3)
        tables = self.store.get_series(run["id"])
        self.assertEqual([len(t["rows"]) for t in tables], [2, 2, 1])
        self.assertEqual(len({t["name"] for t in tables}), 3)

    def test_child_failure_preserves_summary_and_partial_export(self):
        class Parent(Recipe):
            name = "parent"
            required_roles = {"smu": "source_meter"}

            def run(self, ctx):
                ctx.summary["phase"] = "dark"
                ctx.call_recipe("smu_iv", {"points": 4, "dwell_s": 0})

        with self.fail_third_read(), self.assertRaises(TimeoutError):
            self.runner.execute(Parent(), sim=True, recipe_registry=RecipeRegistry().load_all())
        parent = next(r for r in self.store.list_runs() if r["recipe"] == "parent")
        child, = self.store.list_child_runs(parent["id"])
        self.assertEqual(parent["summary"]["phase"], "dark")
        self.assertEqual(parent["summary"]["failed_child"]["run_id"], child["id"])
        self.assertEqual(parent["summary"]["shutdown"]["smu"], "verified_off")
        self.assertEqual(child["status"], "failed")
        self.assertEqual(child["summary"]["last_saved"]["rows"], 2)
        out = export_runs(self.store, [child["id"]], self.db.parent / "csv", fmt="csv")
        csv, = out.glob("*partial_iv*.csv")
        self.assertEqual(len(csv.read_text(encoding="utf-8-sig").splitlines()), 3)

    def test_failure_during_open_saves_cleanup_results(self):
        original = self.reg.open_driver

        def fail_detector(name, *args, **kwargs):
            if name == "newport1936":
                raise TimeoutError("detector did not respond")
            return original(name, *args, **kwargs)

        with patch.object(self.reg, "open_driver", side_effect=fail_detector), self.assertRaises(TimeoutError):
            self.runner.execute(self.recipe, self.params, sim=True)
        run, = self.store.list_runs()
        self.assertEqual(run["status"], "failed")
        self.assertEqual(run["summary"]["phase"], "resolve_devices")
        self.assertEqual(run["summary"]["shutdown"], {"smu": "verified_off"})
        self.assertIn("detector did not respond", run["summary"]["error"])

    def test_series_buffer_and_unverified_shutdown(self):
        class Broken(Recipe):
            name = "broken"
            required_roles = {"lcr": "impedance_analyzer"}

            def run(self, ctx):
                rows = ctx.series_buffer("measure", ["frequency", "value"])
                rows.append([100, 2.0])
                raise TimeoutError("read failure")

        with self.assertRaises(TimeoutError):
            self.runner.execute(Broken(), sim=True)
        run, = self.store.list_runs()
        self.assertEqual(run["summary"]["shutdown"], {"lcr": "unverified"})
        self.assertEqual(self.store.get_series(run["id"])[0]["rows"], [[100, 2.0]])

    def test_finish_failure_preserves_workflow_error_and_unknown_output(self):
        graph = FlowGraph("db failure")
        graph.add_node(FlowNode("bias", "instrument", "Bias",
                                config={"driver": "keithley2400", "mode": "dc_bias_hold"}))
        output, statuses, logs = {}, {}, []
        ex = WorkflowExecutor(graph, FlowEngine(graph), self.reg, ModeRegistry().load_all(),
                              self.store, self.limits, self.bench, log=logs.append,
                              output_callback=output.__setitem__, status_callback=statuses.__setitem__)
        snapshots = []

        def locked(*args, **kwargs):
            snapshots.append((output.copy(), statuses.copy()))
            raise sqlite3.OperationalError("database is locked")

        with self.fail_third_read(), patch.object(self.store, "finish_run", side_effect=locked), \
                patch.object(self.reg.get("keithley2400").hook_cls, "safe_off", return_value=False):
            with self.assertRaisesRegex(TimeoutError, "mock transport timeout"):
                ex.execute(sim=True, keep_alive_poll_s=.01)
        self.assertEqual(snapshots, [({"keithley2400": None}, {"bias": "OFF 미확인"})])
        self.assertTrue(any("database is locked" in msg for msg in logs))

    def test_parent_and_child_finish_failures_preserve_abort(self):
        class Parent(Recipe):
            name = "parent"
            required_roles = {"smu": "source_meter"}

            def run(self, ctx):
                ctx.call_recipe("smu_iv", {"points": 2, "dwell_s": 0})

        def broken_log(message):
            if "disk full" in message:
                raise RuntimeError("closed UI")

        self.runner.log = broken_log
        with patch.object(self.reg.get("keithley2400").hook_cls, "read", side_effect=RunAbortedError("stop")), \
                patch.object(self.store, "finish_run", side_effect=sqlite3.OperationalError("disk full")) as finish:
            with self.assertRaisesRegex(RunAbortedError, "stop"):
                self.runner.execute(Parent(), sim=True, recipe_registry=RecipeRegistry().load_all())
        self.assertEqual(finish.call_count, 2)

    def test_partial_open_create_failure_preserves_transport_error(self):
        original = self.reg.open_driver

        def fail_detector(name, *args, **kwargs):
            if name == "newport1936":
                raise TimeoutError("detector timeout")
            return original(name, *args, **kwargs)

        with patch.object(self.reg, "open_driver", side_effect=fail_detector), \
                patch.object(self.store, "create_run", side_effect=sqlite3.OperationalError("disk full")) as create:
            with self.assertRaisesRegex(TimeoutError, "detector timeout"):
                self.runner.execute(self.recipe, self.params, sim=True)
        create.assert_called_once()

    def test_resolution_without_opened_devices_leaves_no_run(self):
        graph = FlowGraph("missing")
        graph.add_node(FlowNode("bias", "instrument", "Bias",
                                config={"driver": "keithley2400", "mode": "dc_bias_hold"}))
        ex = WorkflowExecutor(graph, FlowEngine(graph), self.reg, ModeRegistry().load_all(),
                              self.store, self.limits, self.bench, log=lambda _: None)
        with patch("lablive.core.bench.scan_all_buses", return_value=[]):
            with self.assertRaisesRegex(RuntimeError, "필수 장비"):
                self.runner.execute(self.recipe, self.params, sim=True)
            with self.assertRaisesRegex(RuntimeError, "필수 장비"):
                ex.execute(sim=True)
        self.assertEqual(self.store.list_runs(), [])

    def test_concurrent_sample_series_and_waveform_writes(self):
        rid = self.store.create_run("parallel", "mock")
        barrier = threading.Barrier(3, timeout=5)
        transactions = []
        connect = sqlite3.connect

        def traced_connect(*args, **kwargs):
            conn = connect(*args, **kwargs)
            conn.set_trace_callback(lambda sql: transactions.append(sql) if sql.startswith("BEGIN") else None)
            return conn

        def write(method, *args):
            barrier.wait()
            method(rid, *args)

        with patch("lablive.core.store.sqlite3.connect", side_effect=traced_connect), ThreadPoolExecutor(3) as pool:
            writes = [
                pool.submit(write, self.store.save_sample, "poll", {"V": 1.0}),
                pool.submit(write, self.store.add_series, "iv", ["I"], [[0.01]]),
                pool.submit(write, self.store.add_waveform, "scope", [0.0, 1.0], [2.0, 3.0]),
            ]
            for future in writes:
                future.result(timeout=20)
        self.assertEqual(transactions, ["BEGIN IMMEDIATE"] * 3)
        self.store.finish_run(rid, "failed")
        self.assertEqual({s["name"] for s in self.store.get_series(rid)}, {"iv", "partial_poll"})
        self.assertEqual(self.store.get_waveforms(rid)[0]["y"], [2.0, 3.0])
        self.assertIn(self.store.get_run(rid)["summary"]["last_saved"]["name"], {"iv", "poll", "scope"})
