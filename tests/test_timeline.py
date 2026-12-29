import io
import json
import os
import tempfile
import threading
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from lablive.cli import platform
from lablive.core.driver import DriverRegistry
from lablive.core.flow import FlowEngine, FlowGraph, FlowGroup, FlowNode, WorkflowExecutor
from lablive.core.modes import ModeRegistry
from lablive.core.safety import LimitsStore
from lablive.core.store import LabStore
from lablive.core.timeline import RunTimeline


class TestTimeline(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.db = self.home / "lab.db"
        self.store = LabStore(self.db)
        self.drivers = DriverRegistry().load_all()
        self.modes = ModeRegistry().load_all()
        self.graph = FlowGraph("Timeline")
        self.graph.add_group(FlowGroup("measure", "Measure", repeat=2))
        self.graph.add_node(FlowNode("wait", "control", "Wait", group_id="measure",
                                     config={"driver": "control", "mode": "wait_delay",
                                             "params": {"seconds": 0}}, outputs=["waited_s"]))
        self.graph.add_group(FlowGroup("gate", "Gate", order=2, loop_mode="if",
                                      while_expr="wait.waited_s >= 0"))
        self.graph.add_node(FlowNode("calc", "math", "Value", group_id="gate",
                                     config={"expr": "y = wait.waited_s + 1"}, outputs=["y"]))

    def executor(self):
        return WorkflowExecutor(self.graph, FlowEngine(self.graph), self.drivers, self.modes, self.store,
                                LimitsStore(self.home / "limits.json", defaults=self.drivers.limits_defaults()),
                                self.home / "bench.yaml", log=lambda _: None)

    def test_repeated_nodes_analysis_and_skip(self):
        rid, _, _ = self.executor().execute(sim=True)
        self.graph.groups["gate"].while_expr = "wait.waited_s < 0"
        second, _, _ = self.executor().execute(sim=True)
        saved = LabStore(self.db).get_timeline(rid)
        events = saved["events"]
        self.assertEqual([e["queued_us"] for e in events], sorted(e["queued_us"] for e in events))
        for e in events:
            self.assertLessEqual(0, e["queued_us"])
            self.assertLessEqual(e["queued_us"], e["start_us"])
            self.assertLessEqual(e["start_us"], e["end_us"])
        first, last = [e for e in events if e["kind"] == "node"]
        self.assertEqual([first["attempt"], last["attempt"]], [1, 2])
        self.assertLessEqual(first["end_us"], last["queued_us"])
        self.assertEqual([e["status"] for e in events if e["kind"] == "branch"], ["PASS"])
        self.assertEqual([e["key"] for e in events if e["kind"] == "analysis"], ["calc"])
        other = self.store.get_timeline(second)["events"]
        self.assertIn(("group", "skipped"), [(e["kind"], e["status"]) for e in other])
        self.assertNotIn("calc", [e["key"] for e in other])

    def test_while_exit_and_pending_verdict(self):
        measure = self.graph.groups["measure"]
        measure.loop_mode = "while"
        measure.while_expr = "0"
        rid, _, _ = self.executor().execute(sim=True)
        rows = self.store.get_timeline(rid)["events"]
        self.assertEqual([e["status"] for e in rows if e["kind"] == "branch"],
                         ["CONDITION_MET", "PENDING"])
        self.assertFalse(any(e["kind"] == "node" for e in rows))

    def test_timeline_storage_error_preserves_measurement(self):
        with patch.object(self.store, "save_timeline", side_effect=OSError("disk error")):
            rid, _, status = self.executor().execute(sim=True)
        self.assertEqual(status, "completed")
        self.assertEqual(self.store.get_run(rid)["status"], "completed")
        self.assertTrue(self.store.get_series(rid))
        self.assertIsNone(self.store.get_timeline(rid))

    def test_shared_bus_worker_occupancy(self):
        self.graph = FlowGraph()
        for n in ("23", "24"):
            self.graph.add_node(FlowNode("bias" + n, "instrument", "Hold", config={
                "driver": "keithley2400", "address": f"GPIB0::{n}::INSTR", "mode": "dc_bias_hold",
                "params": {"voltage_v": 1, "settle_s": 0}}))
        rid, _, _ = self.executor().execute(sim=True)
        events = self.store.get_timeline(rid)["events"]
        nodes = {e["key"]: e for e in events if e["kind"] == "node"}
        self.assertEqual(nodes["bias23"]["queued_us"], nodes["bias24"]["queued_us"])
        slots = sorted((e for e in events if e["kind"] == "bus" and e["key"] == "GPIB0"),
                       key=lambda e: e["start_us"])
        self.assertEqual({e["owner"][1] for e in slots if e["owner"]}, set(nodes))
        for a, b in zip(slots, slots[1:]):
            self.assertLessEqual(a["end_us"], b["start_us"])
        for e in slots:
            if e["owner"]:
                node = nodes[e["owner"][1]]
                self.assertLessEqual(node["start_us"], e["queued_us"])
                self.assertLessEqual(e["end_us"], node["end_us"])

    def test_failure_and_estop_reasons(self):
        mode = self.modes.get("control", "wait_delay")
        with patch.object(mode, "run", side_effect=TimeoutError("sim timeout")), self.assertRaises(RuntimeError):
            self.executor().execute(sim=True)
        run, = self.store.list_runs()
        failed = self.store.get_timeline(run["id"])["events"]
        self.assertEqual(failed[-1]["code"], "TIMEOUT")
        self.assertEqual(failed[-1]["key"], "wait")
        self.assertIn("sim timeout", failed[-1]["reason"])
        ex = self.executor()

        def stop(ctx):
            ex.emergency_stop()
            ctx.check_abort()

        with patch.object(mode, "run", side_effect=stop), self.assertRaises(RuntimeError):
            ex.execute(sim=True)
        aborted, = [r for r in self.store.list_runs() if r["status"] == "aborted"]
        last = self.store.get_timeline(aborted["id"])["events"][-1]
        self.assertEqual((last["status"], last["code"]), ("aborted", "ESTOP"))

    def test_cli_no_plugins_or_legacy_reconstruction(self):
        rid, _, _ = self.executor().execute(sim=True)
        self.store.create_run("old", "studio_flow")
        before = self.store.get_run(rid)
        output = io.StringIO()
        with patch.object(platform.config, "db_file", return_value=self.db), \
                patch.object(platform.common, "_utf8_console"), redirect_stdout(output), \
                redirect_stderr(io.StringIO()), patch.object(DriverRegistry, "load_all", side_effect=AssertionError):
            self.assertEqual(platform.main(["runs", "timeline", rid]), 0)
            self.assertEqual(platform.main(["runs", "timeline", "old"]), 1)
        self.assertEqual(json.loads(output.getvalue()), {"run_id": rid, **self.store.get_timeline(rid)})
        self.assertEqual(self.store.get_run(rid), before)
        self.assertIsNone(self.store.get_timeline("old"))

    def test_bounded_detail_retains_decisions(self):
        trace = RunTimeline(threading.Event(), detail_limit=2)
        trace.end(trace.start("branch", "if"), "PENDING")
        for _ in range(4):
            trace.end(trace.start("poll", "hold"))
        result = trace.finish("completed", {}, "completed")
        self.assertEqual(result["dropped"], 2)
        self.assertEqual([e["kind"] for e in result["events"]], ["branch", "poll", "poll", "run"])

    @patch.dict(os.environ, {"QT_QPA_PLATFORM": "offscreen"})
    def test_studio_missing_run_event_and_corrupt_json(self):
        from PySide6.QtWidgets import QApplication
        from lablive.core.timeline_view import TimelineDialog
        app = QApplication.instance() or QApplication([])
        rid, _, _ = self.executor().execute(sim=True)
        trace = self.store.get_timeline(rid)
        trace["events"] = [e for e in trace["events"] if e["kind"] != "run"]
        with self.store._connect() as conn:
            conn.execute("UPDATE workflow_timeline SET payload=? WHERE run_id=?", (json.dumps(trace), rid))
        dialog = TimelineDialog(self.store)
        self.addCleanup(dialog.close)
        self.assertIn("종료 기록 누락", dialog.info.text())
        self.assertNotIn("완료", dialog.info.text())
        self.assertGreater(dialog.model.rowCount(), 0)
        for payload in ("{", '{"events":[{}]}'):
            with self.store._connect() as conn:
                conn.execute("UPDATE workflow_timeline SET payload=? WHERE run_id=?", (payload, rid))
            dialog.load_run()
            app.processEvents()
            self.assertIn("손상", dialog.info.text())
            self.assertEqual(dialog.model.rowCount(), 0)
            self.assertFalse(dialog.detail.toPlainText())

    @patch.dict(os.environ, {"QT_QPA_PLATFORM": "offscreen"})
    def test_studio_read_only_filters_and_legacy(self):
        from PySide6.QtWidgets import QApplication, QAbstractItemView
        from lablive.core.timeline_view import TimelineDialog
        app = QApplication.instance() or QApplication([])
        rid, _, _ = self.executor().execute(sim=True)
        self.store.create_run("old", "studio_flow")
        dialog = TimelineDialog(self.store)
        dialog.runs.setCurrentIndex(dialog.runs.findData(rid))
        dialog.show()
        app.processEvents()
        self.assertEqual(dialog.table.editTriggers(), QAbstractItemView.NoEditTriggers)
        self.assertTrue(dialog.detail.isReadOnly())
        dialog.kind.setCurrentIndex(dialog.kind.findData("node"))
        dialog.search.setText("wait")
        self.assertEqual(dialog.model.rowCount(), 2)
        dialog.runs.setCurrentIndex(dialog.runs.findData("old"))
        self.assertEqual(dialog.model.rowCount(), 0)
        self.assertIn("없습니다", dialog.info.text())
        dialog.close()
