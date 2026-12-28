import os
import unittest
from tempfile import TemporaryDirectory
from unittest.mock import patch

from lablive.core import flow


class TestPortContracts(unittest.TestCase):
    def setUp(self):
        self.g = flow.default_iv_flow()
        self.target = self.g.nodes["math_p"]
        self.target.input_specs["in"] = flow.PortSpec("number", "V", required=True)
        self.edge = self.g.incoming("math_p")[0]
        self.edge.src_port = "meas_V"

    def test_roundtrip_and_preview_hash(self):
        restored = flow.FlowGraph.from_dict(self.g.to_dict())
        self.assertEqual(restored.to_dict(), self.g.to_dict())
        self.assertEqual(restored.port_errors(), [])
        self.target.input_specs["in"] = flow.PortSpec("number", "A")
        self.assertNotEqual(restored.structure_hash(), self.g.structure_hash())
        self.assertIn("단위", self.g.describe_plan()["errors"][0])

    def test_required_type_and_direction(self):
        self.edge.src_port = "record"
        self.assertIn("자료형", self.g.port_errors()[0])
        self.edge.dst_port = "P_W"
        self.assertIn("입력 포트 없음", self.g.port_errors()[0])
        self.g.remove_edge(self.edge)
        self.assertIn("필수 입력", self.g.port_errors()[0])

    def test_cycle_and_missing_node(self):
        self.g.add_edge("math_p", "record", "math_p", "in")
        self.assertIn("순환", self.g.port_errors()[-1])
        data = self.g.to_dict()
        data["edges"][0]["src_node"] = "missing"
        self.assertIn("missing", flow.FlowGraph.from_dict(data).port_errors()[0])

    def test_reject_before_device_resolution(self):
        self.edge.src_port = "deleted"
        executor = flow.WorkflowExecutor(self.g, flow.FlowEngine(self.g), None, None, None, None, "")
        with patch("lablive.core.bench.resolve_devices") as resolve:
            with self.assertRaisesRegex(ValueError, "src_iv.deleted"):
                executor.execute(sim=True)
            resolve.assert_not_called()

    def test_specs_respect_node_direction_without_edges(self):
        for kind in ("source", "instrument", "control"):
            for required in (False, True):
                with self.subTest(kind=kind, required=required):
                    g = flow.FlowGraph()
                    node = g.add_node(flow.FlowNode("n", kind, kind))
                    node.input_specs["in"] = flow.PortSpec("number", "V", required=required)
                    self.assertEqual(g.port_errors(), ["n.in: 입력 포트 없음"])
        for kind in ("plot", "sink"):
            with self.subTest(kind=kind):
                g = flow.FlowGraph()
                node = g.add_node(flow.FlowNode("n", kind, kind))
                node.output_specs["record"] = flow.PortSpec("record")
                self.assertEqual(g.port_errors(), ["n.record: 출력 포트 없음"])

    def test_muted_group_still_requires_valid_wiring(self):
        self.g.add_group(flow.FlowGroup("draft", "Draft", muted=True))
        self.target.group_id = "draft"
        self.g.remove_edge(self.edge)
        self.assertEqual(self.g.describe_plan()["errors"], ["math_p.in: 필수 입력 미연결"])

    @patch.dict(os.environ, {"QT_QPA_PLATFORM": "offscreen"})
    def test_studio_preview_and_skip_preview_block_invalid_ports(self):
        try:
            from PySide6.QtWidgets import QApplication, QMessageBox
            from lablive.core.studio import PlanPreviewDialog, StudioWindow
        except ImportError as exc:
            self.skipTest(f"PySide6/pyqtgraph 없음: {exc}")
        app = QApplication.instance() or QApplication([])
        with TemporaryDirectory() as home, patch("lablive.config._home", None):
            win = StudioWindow(home=home, sim=True)
            try:
                win.graph = self.g
                dlg = PlanPreviewDialog(win, self.g, win.mode_reg)
                # The power expression also needs current, absent on the voltage-only wire.
                self.assertFalse(dlg.run_button.isEnabled())
                self.assertIn("meas_I_A", dlg.warn_lbl.text())
                self.g.add_edge("src_iv", "meas_I_A", "math_p", "in")
                self.target.input_specs["in"] = flow.PortSpec("number", required=True)
                dlg.refresh()
                self.assertTrue(dlg.run_button.isEnabled())
                self.edge.src_port = "deleted"
                dlg.refresh()
                self.assertFalse(dlg.run_button.isEnabled())
                self.assertIn("src_iv.deleted", dlg.warn_lbl.text())
                with patch.object(QMessageBox, "warning") as warning, patch.object(
                    win.engine, "clear_buffers", side_effect=AssertionError("실행 준비 진입")
                ):
                    win.start_run(skip_preview=True)
                    warning.assert_called_once()
                    self.assertIn("src_iv.deleted", warning.call_args.args[2])
                    self.assertFalse(win._running)
            finally:
                win.close()
                app.processEvents()

    def test_builtin_presets(self):
        for factory in (flow.default_cf_flow, flow.default_iv_flow, flow.preset_bias_cf_flow,
                        flow.preset_segment_sweep_flow, flow.preset_cf_instrument_flow,
                        flow.preset_iv_instrument_flow, flow.preset_spectral_responsivity_flow):
            with self.subTest(factory=factory.__name__):
                self.assertEqual(factory().port_errors(), [])
