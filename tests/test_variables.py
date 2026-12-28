import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

from lablive.core.driver import DriverRegistry
from lablive.core.flow import FlowEngine, FlowGraph, FlowGroup, FlowNode, WorkflowExecutor, eval_math_expr
from lablive.core.group_library import GroupLibrary
from lablive.core.modes import ModeRegistry
from lablive.core.safety import LimitsStore
from lablive.core.store import LabStore
from lablive.core.variables import RunVariables, VariableError


def delay(g, key, group=None, step=1, dep=None):
    return g.add_node(FlowNode(key, "control", key, group_id=group, step_order=step,
                               outputs=["waited_s"], config={"driver": "control", "mode": "wait_delay",
                                                           "params": {"seconds": 0}, "depends_on": dep}))


def formula(g, key, expr, group=None, step=1, outputs=("y",)):
    return g.add_node(FlowNode(key, "math", key, group_id=group, step_order=step,
                               outputs=list(outputs), config={"expr": expr}))


def sink(g, key):
    g.add_node(FlowNode(key + "_out", "sink", key))
    g.add_edge(key, "record", key + "_out", "in")


def spectral_example():
    g = FlowGraph("Spectral reference fixture")
    g.add_group(FlowGroup("scan", "Scan"))
    g.add_group(FlowGroup("wave", "Wavelength", parent_group_id="scan", order=2,
                          loop_mode="for", for_var="nm", for_values="500,600"))
    for key, step, driver, mode, field in [
        ("dark", 1, "keithley2400", "iv_sweep", "meas_I_A"),
        ("mono", 1, "chromex250is", "mono_check", "wavelength_nm"),
        ("pm", 2, "newport1936", "continuous_read", "power_W"),
        ("smu", 3, "keithley2400", "iv_sweep", "meas_I_A"),
    ]:
        g.add_node(FlowNode(key, "instrument", key, group_id="scan" if key == "dark" else "wave",
                            step_order=step, outputs=[field], config={"driver": driver, "mode": mode}))
    formula(g, "resp", "R = (smu.meas_I_A - dark.meas_I_A) / pm.power_W", "wave", 4, ["R"])
    formula(g, "eqe", "pct = 100 * resp.R * 1239.841984 / mono.wavelength_nm", "wave", 5, ["pct"])
    sink(g, "resp")
    sink(g, "eqe")
    delay(g, "next", "wave", 6, "eqe")
    return g


class TestVariables(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.store = LabStore(self.home / "runs.db")
        self.modes = ModeRegistry().load_all()
        self.drivers = DriverRegistry().load_all()
        self.g = FlowGraph()

    def executor(self):
        return WorkflowExecutor(self.g, FlowEngine(self.g), self.drivers, self.modes, self.store,
                                LimitsStore(self.home / "limits.json"), self.home / "bench.yaml", log=lambda _: None)

    def branch_graph(self, expr):
        self.g.add_group(FlowGroup("check", "Check"))
        self.g.add_group(FlowGroup("yes", "Sweep", order=2, loop_mode="if", while_expr=expr))
        self.g.add_group(FlowGroup("no", "Fallback", order=3, loop_mode="else"))
        delay(self.g, "contact", "check")
        delay(self.g, "output", "yes")
        delay(self.g, "report", "no")

    def test_branch_verdict_and_sqlite(self):
        self.branch_graph("contact.waited_s >= 0")
        for expr, verdict, selected in [("contact.waited_s >= 0", "PASS", "output"),
                                        ("contact.waited_s < 0", "FAIL", "report")]:
            self.g.groups["yes"].while_expr = expr
            rid, summary, status = self.executor().execute(sim=True)
            self.assertEqual(status, "completed")
            self.assertEqual(summary["started_batches"], [["contact"], [selected]])
            self.assertEqual(summary["skipped_groups"], ["no" if verdict == "PASS" else "yes"])
            self.assertEqual(self.store.get_run(rid)["summary"]["branch_results"][0]["verdict"], verdict)

    def test_branch_missing_skips_both(self):
        self.branch_graph("contact.waited_s >= 0")
        self.g.groups["check"].loop_mode = "while"
        self.g.groups["check"].while_expr = "0"
        _, summary, status = self.executor().execute(sim=True)
        self.assertEqual(status, "completed")
        self.assertEqual(summary["started_batches"], [])
        self.assertEqual(summary["branch_results"][0]["verdict"], "PENDING")
        self.assertEqual(summary["skipped_groups"], ["yes", "no"])

    def test_branch_errors_are_not_pending(self):
        self.branch_graph("1 / contact.waited_s > 0")
        for value, code in [(0, "ANALYSIS_FAILED"), (float("nan"), "NAN"), (float("inf"), "INFINITE")]:
            def emit(ctx):
                ctx.emit({"waited_s": value})
                return {}
            with self.subTest(code=code), patch.object(self.modes.get("control", "wait_delay"), "run",
                                                      side_effect=emit) as run:
                with self.assertRaisesRegex(RuntimeError, code):
                    self.executor().execute(sim=True)
                self.assertEqual(run.call_count, 1)
        for row in self.store.list_runs():
            self.assertEqual(row["status"], "failed")
            summary = row["summary"]
            self.assertEqual(summary["branch_results"][0]["verdict"], summary["failure"]["code"])

    def test_branch_skipped_exit_runs_independent_parent_math(self):
        self.branch_graph("0")
        self.g.add_group(FlowGroup("parent", "Parent"))
        for gid in ("check", "yes", "no"):
            self.g.groups[gid].parent_group_id = "parent"
        formula(self.g, "dependent", "y = output.waited_s", "parent", 3)
        formula(self.g, "independent", "y = contact.waited_s", "parent", 3)
        formula(self.g, "after_else", "y = independent.y", "parent", 4)
        delay(self.g, "next", "parent", 5, "after_else")
        for expr in ("0", "1"):
            self.g.groups["yes"].while_expr = expr
            _, summary, status = self.executor().execute(sim=True)
            self.assertEqual(status, "completed")
            self.assertEqual(summary["started_batches"][-1], ["next"])

    def test_branch_in_loops(self):
        self.branch_graph("0")
        parent = self.g.add_group(FlowGroup("parent", "Parent", repeat=2, for_var="x", for_values="1,2",
                                            while_expr="iter_idx <= 2"))
        for gid in ("check", "yes", "no"):
            self.g.groups[gid].parent_group_id = "parent"
        for mode, expr in [("for", "x == 1"), ("while", "iter_idx == 1"), ("repeat", "1")]:
            parent.loop_mode = mode
            self.g.groups["yes"].while_expr = expr
            _, summary, status = self.executor().execute(sim=True)
            self.assertEqual(status, "completed")
            self.assertEqual(summary["skipped_groups"], ["no", "no" if mode == "repeat" else "yes"])

    def test_branch_else_preflight(self):
        self.branch_graph("1")
        for kind in ("instrument", "source"):
            self.g.nodes["report"].kind = kind
            self.assertIn("Else에서는", str(self.g.describe_plan()["errors"]))
        self.g.nodes["report"].kind = "control"
        self.g.groups["no"].order = 2
        self.assertIn("Else 바로", str(self.g.describe_plan()["errors"]))
        self.g.groups["no"].order = 4
        self.g.add_group(FlowGroup("middle", "Middle", order=3))
        self.assertIn("Else 바로", str(self.g.describe_plan()["errors"]))

    def test_branch_preflight(self):
        self.branch_graph("output.waited_s")
        for expr in ("", "output.waited_s", "contact.typo", "bad()", "report.waited_s", "waited_s > 0"):
            self.g.groups["yes"].while_expr = expr
            with self.subTest(expr=expr):
                self.assertTrue(self.g.describe_plan()["errors"])
        self.g.groups["yes"].loop_mode = "repeat"
        self.assertIn("Else", str(self.g.describe_plan()["errors"]))

    def test_dark_baseline_and_wavelength_joins(self):
        self.g = spectral_example()
        ex = self.executor()
        calls = []
        wavelengths = iter((500, 600))
        powers = iter((0.02, 0.01))

        def measure(ctx):
            calls.append(ctx.node_id)
            if ctx.node_id == "dark":
                ctx.emit({"meas_I_A": 0.001})
            elif ctx.node_id == "mono":
                ctx.emit({"wavelength_nm": next(wavelengths)})
            elif ctx.node_id == "pm":
                ctx.emit({"power_W": next(powers)})
            else:
                ctx.emit({"meas_I_A": 0.009})
                ctx.emit({"meas_I_A": 0.003})
            return {}

        with ExitStack() as stack:
            for driver, mode in [("chromex250is", "mono_check"), ("newport1936", "continuous_read"),
                                 ("keithley2400", "iv_sweep")]:
                stack.enter_context(patch.object(self.modes.get(driver, mode), "run", side_effect=measure))
            rid, _, status = ex.execute(sim=True)
        self.assertEqual(status, "completed")
        self.assertEqual(calls, ["dark"] + ["mono", "pm", "smu"] * 2)
        self.assertEqual([r["R"] for r in ex.engine.sink_buffers["resp_out"]], [0.1, 0.2])
        a, b = ex.engine.sink_buffers["eqe_out"]
        self.assertAlmostEqual(a["pct"], 24.79683968)
        self.assertAlmostEqual(b["pct"], 41.32806613333)
        plan = self.store.get_run(rid)["params"]["execution_plan"]
        self.assertEqual(plan["math"]["resp"]["sources"], ["dark", "pm", "smu"])

    def test_parallel_join_stream_and_final_record(self):
        for key in ("a", "b"):
            delay(self.g, key)
        formula(self.g, "stream", "y = waited_s")
        self.g.add_edge("a", "waited_s", "stream", "in")
        formula(self.g, "join", "y = a.waited_s + b.waited_s")
        for key in ("a", "b"):
            self.g.add_edge(key, "record", "join", "in")
        sink(self.g, "stream")
        sink(self.g, "join")
        ex = self.executor()
        barrier = threading.Barrier(2, timeout=2)

        def run(ctx):
            ctx.emit({"waited_s": 0})
            barrier.wait()
            ctx.emit({"waited_s": 1 if ctx.node_id == "a" else 2})
            return {}

        with patch.object(self.modes.get("control", "wait_delay"), "run", side_effect=run):
            ex.execute(sim=True)
        ex.engine.push_source("a", {"waited_s": 10}, live=True)
        self.assertEqual(ex.engine.variables.resolve("a", "waited_s"), 1)
        self.assertEqual([r["y"] for r in ex.engine.sink_buffers["stream_out"]], [0, 1, 10])
        self.assertEqual([r["y"] for r in ex.engine.sink_buffers["join_out"]], [3])

    def test_nested_missing_sample_blocks_next_and_new_run(self):
        self.g.add_group(FlowGroup("root", "Root", repeat=2))
        self.g.add_group(FlowGroup("inner", "Inner", parent_group_id="root", order=2, repeat=2))
        delay(self.g, "base", "root")
        delay(self.g, "read", "inner")
        formula(self.g, "calc", "y = read.waited_s - base.waited_s", "inner")
        delay(self.g, "next", "inner", 2, "calc")
        ex = self.executor()
        calls = []
        def run(ctx):
            calls.append(ctx.node_id)
            if ctx.node_id != "read" or calls.count("read") <= 2:
                ctx.emit({"waited_s": len(calls)})
            return {}
        with patch.object(self.modes.get("control", "wait_delay"), "run", side_effect=run):
            for _ in range(2):
                with self.assertRaisesRegex(RuntimeError, "MISSING"):
                    ex.execute(sim=True)
        self.assertEqual(calls.count("next"), 2)
        self.assertEqual(calls.count("base"), 3)
        self.assertTrue(all(row["summary"]["failure"]["code"] == "MISSING" for row in self.store.list_runs()))

    def test_instances_while_copy_replace_roundtrip(self):
        g = self.g
        g.add_group(FlowGroup("unit", "Unit", loop_mode="while", max_iters=2,
                              while_expr="iter_idx == 1 or calc.y < 1"))
        delay(g, "read", "unit")
        formula(g, "calc", "y = read.waited_s", "unit")
        lib = GroupLibrary(self.home / "groups")
        lib.save(g, "unit", "Block")
        g.nodes["calc"].config["expr"] = "  y = read.waited_s * 2  # read.waited_s"
        lib.save(g, "unit", "Block")
        draft = FlowGraph()
        for key in ("A", "B"):
            lib.place(draft, "Block", 1, key)
        replaced, broken = lib.preview_replace(draft, "A", 2)
        self.assertFalse(broken)
        self.g = FlowGraph.load_json(replaced.save_json(self.home / "workflow.json"))
        ex = self.executor()
        def run(ctx):
            ctx.emit({"waited_s": 0.5 if ctx.node_id == "A__read" else 2})
            return {}
        with patch.object(self.modes.get("control", "wait_delay"), "run", side_effect=run):
            _, summary, _ = ex.execute(sim=True)
        self.assertEqual([r["iterations"] for r in summary["while_results"]], [1, 1])
        for key, value in (("A", 1), ("B", 2)):
            self.assertEqual(ex.engine.variables.resolve(key + "__calc", "y"), value)
            self.assertIn(key + "__calc.y", self.g.groups[key].while_expr)
            self.assertIn(key + "__read.waited_s", self.g.nodes[key + "__calc"].config["expr"])
        self.assertIn("# read.waited_s", self.g.nodes["A__calc"].config["expr"])

    def test_preflight_reference_errors_before_open(self):
        delay(self.g, "a", step=2)
        delay(self.g, "next", step=3, dep="calc")
        calc = formula(self.g, "calc", "y = a.waited_s")
        formula(self.g, "other", "y = calc.y")
        for expr, reason in [("a.typo", "typo"), ("other.y", "순환"), ("ghost.x", "ghost"),
                             ("a.__class__", "공개"), ("a.waited_s.real", "공개"),
                             ("a.run()", "함수"), ("a[0]", "Subscript")]:
            calc.config["expr"] = "y = " + expr
            with self.subTest(expr=expr), patch("lablive.core.bench.resolve_devices") as resolve:
                with self.assertRaisesRegex(ValueError, reason):
                    self.executor().execute(sim=True)
                resolve.assert_not_called()
        calc.config["expr"] = "y = a.waited_s"
        calc.step_order = 2
        self.assertIn("이전 스텝", str(self.g.describe_plan()["errors"]))
        calc.step_order = 1
        self.g.nodes["next"].step_order = 2
        self.assertIn("이전 스텝", str(self.g.describe_plan()["errors"]))

    def test_invalid_values_block_output(self):
        delay(self.g, "read")
        calc = formula(self.g, "calc", "y = read.waited_s")
        delay(self.g, "next", step=2, dep="calc")
        for value, code in [(float("nan"), "NAN"), (float("inf"), "INFINITE"),
                            (None, "MISSING"), (0, "ANALYSIS_FAILED")]:
            calc.config["expr"] = "y = 1 / read.waited_s"
            def run(ctx):
                ctx.emit({"waited_s": value})
                return {}
            with self.subTest(code=code), patch.object(self.modes.get("control", "wait_delay"), "run",
                                                      side_effect=run) as mock:
                with self.assertRaisesRegex(RuntimeError, code):
                    self.executor().execute(sim=True)
                self.assertEqual(mock.call_count, 1)
        self.assertEqual({r["summary"]["failure"]["code"] for r in self.store.list_runs()},
                         {"NAN", "INFINITE", "MISSING", "ANALYSIS_FAILED"})
        self.assertTrue(all(r["summary"]["failure"]["node_id"] == "calc" for r in self.store.list_runs()))

    def test_expression_change_invalidates_preview_and_gate_cycle(self):
        src = delay(self.g, "read")
        calc = formula(self.g, "calc", "y = read.waited_s")
        plan = self.g.compile_plan().snapshot()
        calc.config["expr"] += " + 1"
        with patch("lablive.core.bench.resolve_devices") as resolve:
            with self.assertRaisesRegex(ValueError, "미리보기"):
                self.executor().execute(sim=True, expected_plan=plan)
            src.config["depends_on"] = "calc"
            with self.assertRaisesRegex(ValueError, "순환"):
                self.executor().execute(sim=True)
            resolve.assert_not_called()

    def test_while_qualified_reference_and_restricted_ast(self):
        scope = RunVariables()
        scope.publish("a", {"x": 1})
        self.assertEqual(scope.evaluate("a.x == 1", {}), 1)
        self.assertEqual(scope.calculate("y = a.x == 1", {}), {"y": 1})
        with self.assertRaises(ValueError):
            eval_math_expr("a.__class__", {"a": object()})
        with self.assertRaises(VariableError):
            eval_math_expr("a + 1", {"a": object()})
        self.g.add_group(FlowGroup("first", "First", loop_mode="while", while_expr="later.waited_s > 0"))
        delay(self.g, "inside", "first")
        delay(self.g, "later")
        self.assertIn("While 이후", str(self.g.describe_plan()["errors"]))
        self.g.groups["first"].while_expr = "inside.waited_s > 0"
        self.assertIn("첫 While", str(self.g.describe_plan()["errors"]))

    def test_while_feedback_never_falls_back_after_skipped_child(self):
        self.g.add_group(FlowGroup("outer", "Outer", loop_mode="while", max_iters=3,
                                   while_expr="iter_idx == 1 or calc.y < 3"))
        self.g.add_group(FlowGroup("child", "Child", parent_group_id="outer",
                                   loop_mode="while", while_expr="iter_idx == 1 and base.waited_s == 1",
                                   order=2))
        delay(self.g, "base", "outer")
        delay(self.g, "sensor", "child")
        formula(self.g, "calc", "y = sensor.waited_s", "child")
        delay(self.g, "success", step=3)
        seen = []

        def run(ctx):
            seen.append(ctx.node_id)
            ctx.emit({"waited_s": seen.count("base")})
            return {}

        with patch.object(self.modes.get("control", "wait_delay"), "run", side_effect=run):
            with self.assertRaisesRegex(VariableError, "MISSING"):
                self.executor().execute(sim=True)
        self.assertEqual(seen, ["base", "sensor", "base"])

    def test_stream_last_row_missing_blocks_entire_next_batch(self):
        delay(self.g, "src")
        formula(self.g, "calc", "y = waited_s")
        self.g.add_edge("src", "waited_s", "calc", "in")
        delay(self.g, "another", step=2)
        delay(self.g, "next", step=2, dep="calc")
        ex = self.executor()

        def run(ctx):
            ctx.emit({"waited_s": 2})
            with self.assertRaisesRegex(VariableError, "MISSING"):
                ex.engine.variables.resolve("calc", "y")
            ctx.emit({})
            return {}

        with patch.object(self.modes.get("control", "wait_delay"), "run", side_effect=run) as mock:
            with self.assertRaisesRegex(RuntimeError, "MISSING"):
                ex.execute(sim=True)
        self.assertEqual(mock.call_count, 1)

    def test_stream_error_replaced_before_step_gate_and_while(self):
        self.g.add_group(FlowGroup("loop", "Loop", loop_mode="while", max_iters=1,
                                   while_expr="iter_idx == 1 or calc.y < 1"))
        delay(self.g, "src", "loop")
        formula(self.g, "calc", "y = 2 / waited_s", "loop")
        self.g.add_edge("src", "waited_s", "calc", "in")
        formula(self.g, "derived", "y = calc.y + 1", "loop")
        delay(self.g, "next", "loop", 2, "calc")
        sink(self.g, "calc")
        ex = self.executor()
        errors = []
        ex.engine.error_callback = lambda nid, msg: errors.append(nid)

        def run(ctx):
            if ctx.node_id == "src":
                ctx.emit({"waited_s": 0})
                with self.assertRaisesRegex(VariableError, "MISSING"):
                    ex.engine.variables.require("calc")
                ctx.emit({"waited_s": 1})
            return {}

        with patch.object(self.modes.get("control", "wait_delay"), "run", side_effect=run):
            _, summary, status = ex.execute(sim=True)
        self.assertEqual(status, "completed")
        self.assertEqual(errors, ["calc"])
        self.assertEqual(summary["started_batches"], [["src"], ["next"]])
        self.assertEqual(ex.engine.variables.resolve("derived", "y"), 3)
        self.assertEqual([r["y"] for r in ex.engine.sink_rows("calc_out")], [2])

    def test_stream_commit_replaces_values_errors_and_missing_descendants(self):
        scope = RunVariables()
        scope.publish("calc", {"y": 1})
        scope.stage_error("calc", ZeroDivisionError())
        self.assertEqual(scope.resolve("calc", "y"), 1)
        scope.commit_batch()
        self.assertNotIn("calc", scope.records)
        with self.assertRaisesRegex(VariableError, "ANALYSIS_FAILED"):
            scope.require("calc")
        scope.stage_error("calc", ZeroDivisionError())
        scope.stage("source", {}, ("calc",))
        scope.commit_batch()
        with self.assertRaisesRegex(VariableError, "MISSING"):
            scope.require("calc")
        scope.fail("calc", ZeroDivisionError())
        scope.stage("calc", {"y": 4})
        scope.commit_batch()
        self.assertEqual(scope.resolve("calc", "y"), 4)
        scope.fail("calc", ZeroDivisionError())
        scope.publish("calc", {"y": 5})
        self.assertEqual(scope.resolve("calc", "y"), 5)

    def test_cancel_during_while_variable_error_has_no_failure(self):
        self.g.add_group(FlowGroup("outer", "Outer"))
        self.g.add_group(FlowGroup("inner", "Inner", parent_group_id="outer",
                                   loop_mode="while", while_expr="iter_idx == 1"))
        delay(self.g, "read", "inner")
        evt = threading.Event()

        def interrupt(*args):
            evt.set()
            raise VariableError("MISSING", "cancelled while evaluating")

        with patch.object(RunVariables, "evaluate", side_effect=interrupt), self.assertRaises(VariableError):
            self.executor().execute(sim=True, abort_event=evt)
        run, = self.store.list_runs()
        self.assertEqual(run["status"], "aborted")
        self.assertNotIn("failure", run["summary"])
        self.assertEqual(run["summary"]["cancellation"]["code"], "CANCELLED")
        self.assertEqual(run["summary"]["cancellation"]["group_path"], ["outer", "inner"])

    def test_live_fanout_serializes_invalidation_and_unlocks_callbacks(self):
        delay(self.g, "src")
        formula(self.g, "calc", "y = waited_s").config["window"] = 2
        self.g.add_edge("src", "waited_s", "calc", "in")
        sink(self.g, "calc")
        self.g.add_node(FlowNode("plot", "plot", "Plot"))
        self.g.add_edge("calc", "record", "plot", "in")
        engine = FlowEngine(self.g)
        engine.start_run_clock(self.g.compile_plan().references)
        entered, release, invalidating = threading.Event(), threading.Event(), threading.Event()
        calculate = engine.variables.calculate

        def blocked(*args):
            entered.set()
            self.assertTrue(release.wait(2))
            return calculate(*args)

        def reset():
            invalidating.set()
            engine.invalidate({"calc"})

        with ThreadPoolExecutor(max_workers=3) as pool:
            def plot(*args):
                self.assertEqual(pool.submit(engine.sink_count, "calc_out").result(2), 1)
            engine.plot_callback = plot
            with patch.object(engine.variables, "calculate", side_effect=blocked):
                poll = pool.submit(engine.push_source, "src", {"waited_s": 2}, live=True)
                self.assertTrue(entered.wait(2))
                reset_job = pool.submit(reset)
                try:
                    self.assertTrue(invalidating.wait(2))
                    self.assertFalse(reset_job.done())
                finally:
                    release.set()
                poll.result(3)
                reset_job.result(3)
        engine.plot_callback = None
        engine.push_source("src", {"waited_s": 8}, live=True)
        self.assertEqual([row["y"] for row in engine.sink_rows("calc_out")], [2, 8])

    def test_cancel_and_timeout_discard_pending_results(self):
        delay(self.g, "read")
        formula(self.g, "calc", "y = read.waited_s")
        delay(self.g, "next", step=2, dep="calc")
        for code in ("TIMEOUT", "CANCELLED"):
            evt = threading.Event()
            ex = self.executor()

            def run(ctx):
                ctx.emit({"waited_s": 1})
                if code == "TIMEOUT":
                    raise TimeoutError("timeout")
                evt.set()
                ctx.check_abort()

            with patch.object(self.modes.get("control", "wait_delay"), "run", side_effect=run) as mock:
                with self.assertRaises(RuntimeError):
                    ex.execute(sim=True, abort_event=evt)
                self.assertEqual(mock.call_count, 1)
            with self.assertRaisesRegex(VariableError, code):
                ex.engine.variables.resolve("read", "waited_s")
        rows = {r["status"]: r["summary"] for r in self.store.list_runs()}
        self.assertEqual(rows["failed"]["failure"]["code"], "TIMEOUT")
        self.assertEqual(rows["aborted"]["cancellation"]["code"], "CANCELLED")
