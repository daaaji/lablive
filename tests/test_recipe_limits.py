import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from lablive.core.bus import SimBusTransport
from lablive.core.driver import DriverRegistry, DriverSpec
from lablive.core.flow import FlowEngine, FlowGraph, FlowGroup, FlowNode, PortSpec, WorkflowExecutor
from lablive.core.modes import ModeRegistry
from lablive.core.recipe import Param, Recipe, RecipeRegistry, RecipeRunner
from lablive.core.safety import HardLimitError, LimitsStore, WarningAckRequiredError
from lablive.core.store import LabStore


class RecipeLimits(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.enterContext(patch("lablive.config._home", str(root)))
        self.drivers = DriverRegistry().load_all()
        self.recipes = RecipeRegistry().load_all()
        self.recipe = self.recipes.create("smu_iv")
        self.store = LabStore(root / "runs.db")
        self.limits = LimitsStore(root / "limits.json", defaults=self.drivers.limits_defaults())
        self.current = self.limits.data["drivers"]["keithley2400"]["current_A"]
        self.current.update(hard=0.001, warn=None)
        self.params = dict(i_start=0.002, i_stop=0.002, points=1, dwell_s=0)
        self.graph = FlowGraph()
        self.node = FlowNode("iv", "source", "IV", config={"recipe": "smu_iv", "params": self.params})
        self.graph.add_node(self.node)
        args = self.store, self.limits, root / "bench.yaml"
        self.runner = RecipeRunner(self.drivers, *args, log=lambda _: None)
        self.executor = WorkflowExecutor(self.graph, FlowEngine(self.graph), self.drivers,
                                         ModeRegistry().load_all(), *args, log=lambda _: None)
        self.commands = []
        write = SimBusTransport._handle

        def trace(dev, cmd):
            self.commands.append(cmd)
            return write(dev, cmd)

        self.enterContext(patch.object(SimBusTransport, "_handle", trace))

    def workflow(self, ack=True, **kwargs):
        return self.executor.execute(sim=True, recipe_registry=self.recipes, ack_warnings=ack, **kwargs)

    def counts(self):
        return (self.commands.count(":SOUR:CURR:LEV 0.002"), self.commands.count(":OUTP ON"))

    def test_three_paths(self):
        for path in ("instrument", "source", "standalone"):
            with self.subTest(path=path):
                self.commands.clear()
                self.node.kind = path
                self.node.config = (dict(driver="keithley2400", mode="iv_sweep", params=self.params)
                                    if path == "instrument" else dict(recipe="smu_iv", params=self.params))
                try:
                    if path == "standalone":
                        self.runner.execute(self.recipe, self.params, sim=True, ack_warnings=True)
                    else:
                        self.workflow()
                except HardLimitError:
                    self.assertEqual(self.counts(), (0, 0))
                    self.assertFalse(self.commands)
                else:
                    self.fail(f"accepted, (2 mA, ON) = {self.counts()} {self.commands}")

    def test_warning_scope_and_normal_run(self):
        self.current["warn"] = 0.0005
        self.params.update(i_start=0.001, i_stop=0.001)
        with self.assertRaises(WarningAckRequiredError):
            self.workflow(False)
        self.assertFalse(self.commands)
        rid, summary, status = self.workflow(operator="tester")
        self.assertEqual(status, "completed")
        self.assertEqual(self.counts(), (0, 1))
        self.assertIn(":SOUR:CURR:LEV 0.001", self.commands)
        ack, = self.store.get_run(rid)["warnings_ack"]
        self.assertEqual((ack["node_id"], ack["value"], ack["operator"]), ("iv", 0.001, "tester"))
        self.assertEqual(ack["params"], summary["node_runs"][0]["params"])

    def test_changed_warning_is_not_approved(self):
        self.params.update(i_start=0.001, i_stop=0.001)
        self.current["warn"] = 0.0005
        from lablive.core.bench import resolve_devices

        def connect(**kwargs):
            self.current["warn"] = 0.0004
            return resolve_devices(**kwargs)

        with patch("lablive.core.bench.resolve_devices", side_effect=connect):
            with self.assertRaisesRegex(WarningAckRequiredError, "current_A"):
                self.workflow()
        self.assertEqual(self.counts(), (0, 0))
        self.assertNotIn(":SOUR:FUNC CURR", self.commands)

    def test_dynamic_current(self):
        self.graph.add_node(FlowNode("tick", "control", "Tick", outputs=["waited_s"],
                                     config=dict(driver="control", mode="wait_delay", params={"seconds": 0})))
        self.graph.add_node(FlowNode("calc", "math", "Current", outputs=["amps"],
                                     config={"expr": "amps = 0.002"},
                                     output_specs={"amps": PortSpec("number", "A")}))
        self.graph.add_edge("tick", "waited_s", "calc", "in")
        self.node.kind = "instrument"
        self.node.step_order = 2
        self.node.config = dict(driver="keithley2400", mode="iv_sweep", params=self.params,
                                param_bindings={"i_start": "calc.amps", "i_stop": "calc.amps"})
        with self.assertRaisesRegex(RuntimeError, "DYNAMIC_LIMIT"):
            self.workflow()
        self.assertEqual(self.counts(), (0, 0))
        self.assertNotIn(":SOUR:FUNC CURR", self.commands)

    def test_loop_static_and_runtime(self):
        self.graph.add_group(FlowGroup("g", "G", loop_mode="for", for_var="amps",
                                       for_values="0.001,0.002"))
        self.node.group_id = "g"
        self.params.update(i_start="{amps}", i_stop="{amps}")
        with self.assertRaises(HardLimitError):
            self.workflow()
        self.assertFalse(self.commands)
        # Lower the limit after the first point, after both values passed preflight.
        self.current["hard"] = 0.003
        run = type(self.recipe).run

        def lower_limit(recipe, ctx):
            result = run(recipe, ctx)
            self.current["hard"] = 0.001
            return result

        with patch.object(type(self.recipe), "run", lower_limit):
            with self.assertRaisesRegex(HardLimitError, "current_A"):
                self.workflow()
        self.assertIn(":SOUR:CURR:LEV 0.001", self.commands)
        self.assertEqual(self.counts(), (0, 1))
        self.assertEqual(self.commands.count(":SOUR:FUNC CURR"), 1)

    def test_invalid_params(self):
        self.params["i_start"] = 0.001
        for value in (float("nan"), float("inf"), float("-inf")):
            self.params["i_stop"] = value
            with self.assertRaises(RuntimeError):
                self.workflow()
            with self.assertRaises(ValueError):
                self.runner.execute(self.recipe, self.params, sim=True)
        with patch.object(type(self.recipe), "params", [Param("needed", float, required=True)]):
            with self.assertRaisesRegex(RuntimeError, "needed"):
                self.workflow()
        self.assertFalse(self.commands)

    def test_child(self):
        params = self.params

        class Parent(Recipe):
            name = "parent"
            required_roles = {"smu": "source_meter"}

            def run(self, ctx):
                ctx.call_recipe("smu_iv", params)

        for amps, error in [(0.002, HardLimitError), (0.001, WarningAckRequiredError)]:
            self.current["warn"] = 0.0005
            self.params.update(i_start=amps, i_stop=amps)
            with self.assertRaises(error):
                self.runner.execute(Parent(), sim=True, recipe_registry=self.recipes, ack_warnings=True)
            self.assertEqual(self.counts(), (0, 0))
            self.assertNotIn(":SOUR:FUNC CURR", self.commands)

    def test_manual(self):
        key = "keithley2400"
        dev = Mock()
        mode = self.executor.mode_reg.get(key, "cc_hold")
        self.executor._active_devices[key] = dev
        self.executor._hold_nodes["live"] = key, mode, {}, {}
        self.current["warn"] = 0.0005
        for amps in (0.002, 0.001, float("nan"), float("inf")):
            self.assertFalse(self.executor.update_node_params("live", {"current_a": amps})[0])
        self.assertFalse(dev.mock_calls)

    def test_invalid_limits(self):
        for key, value in (("hard", float("nan")), ("hard", float("inf")), ("warn", float("nan"))):
            with patch.dict(self.current, {key: value}), self.assertRaisesRegex(RuntimeError, "유한"):
                self.workflow()
        self.assertFalse(self.commands)

    def test_failure_and_user_abort(self):
        self.params.update(i_start=0.001, i_stop=0.001)
        for abort in (False, True):
            self.commands.clear()
            event = threading.Event()

            def interrupt(ctx):
                if abort:
                    event.set()
                    ctx.check_abort()
                raise RuntimeError("read failure")

            with patch("lablive.core.recipe.RunContext.emit", autospec=True,
                       side_effect=lambda ctx, *args: interrupt(ctx)):
                try:
                    _, _, status = self.workflow(abort_event=event)
                except RuntimeError as exc:
                    self.assertIn("실행 중단" if abort else "read failure", str(exc))
                else:
                    self.assertTrue(abort)
                    self.assertEqual(status, "aborted")
            self.assertEqual(self.counts(), (0, 1))
            self.assertEqual(self.store.list_runs(1)[0]["status"], "aborted" if abort else "failed")
            self.assertIn(":OUTP OFF", self.commands[self.commands.index(":OUTP ON") + 1:])

    def test_optional_smu_absent(self):
        from lablive.core.bench import scan_all_buses

        hits = [hit for hit in scan_all_buses(self.drivers, sim=True, bench_path=self.runner.bench_path)
                if hit.get("driver") != "keithley2400"]
        params = dict(wl_stop_nm=420, settle_s=0)
        self.node.config = dict(recipe="spectral_responsivity", params=params)
        with patch("lablive.core.bench.scan_all_buses", return_value=hits):
            _, _, status = self.runner.execute(self.recipes.create("spectral_responsivity"), params, sim=True)
            self.assertEqual(status, "completed")
        self.assertEqual(self.workflow(False)[2], "completed")
        self.assertEqual(self.counts(), (0, 0))

    def test_missing_bias_before_open(self):
        self.node.config = dict(recipe="cf_sweep", params=dict(dc_bias_v=1, dc_ilim_a=0.0005))
        with patch("lablive.core.bench.resolve_devices") as resolve:
            with self.assertRaisesRegex(RuntimeError, "smu"):
                self.workflow()
            resolve.assert_not_called()

    def test_deferred_warning_retry(self):
        self.current.update(warn=0.0005, hard=0.003)
        self.drivers._specs["other"] = DriverSpec("other", "Other SMU", ["source_meter"])
        with self.assertRaises(WarningAckRequiredError):
            self.workflow(False)
        self.assertEqual(self.counts(), (0, 0))
        rid, _, status = self.workflow()
        self.assertEqual(status, "completed")
        self.assertEqual(self.store.get_run(rid)["warnings_ack"][0]["value"], 0.002)
        self.assertEqual(len(self.store.list_audit_logs(target_prefix=rid)), 1)

    def test_loop_example_same_warning(self):
        self.current.update(warn=0.0005, hard=0.003)
        rid, _, status = self.runner.execute(self.recipes.create("loop_example"),
            dict(cycles=1, points=2, i_stop=0.002, settle_s=0), sim=True,
            ack_warnings=True, recipe_registry=self.recipes)
        self.assertEqual(status, "completed")
        self.assertEqual(self.store.list_child_runs(rid)[0]["warnings_ack"][0]["value"], 0.002)

    def test_child_different_warning_requires_approval(self):
        self.current.update(warn=0.0005, hard=0.003)
        parent = self.recipes.create("loop_example")
        with patch.object(parent, "run", side_effect=lambda ctx: ctx.call_recipe("smu_iv", self.params)):
            with self.assertRaises(WarningAckRequiredError):
                self.runner.execute(parent, dict(i_stop=0.001), sim=True,
                                    ack_warnings=True, recipe_registry=self.recipes)
        self.assertEqual(self.counts(), (0, 0))

    def test_instrument_warning_audit(self):
        self.current.update(warn=0.0005, hard=0.003)
        self.node.kind = "instrument"
        self.node.config = dict(driver="keithley2400", mode="iv_sweep", params=self.params)
        rid, _, _ = self.workflow(operator="tester")
        ack, = self.store.get_run(rid)["warnings_ack"]
        self.assertEqual((ack["node_id"], ack["mode"], ack["value"]), ("iv", "iv_sweep", 0.002))
        audit, = self.store.list_audit_logs(target_prefix=rid)
        self.assertEqual((audit["operator"], audit["event_type"]), ("tester", "warning_ack"))

    def test_standalone_warning_before_open(self):
        self.current.update(warn=0.0005, hard=0.003)
        with self.assertRaisesRegex(WarningAckRequiredError, "--ack-warnings"):
            self.runner.execute(self.recipe, self.params, sim=True)
        self.assertFalse(self.commands)

    def test_hard_limit_before_auto_discovery(self):
        with patch("lablive.core.bench.scan_all_buses", return_value=[]) as scan:
            with self.assertRaises(HardLimitError):
                self.runner.execute(self.recipe, self.params, sim=True, mode="auto", ack_warnings=True)
            scan.assert_not_called()

    def test_deferred_badge(self):
        self.drivers._specs["other"] = DriverSpec("other", "Other SMU", ["source_meter"])
        status = self.executor.status_callback = Mock()
        with self.assertRaises(HardLimitError):
            self.workflow()
        self.assertEqual(status.call_args.args[0], "iv")
        self.assertIn("current_A", status.call_args.args[1])
        with patch.object(type(self.recipe), "safety_checks", side_effect=ValueError("invalid preview")):
            with self.assertRaisesRegex(ValueError, "invalid preview"):
                self.workflow()
        status.assert_called_with("iv", "invalid preview")
        self.assertFalse(self.commands)

    def test_prompt_before_open(self):
        self.current.update(warn=0.0005, hard=0.003)
        prompt = Mock(return_value=False)
        with self.assertRaisesRegex(WarningAckRequiredError, "--ack-warnings"):
            self.runner.execute(self.recipe, self.params, sim=True, ack_callback=prompt)
        prompt.assert_called_once()
        self.assertFalse(self.commands)
        prompt.reset_mock()
        prompt.return_value = True
        self.runner.execute(self.recipe, self.params, sim=True, ack_callback=prompt)
        prompt.assert_called_once()
        self.assertEqual(self.counts(), (2, 1))

    def test_instrument_rechecks_limits_after_mapping(self):
        from lablive.core.bench import resolve_devices

        self.node.kind = "instrument"
        self.node.config = dict(driver="keithley2400", mode="iv_sweep", params=self.params)
        for key, error in (("hard", HardLimitError), ("warn", WarningAckRequiredError)):
            self.current.update(warn=0.001, hard=0.003)

            def connect(**kwargs):
                devices = resolve_devices(**kwargs)
                self.current[key] = 0.0005
                return devices

            with self.subTest(key=key), patch("lablive.core.bench.resolve_devices", side_effect=connect):
                with self.assertRaises(error):
                    self.workflow()
                self.assertEqual(self.counts(), (0, 0))
                self.assertNotIn(":SOUR:FUNC CURR", self.commands)

    def test_changed_limit_after_prompt_is_blocked(self):
        self.current.update(warn=0.001, hard=0.003)

        def approve(messages):
            self.current["warn"] = 0.0005
            return True

        with self.assertRaisesRegex(WarningAckRequiredError, "--ack-warnings"):
            self.runner.execute(self.recipe, self.params, sim=True, ack_callback=approve)
        self.assertEqual(self.counts(), (0, 0))
        self.assertNotIn(":SOUR:FUNC CURR", self.commands)
