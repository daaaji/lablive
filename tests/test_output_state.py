import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from lablive.core.bus import BusManager, SimBusTransport
from lablive.core.driver import DriverRegistry, shutdown_devices_by_bus
from lablive.core.flow import FlowEngine, FlowGraph, WorkflowExecutor
from lablive.core.modes import ModeRegistry
from lablive.core.safety import LimitsStore
from lablive.core.store import LabStore
from lablive.keithley2400 import Keithley2400


class OutputStateTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.enterContext(patch("lablive.config._home", str(self.root)))
        self.registry = DriverRegistry().load_all()
        self.bus = BusManager()
        self.addCleanup(self.bus.close_all)
        self.smu = self.open_device("keithley2400", "GPIB0::24::INSTR")
        self.pulser = self.open_device("agilent81110a", "GPIB0::10::INSTR")
        self.led = Keithley2400.__new__(Keithley2400)
        self.led.mode = "I"
        self.led.dev = Mock(io_errors=(OSError,))

    def open_device(self, driver, address):
        dev = self.registry.open_driver(driver, address, self.bus, sim=True)
        self.addCleanup(dev.close)
        return dev

    def test_corrupt_reply_never_verifies_off(self):
        for dev in (self.smu, self.pulser):
            with self.subTest(driver=dev.spec.name), patch.object(dev, "raw_query", return_value="BAD_REPLY_10"):
                result, = shutdown_devices_by_bus([("test", dev)], reason="finish", log=lambda _: None)
                self.assertEqual(result[-1], "failed")
        self.led.dev.query.return_value = "BAD_REPLY_10"
        self.assertFalse(self.led.safe_off(tries=1))

    def test_exact_replies(self):
        from lablive.output_state import output_state
        for name in ("keithley2400", "agilent81110a"):
            for expected, replies in (
                ("OFF", ("0", "+0", " off\r\n")),
                ("ON", ("1", "+1", "On")),
                ("UNKNOWN", ("", " ", "BAD_REPLY_10", "11", "10", "0.0", "0\n1", "OFF;", "0\x00", None)),
            ):
                for reply in replies:
                    with self.subTest(driver=name, reply=reply):
                        self.assertEqual(output_state(name, reply), expected)
        self.assertEqual(output_state("unsupported", "0"), "UNKNOWN")

    def test_status_and_led_shutdown(self):
        for reply, expected in (("OFF", False), ("+1", True), ("BAD_REPLY_10", None), ("", None)):
            self.led.dev.query.return_value = reply
            with self.subTest(reply=reply), patch.object(self.smu, "raw_query", return_value=reply):
                for dev in (self.smu, self.led):
                    if expected is None:
                        with self.assertRaises(RuntimeError):
                            dev.output_is_on()
                    else:
                        self.assertIs(dev.output_is_on(), expected)
                    self.assertEqual(dev.safe_off(tries=1), expected is False)

    def test_retry_requires_final_confirmation(self):
        with patch.object(self.smu, "raw_query", side_effect=[TimeoutError(), "BAD_REPLY_10", "+0"]) as query:
            self.assertTrue(self.smu.safe_off(tries=3))
            self.assertEqual(query.call_count, 3)
        for error in (TimeoutError, NotImplementedError):
            with patch.object(self.smu, "raw_query", side_effect=error):
                self.assertFalse(self.smu.safe_off(tries=1))
                self.assertEqual(self.smu.last_safe_off_status, "failed")
            self.led.dev.query.side_effect = error
            self.assertFalse(self.led.safe_off(tries=1))

    def test_both_channels_must_confirm(self):
        for replies in (("0", "1"), ("0", ""), ("BAD_REPLY_10", "0"),
                        (TimeoutError(), "0"), ("0", NotImplementedError()), ("OFF", "+0")):
            with (self.subTest(replies=replies),
                  patch.object(self.pulser, "raw_write") as write,
                  patch.object(self.pulser, "raw_query", side_effect=replies) as query):
                ok = replies == ("OFF", "+0")
                self.assertEqual(self.pulser.safe_off(), ok)
                self.assertEqual(self.pulser.last_safe_off_status, "verified_off" if ok else "failed")
                self.assertEqual([c.args[0] for c in write.call_args_list], [":OUTP1 OFF", ":OUTP2 OFF"])
                self.assertEqual([c.args[0] for c in query.call_args_list], [":OUTP1?", ":OUTP2?"])

    def test_first_write_failure_does_not_skip_second(self):
        with (patch.object(self.pulser, "raw_write", side_effect=[OSError(), None]) as write,
              patch.object(self.pulser, "raw_query", return_value="0")):
            self.assertFalse(self.pulser.safe_off())
            self.assertEqual(write.call_args_list[-1].args[0], ":OUTP2 OFF")

    def test_verify_continues_after_read_failure(self):
        import json
        from lablive.core.verify import verify_bench
        query = SimBusTransport.query

        def timeout(dev, cmd, **kwargs):
            if cmd == ":OUTP1?":
                raise TimeoutError()
            return query(dev, cmd, **kwargs)

        with patch.object(SimBusTransport, "query", timeout):
            rc = verify_bench(sim=True, aliases=["pulser"], off=True, out=self.root)
        self.assertEqual(rc, 1)
        report, = self.root.glob("*/report.json")
        row, = json.loads(report.read_text(encoding="utf8"))["devices"]
        self.assertEqual((row["result"], row["after"]), ("UNVERIFIED", ["UNKNOWN", "OFF"]))
        self.assertEqual([e["command"] for e in row["events"]][-5:],
                         [":OUTP1 OFF", ":OUTP2 OFF", ":OUTP1?", ":OUTP2?", "close"])

    def test_status_cli_rejects_damaged_reply(self):
        from lablive.cli import k2400
        from contextlib import redirect_stdout
        from io import StringIO
        output = StringIO()
        with (patch.object(k2400, "Keithley2400", return_value=self.led),
              patch.object(k2400.common, "_utf8_console"), redirect_stdout(output)):
            self.led.dev.query.return_value = "BAD_REPLY_10"
            with patch.object(Keithley2400, "bus_info", "mock"), patch.object(self.led, "errors", return_value=[]):
                self.led.port = self.led.transport = "mock"
                self.assertEqual(k2400.main(["status"]), 1)
                self.assertEqual(k2400.main(["off"]), 1)
        self.assertIn("UNKNOWN", output.getvalue())

    def test_no_readback_is_not_verification(self):
        from lablive.core.driver import safe_off_result, safe_off_status_label
        self.assertEqual(safe_off_result(object(), True), "unverified")
        self.assertEqual(safe_off_status_label("unverified"), "미확인")
        self.assertEqual(safe_off_status_label("passive"), "출력 없음")
        self.smu.last_safe_off_status = "verified_off"
        self.assertEqual(safe_off_result(self.smu, False), "failed")

    def executor(self):
        graph = FlowGraph()
        store = LabStore(self.root / "runs.db")
        limits = LimitsStore(self.root / "limits.json", defaults=self.registry.limits_defaults())
        return WorkflowExecutor(graph, FlowEngine(graph), self.registry, ModeRegistry().load_all(),
                                store, limits, self.root / "bench.yaml", log=lambda _: None,
                                output_callback=Mock(), status_callback=Mock())

    def test_manual_off_unconfirmed(self):
        ex = self.executor()
        ex._manual_control_ready = True
        ex._active_devices["smu"] = self.smu
        ex._hold_nodes["hold"] = "smu", None, {}, {}
        for value, code in ((True, "unverified"), (False, "failed"), (True, "verified_off")):
            self.smu.last_safe_off_status = code
            with patch.object(self.smu, "safe_off", return_value=value):
                ex.set_device_output("smu", False)
            ex.output_callback.assert_called_with("smu", False if code == "verified_off" else None)
            if code != "verified_off":
                self.assertIn("미확인", ex.status_callback.call_args.args[1])

    def test_workflow_shutdown_db_and_gui(self):
        from lablive.core.flow import FlowNode
        ex = self.executor()
        ex.graph.add_node(FlowNode("bias", "instrument", "Bias", config=dict(
            driver="keithley2400", mode="cc_hold", params=dict(current_a=0.001, settle_s=0))))
        query = SimBusTransport.query

        def corrupt(dev, cmd, **kwargs):
            return "BAD_REPLY_10" if cmd == ":OUTP?" else query(dev, cmd, **kwargs)

        with patch.object(SimBusTransport, "query", corrupt):
            rid, summary, _ = ex.execute(sim=True)
        self.assertEqual(summary["shutdown"], {"keithley2400": "failed"})
        self.assertEqual(ex.store.get_run(rid)["summary"]["shutdown"], summary["shutdown"])
        ex.output_callback.assert_called_with("keithley2400", None)
        ex.status_callback.assert_called_with("bias", "OFF 미확인")

    def test_platform_cli_failed_readback(self):
        from contextlib import redirect_stdout
        from io import StringIO
        from lablive.cli.platform import main

        query = SimBusTransport.query

        def corrupt(dev, cmd, **kwargs):
            return "BAD_REPLY_10" if cmd == ":OUTP?" else query(dev, cmd, **kwargs)

        output = StringIO()
        with patch.object(SimBusTransport, "query", corrupt), redirect_stdout(output):
            rc = main(["--home", str(self.root), "run", "smu_iv", "--sim",
                       "-P", "points=1", "-P", "dwell_s=0"])
        self.assertEqual(rc, 1)
        self.assertIn("OFF 미확인", output.getvalue())
        run, = LabStore(self.root / "lablive.db").list_runs()
        self.assertEqual(run["summary"]["shutdown"]["smu"], "failed")

    def test_led_status_survives_refresh_and_save(self):
        from matplotlib.figure import Figure
        from lablive.gui import LiveApp
        from lablive.led_session import LedSession
        from lablive.liveplot import LivePlot

        session = LedSession(Mock(range=1), Mock(), 0.001, i_max=0.01, run_dir=str(self.root))
        session.stopped = True
        app = Mock(s=session, _fault_shown=True)
        plot = LivePlot(session, fig=Figure())
        for fault, confirmed in ((None, True), (None, False), ("trip", False), ("trip", None), ("trip", True)):
            session.fault = fault
            session.meta["k_off_ok"] = confirmed
            with self.subTest(fault=fault, confirmed=confirmed):
                for _ in range(2):
                    LiveApp._update_status(app)
                    plot.update()
                path = self.root / "final.png"
                plot.save(path)
                self.assertTrue(path.is_file())
                for label in (app._set_status.call_args.args[0], plot.badge.get_text()):
                    self.assertIn("FAULT" if fault else "STOPPED", label)
                    self.assertEqual("LED OFF 미확인" in label, not confirmed)
                    self.assertIn("LED OFF", label)

    def test_no_reopen_after_unsupported_or_last_attempt(self):
        with (patch.object(self.smu.transport, "reopen") as reopen,
              patch.object(self.smu, "raw_write"),
              patch.object(self.smu, "raw_query", side_effect=NotImplementedError) as query):
            self.assertFalse(self.smu.safe_off())
            self.assertEqual(self.smu.last_safe_off_status, "failed")
            query.assert_called_once()
            reopen.assert_not_called()
            query.side_effect = TimeoutError
            self.assertFalse(self.smu.safe_off(tries=2))
            reopen.assert_called_once()
        self.led.dev.query.side_effect = TimeoutError
        self.assertFalse(self.led.safe_off(tries=2))
        self.led.dev.reopen.assert_called_once()

    def test_led_retry_clears_prior_confirmation(self):
        from lablive.led_session import LedSession
        session = LedSession(Mock(), Mock(), 0.001, i_max=0.01, run_dir=str(self.root))
        session.k.safe_off.side_effect = [True, OSError("disconnected")]
        self.assertTrue(session._led_off())
        with self.assertRaises(OSError):
            session._led_off()
        self.assertIsNone(session.meta["k_off_ok"])

    def test_unknown_badge_is_red(self):
        from lablive.core.studio import NodeItem

        node = Mock()
        for text in ("OFF 미확인", "미확인 (수동 토글)", "실패 (미확인) (수동 토글)"):
            NodeItem.set_status_text(node, text)
            brush = node._status_item.setBrush.call_args.args[0]
            self.assertEqual(brush.color().name(), "#c62828")

    def test_speed_preserves_off_warning_on_restore_error(self):
        from contextlib import redirect_stdout
        from io import StringIO
        from lablive.cli import check, k2400

        for speed in (lambda k: check.speed_test(None, k, n=1), lambda k: k2400._run_speed(k, n=1)):
            k = Mock()
            k.setup_current_source.return_value = ([], [])
            k.verify_current.return_value = (True, "CURR", 0)
            k.read.return_value = (0, 0)
            k.safe_off.return_value = False
            def write(cmd):
                if k.safe_off.called:
                    raise OSError("restore")
                return True

            k.ws.side_effect = write
            output = StringIO()
            with self.subTest(speed=speed), redirect_stdout(output):
                with self.assertRaisesRegex(OSError, "restore"):
                    speed(k)
                self.assertIn("OUTPUT OFF 확인 실패", output.getvalue())
                k.safe_off.reset_mock()
                k.read.side_effect = RuntimeError("measurement")
                with self.assertRaisesRegex(RuntimeError, "measurement"):
                    speed(k)

    def test_exception_labels_after_shutdown(self):
        from queue import Queue
        from lablive.core.flow import FlowNode
        from lablive.core.gui_launcher import RunTab
        from lablive.core.recipe import RecipeRegistry
        from lablive.core.studio import StudioWindow

        recipes = RecipeRegistry().load_all()
        recipe = recipes.create("smu_iv")
        for abort in (False, True):
            for studio in (False, True):
                with self.subTest(abort=abort, studio=studio):
                    ex = self.executor()
                    ui = Mock(_running=False, sim=True, drv_reg=self.registry, rec_reg=recipes,
                              store=ex.store, limits=ex.limits, bench_path=ex.bench_path,
                              engine=ex.engine, graph=ex.graph, mode_reg=ex.mode_reg,
                              _plot_widgets={}, _node_items={}, _toolbar_toggles={}, _log_queue=Queue())
                    ui.binding_errors.return_value = []
                    ui.chk_keep_alive.isChecked.return_value = False
                    ui.graph.add_node(FlowNode("src", "source", "IV", config=dict(recipe="smu_iv")))
                    ui.app = ui
                    ui.post_ui.side_effect = lambda fn: fn()
                    ui._current_recipe = recipe
                    ui.evaluate_safety_preview.return_value = Mock(hard_violations=[], warnings=[])
                    ui._collect_raw_params.return_value = {}
                    ui.bench_tab.mode_var.get.return_value = "auto"
                    ui.operator_var.get.return_value = ui.note_var.get.return_value = ""
                    ui._on_run_done.side_effect = lambda msg, status: RunTab._on_run_done(ui, msg, status)
                    with patch("threading.Thread") as worker:
                        if studio:
                            StudioWindow.start_run(ui, skip_preview=True)
                        else:
                            RunTab.start_run(ui)
                        target = worker.call_args.kwargs["target"]

                    def fail(ctx):
                        if abort:
                            ctx.abort_event.set()
                            ctx.check_abort()
                        raise RuntimeError("read failure")

                    with (patch.object(type(recipe), "run", side_effect=fail),
                          patch("lablive.drivers.keithley2400.Driver.safe_off", return_value=False)):
                        target()
                    if studio:
                        lines = list(ui._log_queue.queue)
                        self.assertEqual(lines[-1], "__RUN_DONE__")
                        label = lines[-2]
                    else:
                        label = ui.run_state_lbl.config.call_args.kwargs["text"]
                    self.assertIn("OFF 미확인", label)
                    self.assertIn("ABORTED" if abort else "FAILED", label)
                    self.assertEqual(ui.store.list_runs(1)[0]["summary"]["shutdown"]["smu"], "failed")
