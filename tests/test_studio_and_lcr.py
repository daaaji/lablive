"""Phase 3 검증 테스트: Hioki 3532-50 드라이버/레시피 + FlowGraph 엔진 + PySide6/pyqtgraph Studio."""
from __future__ import annotations

import math
import tempfile
import unittest
from pathlib import Path

import openpyxl

from lablive.cli import platform as cli_platform
from lablive.core.bus import BusManager
from lablive.core.driver import DriverRegistry
from lablive.core.flow import (
    FlowEngine,
    FlowGraph,
    default_cf_flow,
    default_iv_flow,
    eval_math_block,
    eval_math_expr,
)
from lablive.core.store import LabStore
from lablive.drivers.hioki3532 import decode_items, encode_items, parse_measure_response


class TestHioki3532AndRecipes(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="lablive_h3532_test_")
        self.home = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_mr_bitmasks_match_manual_examples(self):
        # 9518-01 매뉴얼 p.79 예제: :MEASure:ITEM 53,18 -> Z, PHASE, CP, D, RS, X
        mr0, mr1, ordered = encode_items(["Z", "PHASE", "CP", "D", "RS", "X"])
        self.assertEqual((mr0, mr1), (53, 18))
        self.assertEqual(ordered, ["Z", "PHASE", "CP", "D", "RS", "X"])
        self.assertEqual(decode_items(53, 18), ordered)

        # 기본 전원 ON 값: 5, 0 -> Z, PHASE
        self.assertEqual(decode_items(5, 0), ["Z", "PHASE"])

    def test_parse_measure_response_and_overflow_sentinels(self):
        # 헤더 OFF (매뉴얼 p.78 예제 1)
        items = ["Z", "PHASE", "CP", "D"]
        parsed = parse_measure_response("31.981E+03,-88.05,4.9736E-9,0.03405", items)
        self.assertAlmostEqual(parsed["Z"], 31981.0)
        self.assertAlmostEqual(parsed["phase_deg"], -88.05)
        self.assertAlmostEqual(parsed["Cp"], 4.9736e-9)
        self.assertAlmostEqual(parsed["D"], 0.03405)

        # 헤더 ON
        parsed_hdr = parse_measure_response("Z 31.981E+03,PHASE -88.05,CP 4.9736E-09,D 0.03405", items)
        self.assertAlmostEqual(parsed_hdr["Z"], 31981.0)
        self.assertAlmostEqual(parsed_hdr["phase_deg"], -88.05)

        # 오버플로우/언더플로우 센티넬 (매뉴얼 p.94)
        ovf = parse_measure_response("99999E+99,-999.9,999999,9999", ["Z", "PHASE", "D", "Q"])
        for k in ("Z", "phase_deg", "D", "Q"):
            self.assertTrue(math.isnan(ovf[k]), f"{k} should be NaN, got {ovf[k]}")

    def test_driver_status_configure_measure_and_safe_off(self):
        dreg = DriverRegistry().load_all()
        bm = BusManager()
        try:
            lcr = dreg.open_driver("hioki3532", "GPIB0::1::INSTR", bm, sim=True)
            st = lcr.status_summary()
            self.assertIn("HIOKI,3532", st["idn"])
            self.assertEqual(st["errors"], [])

            ordered = lcr.configure(level_mode="V", level_v=0.5, speed="NORMAL", trigger="EXT", items=["Z", "PHASE", "CP", "D"])
            self.assertEqual(ordered, ["Z", "PHASE", "CP", "D"])
            lcr.set_frequency(1000.0)
            row = lcr.measure_once(read_monitor=True)
            self.assertTrue(math.isfinite(row["Z"]) and row["Z"] > 0)
            self.assertTrue(math.isfinite(row["Cp"]) and row["Cp"] > 0)
            self.assertIn("V_moni", row)
            self.assertIn("I_moni", row)
            self.assertTrue(lcr.safe_off(reason="test"))
            lcr.close()
        finally:
            bm.close_all()

    def test_cli_lcr_check_and_cf_sweep_sim(self):
        h = ["--home", str(self.home)]
        self.assertEqual(cli_platform.main(h + ["run", "lcr_check", "--sim"]), 0)
        self.assertEqual(
            cli_platform.main(
                h + ["run", "cf_sweep", "--sim", "-P", "f_start=100", "-P", "f_stop=1e5", "-P", "points=8", "-P", "settle_s=0"]
            ),
            0,
        )
        store = LabStore(self.home / "lablive.db")
        runs = store.list_runs(limit=10)
        cf_run = next(r for r in runs if r["recipe"] == "cf_sweep")
        self.assertEqual(cf_run["status"], "completed")
        self.assertEqual(cf_run["summary"]["points"], 8)
        series = store.get_series(cf_run["id"])
        self.assertEqual(series[0]["name"], "cf_sweep")
        self.assertEqual(len(series[0]["rows"]), 8)

        # 1 MHz 초과 대역에서 1.0 V 초과 시 안전 차단(ValueError)
        with self.assertRaises(ValueError):
            cli_platform.main(
                h + ["run", "cf_sweep", "--sim", "-P", "f_start=1e5", "-P", "f_stop=2e6", "-P", "level_v=1.5", "-P", "points=3"]
            )


class TestFlowAndStudio(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="lablive_studio_test_")
        self.home = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_safe_math_evaluator(self):
        val = eval_math_expr("Z * cos(radians(phase_deg))", {"Z": 100.0, "phase_deg": -60.0})
        self.assertAlmostEqual(val, 50.0, places=6)

        block = eval_math_block("ReZ = Z * cos(radians(phase_deg))\nImZ = -Z * sin(radians(phase_deg))", {"Z": 100.0, "phase_deg": -90.0})
        self.assertAlmostEqual(block["ReZ"], 0.0, places=6)
        self.assertAlmostEqual(block["ImZ"], 100.0, places=6)

        with self.assertRaises(ValueError):
            eval_math_expr("__import__('os').system('echo hi')", {})
        with self.assertRaises(ValueError):
            eval_math_expr("(1).__class__", {})

    def test_flow_graph_roundtrip_engine_and_origin_export(self):
        g = default_cf_flow()
        jpath = self.home / "cf_flow.json"
        g.save_json(jpath)
        g2 = FlowGraph.load_json(jpath)
        self.assertEqual(set(g2.nodes.keys()), set(g.nodes.keys()))
        self.assertEqual(len(g2.edges), len(g.edges))

        plotted: list[tuple[str, dict]] = []
        eng = FlowEngine(g2, plot_callback=lambda nid, rec: plotted.append((nid, rec)))
        eng.push_source("src_cf", {"freq_Hz": 1000.0, "Z": 100.0, "phase_deg": -60.0, "Cp": 4.7e-9})
        eng.push_source("src_cf", {"freq_Hz": 10000.0, "Z": 50.0, "phase_deg": -80.0, "Cp": 4.6e-9})

        self.assertTrue(any(nid == "plot_z" and abs(rec["ReZ"] - 50.0) < 1e-6 for nid, rec in plotted))
        self.assertEqual(len(eng.sink_buffers["sink_origin"]), 2)

        csv_out = eng.export_sink_csv("sink_origin", self.home / "origin.csv")
        self.assertTrue(csv_out.is_file())
        xlsx_out = eng.export_sink_xlsx("sink_origin", self.home / "origin.xlsx")
        wb = openpyxl.load_workbook(str(xlsx_out))
        self.assertEqual(wb["Data"].max_row, 3)  # header + 2 rows
        wb.close()

        # SMU I-V 프리셋도 정상 동작 확인
        g_iv = default_iv_flow()
        eng_iv = FlowEngine(g_iv)
        eng_iv.push_source("src_iv", {"set_I_A": 0.01, "meas_V": 6.2, "meas_I_A": 0.01})
        self.assertAlmostEqual(eng_iv.sink_buffers["sink_origin"][0]["P_W"], 0.062)

    def test_studio_window_smoke(self):
        try:
            from PySide6.QtWidgets import QApplication
            from lablive.core.studio import StudioWindow
        except ImportError as e:
            self.skipTest(f"PySide6/pyqtgraph 없음: {e}")

        app = QApplication.instance() or QApplication([])
        win = StudioWindow(home=str(self.home), sim=True)
        try:
            self.assertIn("plot_z", win._plot_widgets)
            self.assertIn("num_live", win._plot_widgets)

            # 노드 제목·포트 텍스트가 GC되지 않고 표시되는지 확인
            ni = win._node_items["src_cf"]
            self.assertEqual(ni._title_item.text(), ni.node.title)
            self.assertTrue(ni._title_item.isVisible())
            self.assertEqual(ni.out_ports["record"]._label_item.text(), "record")
            self.assertTrue(ni.out_ports["record"]._label_item.isVisible())

            # 실시간 데이터 푸시 → _flush_queues → 플롯/숫자 반영 확인
            win.engine.push_source("src_cf", {"freq_Hz": 1000.0, "Z": 1200.0, "phase_deg": -75.0, "Cp": 4.7e-9})
            win.engine.push_source("src_cf", {"freq_Hz": 10000.0, "Z": 300.0, "phase_deg": -85.0, "Cp": 4.6e-9})
            win._flush_queues()
            self.assertEqual(len(win._plot_widgets["plot_z"]._x_data), 2)
            self.assertIn("Z =", win._plot_widgets["num_live"].num_lbl.text())

            # 프리셋 전환 확인
            win.load_graph(default_iv_flow())
            self.assertIn("plot_iv", win._plot_widgets)
            app.processEvents()
        finally:
            win.close()
            app.processEvents()


if __name__ == "__main__":
    unittest.main()
