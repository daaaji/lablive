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
    PresetLibrary,
    WorkflowExecutor,
    default_cf_flow,
    default_iv_flow,
    eval_math_block,
    eval_math_expr,
    preset_bias_cf_flow,
    preset_segment_sweep_flow,
)
from lablive.core.modes import ModeRegistry, build_freq_sweep, parse_voltage_segments, save_custom_yaml_mode, validate_3532_level
from lablive.core.recipe import RecipeRegistry, RecipeRunner
from lablive.core.safety import LimitsStore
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

    def test_studio_rebuild_preserves_unverified_output(self):
        try:
            from PySide6.QtWidgets import QApplication
            from lablive.core.studio import StudioWindow, node_device_key
        except ImportError as e:
            self.skipTest(f"PySide6/pyqtgraph 없음: {e}")

        app = QApplication.instance() or QApplication([])
        win = StudioWindow(home=str(self.home), sim=True)
        try:
            node = win.graph.nodes["inst_2400"]
            key = node_device_key(node)[0]
            win._output_queue.put((key, None))
            win._log_queue.put("__RUN_DONE__")
            win._flush_queues()
            win._rebuild_output_toggles()
            win._rebuild_inspector(node.id)
            for button in (win._toolbar_toggles[key], win._insp_toggle_btn):
                self.assertIn("미확인", button.text())
                self.assertFalse(button.isChecked())
                self.assertEqual(button.styleSheet(), win._toggle_btn_style(None))
        finally:
            win.close()
            app.processEvents()

    def test_studio_window_smoke(self):
        try:
            from PySide6.QtWidgets import QApplication
            from lablive.core.studio import StudioWindow
        except ImportError as e:
            self.skipTest(f"PySide6/pyqtgraph 없음: {e}")

        app = QApplication.instance() or QApplication([])
        win = StudioWindow(home=str(self.home), sim=True)
        try:
            self.assertIn("grp_bias_cf", win._group_items)
            self.assertIn("inst_2400", win._node_items)
            self.assertIn("inst_3532", win._node_items)
            self.assertIn("plot_z", win._plot_widgets)
            self.assertIn("num_live", win._plot_widgets)
            self.assertEqual(win.lib_tabs.count(), 2)

            # 노드 제목·인라인 모드·포트 텍스트가 GC되지 않고 표시되는지 확인
            ni = win._node_items["inst_3532"]
            self.assertIn("Hioki 3532-50", ni._title_item.text())
            self.assertTrue(ni._title_item.isVisible())
            self.assertIsNotNone(ni._mode_item)
            self.assertTrue(ni._mode_item.isVisible())
            self.assertEqual(ni.out_ports["record"]._label_item.text(), "record")
            self.assertTrue(ni.out_ports["record"]._label_item.isVisible())

            # 접이식 라이브러리 패널 토글 확인
            win.btn_drawer.setChecked(False)
            win.toggle_drawer()
            self.assertTrue(win.drawer.isHidden())
            self.assertIn("▶", win.btn_drawer.text())
            win.btn_drawer.setChecked(True)
            win.toggle_drawer()
            self.assertFalse(win.drawer.isHidden())

            # 실시간 데이터 푸시 + 상태 업데이트 → _flush_queues → 플롯/숫자/상태 반영
            win._status_queue.put(("inst_2400", "HOLD ON 2.000 V (0.00 mA)"))
            win.engine.push_source("inst_3532", {"freq_Hz": 1000.0, "Z": 1200.0, "phase_deg": -75.0, "Cp": 4.7e-9})
            win.engine.push_source("inst_3532", {"freq_Hz": 10000.0, "Z": 300.0, "phase_deg": -85.0, "Cp": 4.6e-9})
            win._flush_queues()
            self.assertEqual(len(win._plot_widgets["plot_z"]._x_data), 2)
            self.assertIn("Cp =", win._plot_widgets["num_live"].num_lbl.text())
            self.assertIn("HOLD ON", win._node_items["inst_2400"]._status_item.text())

            # 프리셋 전환 확인
            win.load_graph(preset_segment_sweep_flow())
            self.assertIn("inst_2400_seg", win._node_items)
            self.assertIn("plot_seg", win._plot_widgets)
            self.assertTrue(win.log_path.is_file())
            self.assertIn("로그 파일:", win.log_path.read_text(encoding="utf-8"))
            app.processEvents()
        finally:
            win.close()
            app.processEvents()

    def test_voltage_segments_and_custom_modes_and_presets(self):
        pts = parse_voltage_segments("0->2:1.0, 2->-2:2.0, -2->0/3")
        # 0, 1, 2 (seg1) -> 0, -2 (seg2, dedup 2) -> -1, 0 (seg3, dedup -2)
        self.assertEqual([v for _, v in pts], [0.0, 1.0, 2.0, 0.0, -2.0, -1.0, 0.0])
        self.assertEqual(pts[0][0], 1)
        self.assertEqual(pts[-1][0], 3)

        # 커스텀 YAML 모드 저장 및 재로드
        modes_dir = self.home / "modes"
        save_custom_yaml_mode(
            modes_dir,
            driver="keithley2400",
            name="bias_5v",
            label="5V Bias (Custom)",
            base_mode="dc_bias_hold",
            param_overrides={"voltage_v": 5.0, "ilim_a": 0.002},
            hold=True,
        )
        mreg = ModeRegistry().load_all(extra_dirs=(modes_dir,))
        cm = mreg.get("keithley2400", "bias_5v")
        self.assertTrue(cm.is_custom)
        self.assertTrue(cm.hold)
        self.assertEqual(cm.resolve_params()["voltage_v"], 5.0)

        # 프리셋 라이브러리 저장/로드 (그룹 + step_order 보존)
        pdir = self.home / "presets"
        g_orig = preset_bias_cf_flow()
        PresetLibrary.save_preset("내_Bias_Cf", g_orig, pdir)
        names = [p["name"] for p in PresetLibrary.list_presets(pdir)]
        self.assertIn("내_Bias_Cf", names)
        g_loaded = PresetLibrary.load_preset("내_Bias_Cf", pdir)
        self.assertIn("grp_bias_cf", g_loaded.groups)
        self.assertEqual(g_loaded.nodes["inst_3532"].step_order, 3)

    def test_grouped_hold_workflow_and_segment_sweep_exec(self):
        dreg = DriverRegistry().load_all()
        mreg = ModeRegistry().load_all()
        store = LabStore(self.home / "lablive.db")
        limits = LimitsStore(self.home / "limits.json", defaults=dreg.limits_defaults())

        # 1) 2400 DC Bias (Hold) -> Wait -> 3532-50 C-f
        g = preset_bias_cf_flow()
        g.nodes["inst_3532"].config["params"]["points"] = 5
        g.nodes["inst_3532"].config["params"]["settle_s"] = 0.0
        eng = FlowEngine(g)
        statuses: list[tuple[str, str]] = []
        ex = WorkflowExecutor(
            g, eng, dreg, mreg, store, limits, self.home / "bench.yaml", log=lambda m: None, status_callback=lambda nid, s: statuses.append((nid, s))
        )
        rid, summary, status = ex.execute(sim=True)
        self.assertEqual(status, "completed")
        self.assertIn("inst_2400", summary["hold_active"])
        self.assertEqual(len(eng.sink_buffers["sink_origin"]), 5)
        self.assertTrue(any(nid == "inst_2400" and "HOLD ON" in s for nid, s in statuses))
        self.assertTrue(any(nid == "inst_2400" and "OFF" in s for nid, s in statuses))

        # 2) Voltage Segment Sweep 실행
        g_seg = preset_segment_sweep_flow()
        eng_seg = FlowEngine(g_seg)
        ex_seg = WorkflowExecutor(g_seg, eng_seg, dreg, mreg, store, limits, self.home / "bench.yaml", log=lambda m: None)
        rid2, summary2, status2 = ex_seg.execute(sim=True)
        self.assertEqual(status2, "completed")
        self.assertGreaterEqual(len(eng_seg.sink_buffers["sink_origin"]), 10)
        self.assertIn("seg_idx", eng_seg.sink_buffers["sink_origin"][0])
        self.assertIn("set_V", eng_seg.sink_buffers["sink_origin"][0])

    def test_build_freq_sweep_and_level_limits(self):
        # 1) step_hz ascending (endpoint included even if not exact multiple)
        asc = build_freq_sweep(100.0, 550.0, step_hz=200.0)
        self.assertEqual(asc, [100.0, 300.0, 500.0, 550.0])

        # 2) step_hz descending
        desc = build_freq_sweep(500.0, 100.0, step_hz=200.0)
        self.assertEqual(desc, [500.0, 300.0, 100.0])

        # 3) freq_segments with multiple steps + scientific notation
        seg = build_freq_sweep(100.0, 1e6, freq_segments="50->100:25, 100->500:200")
        self.assertEqual(seg, [50.0, 75.0, 100.0, 300.0, 500.0])
        sci = build_freq_sweep(100.0, 1e6, freq_segments="1e3->5e3:2e3")
        self.assertEqual(sci, [1000.0, 3000.0, 5000.0])

        # 4) Out-of-range rejection (< 42 Hz or > 5 MHz)
        with self.assertRaises(ValueError):
            build_freq_sweep(10.0, 100.0, step_hz=30.0)
        with self.assertRaises(ValueError):
            build_freq_sweep(100.0, 6e6, freq_segments="100->6e6/5")

        # 5) Hioki 3532-50 >1 MHz level limits (CV/V <= 1.0 V, CC <= 20 mA)
        with self.assertRaises(ValueError):
            validate_3532_level([1e3, 2e6], "CV", 2.0, 0.01, "hioki3532")
        with self.assertRaises(ValueError):
            validate_3532_level([1e3, 2e6], "CC", 0.5, 0.05, "hioki3532")
        checks_cv = validate_3532_level([1e3, 5e5], "CV", 2.0, 0.01, "hioki3532")
        self.assertEqual(checks_cv[0].param, "voltage_V")
        checks_cc = validate_3532_level([1e3, 2e6], "CC", 0.5, 0.015, "hioki3532")
        self.assertEqual(checks_cc[0].param, "current_A")

    def test_cf_sweep_recipe_with_step_cv_and_dc_bias_sim(self):
        dreg = DriverRegistry().load_all()
        rreg = RecipeRegistry().load_all()
        store = LabStore(self.home / "lablive.db")
        limits = LimitsStore(self.home / "limits.json", defaults=dreg.limits_defaults())
        runner = RecipeRunner(dreg, store, limits, self.home / "bench.yaml", log=lambda m: None)
        recipe = rreg.create("cf_sweep")
        rid, summary, status = runner.execute(
            recipe,
            {
                "f_start": 100.0,
                "f_stop": 500.0,
                "step_hz": 200.0,
                "level_mode": "CV",
                "level_v": 0.5,
                "dc_bias_v": "2.0",
                "dc_settle_s": 0.01,
                "settle_s": 0.0,
            },
            sim=True,
        )
        self.assertEqual(status, "completed")
        self.assertEqual(summary["points"], 3)
        self.assertEqual(summary["level_mode"], "CV")
        self.assertAlmostEqual(summary["dc_bias_v"], 2.0)
        self.assertIn("dc_bias_V", summary["items"])
        series = store.get_series(rid)
        self.assertEqual(len(series), 1)
        self.assertIn("dc_bias_V", series[0]["columns"])
        self.assertEqual(len(series[0]["rows"]), 3)
        # Verify SMU was safely turned off after sweep by checking via new BusManager? Wait: sim state is per BusManager;
        # verify recipe source invokes safe_off and test with spy via ModeRegistry + direct recipe run below.
        from lablive.core.bus import BusManager as _BM
        from lablive.core.bench import resolve_devices as _rd
        from lablive.core.recipe import RunContext as _RC

        bm = _BM()
        try:
            devs = _rd(
                required_roles=recipe.required_roles,
                optional_roles=recipe.optional_roles,
                registry=dreg,
                bus_manager=bm,
                bench_path=self.home / "bench.yaml",
                sim=True,
            )
            params = recipe.resolve_params(
                {
                    "f_start": 100.0,
                    "f_stop": 300.0,
                    "step_hz": 100.0,
                    "level_mode": "CV",
                    "level_v": 0.5,
                    "dc_bias_v": "2.0",
                    "dc_settle_s": 0.0,
                    "settle_s": 0.0,
                }
            )
            ctx = _RC(run_id="direct_dc_check", recipe=recipe, devices=devs, params=params, store=store, registry=dreg, sim=True, log=lambda m: None)
            store.create_run("direct_dc_check", "cf_sweep", "", "", params, {}, [])
            recipe.run(ctx)
            self.assertFalse(devs["smu"].output_is_on())
        finally:
            bm.close_all()

    def test_cf_sweep_mode_freq_segments_and_cc_sim(self):
        dreg = DriverRegistry().load_all()
        mreg = ModeRegistry().load_all()
        store = LabStore(self.home / "lablive.db")
        limits = LimitsStore(self.home / "limits.json", defaults=dreg.limits_defaults())
        # Verify Studio presets expose the new cf_sweep params
        g_cf = default_cf_flow()
        self.assertIn("step_hz", g_cf.nodes["src_cf"].config["params"])
        self.assertIn("freq_segments", g_cf.nodes["src_cf"].config["params"])
        self.assertIn("level_mode", g_cf.nodes["src_cf"].config["params"])
        self.assertIn("level_i", g_cf.nodes["src_cf"].config["params"])

        gb = preset_bias_cf_flow()
        gb.nodes["inst_3532"].config["params"].update(
            {
                "freq_segments": "50->100:25, 100->500:200",
                "level_mode": "CC",
                "level_i": 0.005,
                "settle_s": 0.0,
            }
        )
        eng = FlowEngine(gb)
        ex = WorkflowExecutor(gb, eng, dreg, mreg, store, limits, self.home / "bench.yaml", log=lambda m: None)
        rid, summary, status = ex.execute(sim=True)
        self.assertEqual(status, "completed")
        self.assertEqual(len(eng.sink_buffers["sink_origin"]), 5)
        freqs = [r["freq_Hz"] for r in eng.sink_buffers["sink_origin"]]
        self.assertEqual(freqs, [50.0, 75.0, 100.0, 300.0, 500.0])

    def test_elapsed_timing_and_port_scoped_fan_out(self):
        import time

        from lablive.core.flow import FlowNode

        g = FlowGraph("timing_and_ports")
        g.add_node(FlowNode("k2400", "instrument", "Keithley 2400", 0, 0, outputs=["record", "set_I_A", "meas_V", "meas_I_A", "trip"]))
        g.add_node(FlowNode("plot_v", "plot", "Vsrc", 200, 0, config={"mode": "2d", "x_key": "elapsed_s", "y_key": "meas_V"}, inputs=["in"]))
        g.add_node(FlowNode("plot_i", "plot", "Isrc", 200, 100, config={"mode": "2d", "x_key": "elapsed_s", "y_key": "meas_I_A"}, inputs=["in"]))
        g.add_node(FlowNode("plot_dual", "plot", "Dual", 200, 200, config={"mode": "2d", "x_key": "freq_Hz", "y_key": "Cp"}, inputs=["in"]))
        g.add_node(FlowNode("lcr", "instrument", "Hioki 3532-50", 0, 200, outputs=["record", "freq_Hz", "Z", "Cp", "D"]))
        g.add_node(FlowNode("math_z", "math", "Math", 120, 300, config={"expr": "ReZ = Z"}, inputs=["in"], outputs=["record", "ReZ"]))
        g.add_node(FlowNode("plot_m", "plot", "AfterMath", 280, 300, config={"mode": "2d", "x_key": "freq_Hz", "y_key": "ReZ"}, inputs=["in"]))

        g.add_edge("k2400", "meas_V", "plot_v", "in")
        g.add_edge("k2400", "meas_I_A", "plot_i", "in")
        g.add_edge("lcr", "freq_Hz", "plot_dual", "in")
        g.add_edge("lcr", "Cp", "plot_dual", "in")
        g.add_edge("lcr", "record", "math_z", "in")
        g.add_edge("math_z", "record", "plot_m", "in")

        self.assertEqual(g.available_input_keys("plot_v"), ["meas_V", "elapsed_s", "node_elapsed_s", "step_elapsed_s"])
        self.assertEqual(g.available_input_keys("plot_i"), ["meas_I_A", "elapsed_s", "node_elapsed_s", "step_elapsed_s"])
        self.assertEqual(g.available_input_keys("plot_dual"), ["freq_Hz", "Cp", "elapsed_s", "node_elapsed_s", "step_elapsed_s"])
        self.assertEqual(
            g.available_input_keys("plot_m"),
            ["freq_Hz", "Z", "Cp", "D", "ReZ", "elapsed_s", "node_elapsed_s", "step_elapsed_s"],
        )

        received: dict[str, list[dict]] = {}
        eng = FlowEngine(g, plot_callback=lambda nid, d: received.setdefault(nid, []).append(d))
        eng.start_run_clock()
        time.sleep(0.02)
        eng.mark_node_start("k2400")
        eng.push_source("k2400", {"set_I_A": 0.2, "meas_V": 6.2, "meas_I_A": 0.2, "trip": 0})
        time.sleep(0.02)
        eng.mark_node_start("k2400")
        eng.push_source("k2400", {"set_I_A": 0.2, "meas_V": 6.3, "meas_I_A": 0.2, "trip": 0})

        pv_first, pv_second = received["plot_v"][0], received["plot_v"][1]
        self.assertEqual(pv_first["meas_V"], 6.2)
        self.assertIn("elapsed_s", pv_first)
        self.assertIn("joined_at_s", pv_first)
        self.assertIn("node_elapsed_s", pv_first)
        self.assertIn("step_elapsed_s", pv_first)
        self.assertAlmostEqual(pv_second["joined_at_s"], pv_first["joined_at_s"], places=6)
        self.assertAlmostEqual(pv_second["node_elapsed_s"], pv_second["elapsed_s"] - pv_second["joined_at_s"], places=5)
        self.assertNotIn("meas_I_A", pv_first)
        self.assertNotIn("trip", pv_first)
        # mark_node_start resets step_elapsed_s while elapsed_s keeps increasing
        self.assertGreater(pv_second["elapsed_s"], pv_first["elapsed_s"])
        self.assertLess(pv_second["step_elapsed_s"], pv_first["elapsed_s"])

        # Dual scalar wiring delivers both keys in a single record
        eng.push_source("lcr", {"freq_Hz": 1000.0, "Z": 500.0, "Cp": 4.7e-9, "D": 0.02})
        self.assertEqual(len(received["plot_dual"]), 1)
        pd_rec = received["plot_dual"][0]
        self.assertEqual(pd_rec["freq_Hz"], 1000.0)
        self.assertEqual(pd_rec["Cp"], 4.7e-9)
        self.assertNotIn("Z", pd_rec)
        self.assertNotIn("D", pd_rec)

    def test_studio_connect_ports_filters_axis_keys(self):
        try:
            from PySide6.QtWidgets import QApplication
            from lablive.core.flow import FlowNode
            from lablive.core.studio import StudioWindow
        except ImportError as e:
            self.skipTest(f"PySide6/pyqtgraph 없음: {e}")

        app = QApplication.instance() or QApplication([])
        win = StudioWindow(home=str(self.home), sim=True)
        try:
            g = FlowGraph("studio_port_filter")
            g.add_node(
                FlowNode(
                    "k2400",
                    "instrument",
                    "Keithley 2400",
                    40,
                    40,
                    config={"driver": "keithley2400", "mode": "cc_hold", "params": {}},
                    outputs=["record", "set_I_A", "meas_V", "meas_I_A", "trip"],
                )
            )
            g.add_node(FlowNode("plot_v", "plot", "Vsrc", 340, 40, config={"mode": "2d", "x_key": "freq_Hz", "y_key": "Z"}, inputs=["in"]))
            win.load_graph(g)
            win._on_node_selected("plot_v")
            win.connect_ports("k2400", "meas_V", "plot_v", "in")
            self.assertEqual(g.nodes["plot_v"].config["x_key"], "elapsed_s")
            self.assertEqual(g.nodes["plot_v"].config["y_key"], "meas_V")
            self.assertEqual(win._available_keys("plot_v"), ["meas_V", "elapsed_s", "node_elapsed_s", "step_elapsed_s"])
            app.processEvents()

            # Right-click drag panning on FlowCanvas
            from PySide6.QtCore import QEvent, QPointF, Qt
            from PySide6.QtGui import QMouseEvent

            win.resize(1200, 800)
            app.processEvents()
            h0 = win.canvas.horizontalScrollBar().value()
            v0 = win.canvas.verticalScrollBar().value()
            p_start = QPointF(200, 200)
            p_end = QPointF(140, 250)  # delta = (-60, +50) -> scrollbars shift (+60, -50)
            win.canvas.mousePressEvent(
                QMouseEvent(QEvent.Type.MouseButtonPress, p_start, p_start, Qt.MouseButton.RightButton, Qt.MouseButton.RightButton, Qt.KeyboardModifier.NoModifier)
            )
            self.assertTrue(win.canvas._panning)
            win.canvas.mouseMoveEvent(
                QMouseEvent(QEvent.Type.MouseMove, p_end, p_end, Qt.MouseButton.NoButton, Qt.MouseButton.RightButton, Qt.KeyboardModifier.NoModifier)
            )
            win.canvas.mouseReleaseEvent(
                QMouseEvent(QEvent.Type.MouseButtonRelease, p_end, p_end, Qt.MouseButton.RightButton, Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier)
            )
            self.assertFalse(win.canvas._panning)
            self.assertEqual(win.canvas.horizontalScrollBar().value(), h0 + 60)
            self.assertEqual(win.canvas.verticalScrollBar().value(), v0 - 50)

            # Output toggle UI & keep-alive checkbox smoke test
            self.assertIn("keithley2400", win._toolbar_toggles)
            self.assertTrue(hasattr(win, "chk_keep_alive"))
            win._sync_toggle_ui("keithley2400", True)
            self.assertTrue(win._toolbar_toggles["keithley2400"].isChecked())
            self.assertIn("ON", win._toolbar_toggles["keithley2400"].text())
            win._sync_toggle_ui("keithley2400", False)
            self.assertFalse(win._toolbar_toggles["keithley2400"].isChecked())
            self.assertIn("OFF", win._toolbar_toggles["keithley2400"].text())
        finally:
            win.close()
            app.processEvents()

    def test_k2400_power_limit_and_live_output_toggle(self):
        import threading
        import time

        from lablive.core.flow import FlowNode
        from lablive.core.safety import SafetyCheck, SafetyGate

        dreg = DriverRegistry().load_all()
        mreg = ModeRegistry().load_all()
        store = LabStore(self.home / "lablive.db")
        limits = LimitsStore(self.home / "limits.json", defaults=dreg.limits_defaults())

        # 1) Default power_W limits: warn=21.0, hard=22.0 (12 V * 0.2 A = 2.4 W passes with zero warnings)
        pwr_lim = limits.data["drivers"]["keithley2400"]["power_W"]
        self.assertEqual(pwr_lim["warn"], 21.0)
        self.assertEqual(pwr_lim["hard"], 22.0)
        rep = SafetyGate.evaluate([SafetyCheck("keithley2400", "power_W", 12.0 * 0.2, "12V 200mA")], limits.data)
        self.assertTrue(rep.ok)

        # 2) Keep-alive polling + live ON/OFF output toggle on cc_hold
        g = FlowGraph("toggle_test")
        g.add_node(
            FlowNode(
                id="k2400",
                kind="instrument",
                title="Keithley 2400",
                x=0,
                y=0,
                step_order=1,
                config={
                    "driver": "keithley2400",
                    "mode": "cc_hold",
                    "params": {"current_a": 0.2, "compliance_v": 12.0, "settle_s": 0.0},
                },
                outputs=["record", "set_I_A", "meas_V", "meas_I_A", "trip"],
            )
        )
        g.add_node(FlowNode(id="plot_v", kind="plot", title="V", x=200, y=0, config={"mode": "2d", "x_key": "elapsed_s", "y_key": "meas_V"}, inputs=["in"]))
        g.add_edge("k2400", "record", "plot_v", "in")

        seen: list[dict] = []
        out_events: list[tuple[str, bool]] = []
        evt = threading.Event()
        result_box: dict = {}

        eng = FlowEngine(g, plot_callback=lambda _nid, rec: seen.append(rec))
        ex = WorkflowExecutor(
            g,
            eng,
            dreg,
            mreg,
            store,
            limits,
            self.home / "bench.yaml",
            log=lambda _m: None,
            output_callback=lambda drv, on: out_events.append((drv, on)),
        )

        def _wait_for(pred, timeout=3.0):
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                if pred():
                    return True
                time.sleep(0.01)
            return False

        def _run():
            try:
                result_box["res"] = ex.execute(sim=True, abort_event=evt, keep_alive_poll_s=0.02)
            except BaseException as e:  # noqa: BLE001
                result_box["err"] = e

        th = threading.Thread(target=_run, daemon=True)
        th.start()
        try:
            self.assertTrue(_wait_for(lambda: any(r.get("meas_V", 0.0) > 0 for r in seen)))
            seen.clear()
            ex.set_device_output("keithley2400", False)
            self.assertTrue(_wait_for(lambda: any(r.get("meas_V") == 0.0 for r in seen)))
            seen.clear()
            ex.set_device_output("keithley2400", True)
            self.assertTrue(_wait_for(lambda: any(r.get("meas_I_A", 0.0) > 0.19 and r.get("meas_V", 0.0) > 6.5 for r in seen)))
        finally:
            evt.set()
            th.join(timeout=5.0)

        self.assertNotIn("err", result_box)
        _rid, _summary, status = result_box["res"]
        self.assertEqual(status, "aborted")
        self.assertEqual(out_events[-1], ("keithley2400", False))

        # 3) dc_bias_hold OFF -> ON restores target voltage (2.0 V, NOT 0 V)
        gv = FlowGraph("toggle_v_test")
        gv.add_node(
            FlowNode(
                id="k2400v",
                kind="instrument",
                title="Keithley 2400",
                x=0,
                y=0,
                step_order=1,
                config={
                    "driver": "keithley2400",
                    "mode": "dc_bias_hold",
                    "params": {"voltage_v": 2.0, "ilim_a": 0.01, "settle_s": 0.0},
                },
                outputs=["record", "set_V", "meas_V", "meas_I_A", "trip"],
            )
        )
        gv.add_node(FlowNode(id="plot_dc", kind="plot", title="V", x=200, y=0, config={"mode": "2d", "x_key": "elapsed_s", "y_key": "meas_V"}, inputs=["in"]))
        gv.add_edge("k2400v", "record", "plot_dc", "in")
        seen_v: list[dict] = []
        evt_v = threading.Event()
        err_v: dict = {}
        eng_v = FlowEngine(gv, plot_callback=lambda _nid, rec: seen_v.append(rec))
        ex_v = WorkflowExecutor(gv, eng_v, dreg, mreg, store, limits, self.home / "bench.yaml", log=lambda _m: None)

        def _run_v():
            try:
                ex_v.execute(sim=True, abort_event=evt_v, keep_alive_poll_s=0.02)
            except BaseException as e:  # noqa: BLE001
                err_v["err"] = e

        th_v = threading.Thread(target=_run_v, daemon=True)
        th_v.start()
        try:
            self.assertTrue(_wait_for(lambda: any(abs(r.get("meas_V", 0.0) - 2.0) < 0.05 for r in seen_v)))
            seen_v.clear()
            ex_v.set_device_output("keithley2400", False)
            self.assertTrue(_wait_for(lambda: any(r.get("meas_V") == 0.0 for r in seen_v)))
            seen_v.clear()
            ex_v.set_device_output("keithley2400", True)
            self.assertTrue(_wait_for(lambda: any(abs(r.get("meas_V", 0.0) - 2.0) < 0.05 for r in seen_v)))
        finally:
            evt_v.set()
            th_v.join(timeout=5.0)
        self.assertNotIn("err", err_v)

    def test_newport1936_power_wavelength_advanced_and_generic_hold(self):
        import threading
        import time

        from lablive.core.flow import FlowNode

        dreg = DriverRegistry().load_all()
        mreg = ModeRegistry().load_all()
        store = LabStore(self.home / "lablive.db")
        limits = LimitsStore(self.home / "limits.json", defaults=dreg.limits_defaults())

        # 1) continuous_read with W units + wavelength + advanced filter
        g_pm = FlowGraph("pm_power_test")
        g_pm.add_node(
            FlowNode(
                id="pm",
                kind="instrument",
                title="Newport 1936-R",
                x=0,
                y=0,
                step_order=1,
                config={
                    "driver": "newport1936",
                    "mode": "continuous_read",
                    "params": {
                        "units": "W",
                        "lambda_nm": 450,
                        "samples": 3,
                        "interval_s": 0.01,
                        "filter_mode": 2,
                        "digital_filter": 250,
                    },
                },
                outputs=["record", "t_s", "reading", "power_W", "I_pd_A", "lambda_nm", "range_idx"],
            )
        )
        g_pm.add_node(FlowNode(id="sink", kind="sink", title="Sink", x=220, y=0, inputs=["in"]))
        g_pm.add_edge("pm", "record", "sink", "in")
        eng_pm = FlowEngine(g_pm)
        ex_pm = WorkflowExecutor(g_pm, eng_pm, dreg, mreg, store, limits, self.home / "bench.yaml", log=lambda _m: None)
        _rid, _sum, status = ex_pm.execute(sim=True)
        self.assertEqual(status, "completed")
        rows_w = eng_pm.sink_buffers["sink"]
        self.assertEqual(len(rows_w), 3)
        self.assertAlmostEqual(rows_w[0]["power_W"], 1.357e-3, places=6)
        self.assertEqual(rows_w[0]["lambda_nm"], 450)

        # 2) continuous_read with A units
        g_pm.nodes["pm"].config["params"]["units"] = "A"
        eng_pm.clear_buffers()
        _rid, _sum, status = ex_pm.execute(sim=True)
        self.assertEqual(status, "completed")
        self.assertAlmostEqual(eng_pm.sink_buffers["sink"][0]["I_pd_A"], 1.33e-4, places=6)

        # 3) Generic keep_alive_poll_s works for newport1936 (live_monitor) + hioki3532 (spot_monitor_hold)
        g_hold = FlowGraph("multi_hold")
        g_hold.add_node(
            FlowNode(
                id="pm_h",
                kind="instrument",
                title="Newport 1936-R",
                x=0,
                y=0,
                step_order=1,
                config={"driver": "newport1936", "mode": "live_monitor", "params": {"units": "W", "lambda_nm": 450}},
                outputs=["record", "reading", "power_W", "I_pd_A", "lambda_nm", "range_idx"],
            )
        )
        g_hold.add_node(
            FlowNode(
                id="lcr_h",
                kind="instrument",
                title="Hioki 3532-50",
                x=0,
                y=150,
                step_order=2,
                config={"driver": "hioki3532", "mode": "spot_monitor_hold", "params": {"freq_hz": 2000.0, "level_mode": "CV", "level_v": 0.5}},
                outputs=["record", "freq_Hz", "Z", "phase_deg", "Cp", "D"],
            )
        )
        g_hold.add_node(FlowNode(id="p_pm", kind="plot", title="P", x=220, y=0, config={"mode": "2d", "x_key": "elapsed_s", "y_key": "power_W"}, inputs=["in"]))
        g_hold.add_node(FlowNode(id="p_z", kind="plot", title="Z", x=220, y=150, config={"mode": "2d", "x_key": "elapsed_s", "y_key": "Z"}, inputs=["in"]))
        g_hold.add_edge("pm_h", "power_W", "p_pm", "in")
        g_hold.add_edge("lcr_h", "Z", "p_z", "in")

        seen: dict[str, list[dict]] = {}
        evt = threading.Event()
        err_box: dict = {}
        eng_h = FlowEngine(g_hold, plot_callback=lambda nid, rec: seen.setdefault(nid, []).append(rec))
        ex_h = WorkflowExecutor(g_hold, eng_h, dreg, mreg, store, limits, self.home / "bench.yaml", log=lambda _m: None)

        def _run():
            try:
                ex_h.execute(sim=True, abort_event=evt, keep_alive_poll_s=0.02)
            except BaseException as e:  # noqa: BLE001
                err_box["err"] = e

        th = threading.Thread(target=_run, daemon=True)
        th.start()
        try:
            deadline = time.monotonic() + 3.0
            while time.monotonic() < deadline:
                if len(seen.get("p_pm", [])) >= 3 and len(seen.get("p_z", [])) >= 3:
                    break
                time.sleep(0.01)
        finally:
            evt.set()
            th.join(timeout=5.0)
        self.assertNotIn("err", err_box)
        self.assertGreaterEqual(len(seen.get("p_pm", [])), 3)
        self.assertGreaterEqual(len(seen.get("p_z", [])), 3)

    def test_studio_inspector_collapsible_advanced_section(self):
        try:
            from PySide6.QtWidgets import QApplication, QPushButton
            from lablive.core.flow import FlowNode
            from lablive.core.studio import StudioWindow
        except ImportError as e:
            self.skipTest(f"PySide6/pyqtgraph 없음: {e}")

        app = QApplication.instance() or QApplication([])
        win = StudioWindow(home=str(self.home), sim=True)
        try:
            g = FlowGraph("adv_test")
            g.add_node(
                FlowNode(
                    "pm",
                    "instrument",
                    "Newport 1936-R",
                    40,
                    40,
                    config={"driver": "newport1936", "mode": "live_monitor", "params": {"units": "W", "lambda_nm": 275}},
                    outputs=["record", "reading", "power_W", "I_pd_A", "lambda_nm", "range_idx"],
                )
            )
            win.load_graph(g)
            win._on_node_selected("pm")
            app.processEvents()
            adv_btns = [b for b in win.insp_box.findChildren(QPushButton) if "고급 설정" in b.text()]
            self.assertEqual(len(adv_btns), 1)
            btn = adv_btns[0]
            self.assertFalse(btn.isChecked())
            self.assertIn("▶", btn.text())
            btn.setChecked(True)
            app.processEvents()
            self.assertIn("▼", btn.text())
        finally:
            win.close()
            app.processEvents()

    def test_nested_for_while_groups_and_hybrid_live_and_plan_preview(self):
        import threading
        import time

        from lablive.core.flow import FlowGroup, FlowNode

        dreg = DriverRegistry().load_all()
        mreg = ModeRegistry().load_all()
        store = LabStore(self.home / "lablive.db")
        limits = LimitsStore(self.home / "limits.json", defaults=dreg.limits_defaults())

        # 1) Nested For outer group (voltage_v = 1, 2) + Repeat inner group (2x)
        g = FlowGraph("nested_for_test")
        g.add_group(FlowGroup(id="outer", title="Bias Sweep", order=1, loop_mode="for", for_var="voltage_v", for_values="1, 2"))
        g.add_group(FlowGroup(id="inner", title="Inner Check", parent_group_id="outer", order=1, loop_mode="repeat", repeat=2))
        g.add_node(
            FlowNode(
                id="k2400",
                kind="instrument",
                title="Keithley 2400",
                x=0,
                y=0,
                step_order=1,
                group_id="inner",
                config={"driver": "keithley2400", "mode": "dc_bias_hold", "params": {"voltage_v": 0.5, "ilim_a": 0.01, "settle_s": 0.0}},
                outputs=["record", "set_V", "meas_V", "meas_I_A", "trip"],
            )
        )
        g.add_node(FlowNode(id="sink", kind="sink", title="Sink", x=200, y=0, inputs=["in"]))
        g.add_edge("k2400", "record", "sink", "in")

        eng = FlowEngine(g)
        ex = WorkflowExecutor(g, eng, dreg, mreg, store, limits, self.home / "bench.yaml", log=lambda _m: None)
        _rid, _sum, status = ex.execute(sim=True)
        self.assertEqual(status, "completed")
        set_vs = [r["set_V"] for r in eng.sink_buffers["sink"]]
        self.assertEqual(set_vs, [1.0, 1.0, 2.0, 2.0])

        # 2) While loop respects max_iters and condition expression
        gw = FlowGraph("while_test")
        gw.add_group(FlowGroup(id="wg", title="While Test", order=1, loop_mode="while", while_expr="iter_idx <= 2", max_iters=5))
        gw.add_node(
            FlowNode(
                id="ctrl",
                kind="control",
                title="Wait",
                x=0,
                y=0,
                step_order=1,
                group_id="wg",
                config={"driver": "control", "mode": "wait_delay", "params": {"seconds": 0.01, "label": "w"}},
                outputs=["record", "waited_s"],
            )
        )
        gw.add_node(FlowNode(id="sink", kind="sink", title="Sink", x=100, y=0, inputs=["in"]))
        gw.add_edge("ctrl", "record", "sink", "in")
        eng_w = FlowEngine(gw)
        ex_w = WorkflowExecutor(gw, eng_w, dreg, mreg, store, limits, self.home / "bench.yaml", log=lambda _m: None)
        _rid, _sum, status = ex_w.execute(sim=True)
        self.assertEqual(status, "completed")
        self.assertEqual(len(eng_w.sink_buffers["sink"]), 2)

        # 3) structure_hash ignores layout coords, changes on topology edits; describe_plan flags conflicts
        gh = FlowGraph("hybrid_conflict")
        gh.add_node(
            FlowNode(
                id="free_k",
                kind="instrument",
                title="Free 2400",
                x=10,
                y=10,
                step_order=1,
                config={"driver": "keithley2400", "mode": "dc_bias_hold", "params": {"voltage_v": 1.0, "ilim_a": 0.01, "settle_s": 0.0}},
                outputs=["record", "set_V", "meas_V", "meas_I_A", "trip"],
            )
        )
        gh.add_node(
            FlowNode(
                id="free_pm",
                kind="instrument",
                title="Free 1936",
                x=10,
                y=150,
                step_order=1,
                config={"driver": "newport1936", "mode": "live_monitor", "params": {"units": "W", "lambda_nm": 275}},
                outputs=["record", "reading", "power_W", "I_pd_A", "lambda_nm", "range_idx"],
            )
        )
        gh.add_group(FlowGroup(id="seq", title="C-f Seq", order=1, loop_mode="repeat", repeat=1))
        gh.add_node(
            FlowNode(
                id="grp_lcr",
                kind="instrument",
                title="Group 3532",
                x=300,
                y=10,
                step_order=1,
                group_id="seq",
                config={"driver": "hioki3532", "mode": "cf_sweep", "params": {"f_start": 100.0, "f_stop": 500.0, "step_hz": 200.0, "settle_s": 0.0}},
                outputs=["record", "freq_Hz", "Z"],
            )
        )
        h1 = gh.structure_hash()
        gh.nodes["free_k"].x = 999.0
        self.assertEqual(h1, gh.structure_hash())
        gh.nodes["free_k"].step_order = 2
        self.assertNotEqual(h1, gh.structure_hash())

        plan_info = gh.describe_plan(mreg, hybrid_live=True, driver_registry=dreg)
        self.assertEqual(plan_info["free_live"], ["free_pm", "free_k"])
        self.assertTrue(any("GPIB" in w for w in plan_info["warnings"]))

        # 4) hybrid_live keeps free nodes alive after group finishes + update_node_params works live
        gh.add_node(FlowNode(id="sink_k", kind="sink", title="SinkK", x=500, y=10, inputs=["in"]))
        gh.add_node(FlowNode(id="sink_pm", kind="sink", title="SinkPM", x=500, y=150, inputs=["in"]))
        gh.add_edge("free_k", "record", "sink_k", "in")
        gh.add_edge("free_pm", "record", "sink_pm", "in")

        eng_h = FlowEngine(gh)
        ex_h = WorkflowExecutor(gh, eng_h, dreg, mreg, store, limits, self.home / "bench.yaml", log=lambda _m: None)
        evt = threading.Event()
        err_box: dict = {}

        def _run_h():
            try:
                rid, _, _ = ex_h.execute(sim=True, abort_event=evt, keep_alive_poll_s=0.02,
                                         hybrid_live=True, expected_plan=plan_info["execution_plan"])
                err_box["rid"] = rid
            except BaseException as e:  # noqa: BLE001
                err_box["err"] = e

        th = threading.Thread(target=_run_h, daemon=True)
        th.start()
        try:
            deadline = time.monotonic() + 3.0
            while time.monotonic() < deadline:
                if len(eng_h.sink_buffers.get("sink_pm", [])) >= 3 and len(eng_h.sink_buffers.get("sink_k", [])) >= 2:
                    break
                time.sleep(0.01)
            ok, msg = ex_h.update_node_params("free_k", {"voltage_v": 3.0, "ilim_a": 0.01, "settle_s": 0.0})
            self.assertTrue(ok, msg)
            deadline = time.monotonic() + 3.0
            while time.monotonic() < deadline:
                if any(r.get("set_V") == 3.0 for r in eng_h.sink_buffers.get("sink_k", [])):
                    break
                time.sleep(0.01)
            self.assertTrue(any(r.get("set_V") == 3.0 for r in eng_h.sink_buffers.get("sink_k", [])))
        finally:
            evt.set()
            th.join(timeout=5.0)
        self.assertNotIn("err", err_box)

        # 5) PlanPreviewDialog smoke test
        saved = store.get_run(err_box["rid"])
        update, = saved["summary"]["live_updates"]
        self.assertEqual(update["node_id"], "free_k")
        self.assertEqual(update["params"]["voltage_v"], 3.0)
        self.assertEqual(saved["params"]["execution_plan"], plan_info["execution_plan"])
        self.assertEqual(saved["summary"]["started_batches"], [["free_pm"], ["free_k"], ["grp_lcr"]])
        try:
            from PySide6.QtWidgets import QApplication
            from lablive.core.studio import PlanPreviewDialog

            app = QApplication.instance() or QApplication([])
            dlg = PlanPreviewDialog(None, gh, mreg, driver_registry=dreg)
            self.assertEqual(dlg.execution_plan, saved["params"]["execution_plan"])
            self.assertTrue(dlg.warn_lbl.isVisible() or bool(plan_info["warnings"]))
            self.assertIn("GPIB", dlg.warn_lbl.text())
            self.assertFalse(dlg.chk_skip.isChecked())
            dlg.close()
            app.processEvents()
        except ImportError:
            pass

    def test_preview_refreshes_after_group_and_node_order_changes(self):
        from lablive.core.flow import FlowGroup, FlowNode
        try:
            from PySide6.QtWidgets import QApplication
            from lablive.core.studio import PlanPreviewDialog
        except ImportError as exc:
            self.skipTest(str(exc))
        app = QApplication.instance() or QApplication([])
        graph = FlowGraph("order")
        graph.add_group(FlowGroup("parent", "Parent"))
        child = graph.add_group(FlowGroup("child", "Child", order=2, parent_group_id="parent"))
        graph.add_node(FlowNode("first", "control", "First", group_id="parent"))
        last = graph.add_node(FlowNode("last", "control", "Last", group_id="parent", step_order=3))
        graph.add_node(FlowNode("middle", "control", "Middle", group_id="child"))
        dlg = PlanPreviewDialog(None, graph, ModeRegistry().load_all())

        def check_order(expected):
            items = dlg.execution_plan["blocks"][0]["items"]
            self.assertEqual([i["group"] if "group" in i else i["nodes"][0] for i in items], expected)
            lines = dlg.plan_txt.toPlainText()
            self.assertEqual(sorted(expected, key=lambda key: lines.index(key.title())), expected)

        try:
            check_order(["first", "child", "last"])
            dlg._on_group_order(child, 4)
            check_order(["first", "last", "child"])
            dlg._on_node_order(last, 5)
            check_order(["first", "child", "last"])
            self.assertEqual(dlg.execution_plan["blocks"][0]["items"][-1]["step"], 5)
        finally:
            dlg.close()
            app.processEvents()

    def test_studio_plot_apply_independent_and_preserves_history(self):
        try:
            from PySide6.QtWidgets import QApplication
            from lablive.core.flow import FlowNode
            from lablive.core.studio import StudioWindow
        except ImportError as e:
            self.skipTest(f"PySide6/pyqtgraph 없음: {e}")

        app = QApplication.instance() or QApplication([])
        win = StudioWindow(home=str(self.home), sim=True)
        try:
            g = FlowGraph("indep_plots")
            g.add_node(
                FlowNode(
                    "k2400",
                    "instrument",
                    "Keithley 2400",
                    0,
                    0,
                    config={"driver": "keithley2400", "mode": "cc_hold", "params": {}},
                    outputs=["record", "meas_V", "meas_I_A"],
                )
            )
            g.add_node(FlowNode("plot_a", "plot", "Plot A", 250, 0, config={"mode": "2d", "x_key": "elapsed_s", "y_key": "meas_V"}, inputs=["in"]))
            g.add_node(FlowNode("plot_b", "plot", "Plot B", 250, 160, config={"mode": "2d", "x_key": "elapsed_s", "y_key": "meas_I_A"}, inputs=["in"]))
            g.add_edge("k2400", "record", "plot_a", "in")
            g.add_edge("k2400", "record", "plot_b", "in")
            win.load_graph(g)

            for i in range(3):
                win.engine.push_source(
                    "k2400",
                    {
                        "elapsed_s": float(i + 1),
                        "node_elapsed_s": float(i) * 0.5,
                        "meas_V": 6.0 + i * 0.1,
                        "meas_I_A": 0.1 * (i + 1),
                    },
                )
            win._flush_queues()

            pb_ref = win._plot_widgets["plot_b"]
            pb_x_before = list(pb_ref._x_data)
            self.assertEqual(pb_x_before, [1.0, 2.0, 3.0])

            # Change plot_a X-axis to node_elapsed_s and rebuild scene
            g.nodes["plot_a"].config["x_key"] = "node_elapsed_s"
            win.rebuild_scene()
            app.processEvents()

            # plot_b widget is reused and untouched
            self.assertIs(win._plot_widgets["plot_b"], pb_ref)
            self.assertEqual(win._plot_widgets["plot_b"]._x_data, pb_x_before)
            # plot_a re-projected its existing records onto node_elapsed_s
            self.assertEqual(win._plot_widgets["plot_a"]._x_data, [0.0, 0.5, 1.0])
            self.assertEqual(len(win._plot_widgets["plot_a"]._y_data), 3)
        finally:
            win.close()
            app.processEvents()

    def test_k2400_manual_off_during_setup_blocks_late_hold_on(self):
        from unittest.mock import patch
        from lablive.core.flow import FlowNode

        drivers = DriverRegistry().load_all()
        modes = ModeRegistry().load_all()
        store = LabStore(self.home / "lablive.db")
        limits = LimitsStore(self.home / "limits.json", defaults=drivers.limits_defaults())
        for mode_name, setter in (("dc_bias_hold", "set_voltage"), ("cc_hold", "set_current")):
            with self.subTest(mode=mode_name):
                graph = FlowGraph()
                graph.add_node(FlowNode("bias", "instrument", "Bias",
                                        config={"driver": "keithley2400", "mode": mode_name}))
                ex = WorkflowExecutor(graph, FlowEngine(graph), drivers, modes, store, limits,
                                      self.home / "bench.yaml", log=lambda _: None)
                mode = modes.get("keithley2400", mode_name)
                run = mode.run
                commands = []

                def interrupt_setup(ctx):
                    set_level = getattr(ctx.driver, setter)

                    def set_then_stop(value):
                        result = set_level(value)
                        ex.set_device_output("keithley2400", False)
                        return result

                    with patch.object(ctx.driver, setter, side_effect=set_then_stop), \
                            patch.object(ctx.driver, "output", side_effect=commands.append):
                        return run(ctx)

                with patch.object(mode, "run", side_effect=interrupt_setup):
                    with self.assertRaisesRegex(RuntimeError, "수동 OFF로 Hold 출력 시작 차단"):
                        ex.execute(sim=True)
                self.assertNotIn(True, commands)

    def test_dual_keithley2400_independent_addresses_and_toggles(self):
        import threading
        import time

        from lablive.core.flow import FlowNode

        dreg = DriverRegistry().load_all()
        mreg = ModeRegistry().load_all()
        store = LabStore(self.home / "lablive.db")
        limits = LimitsStore(self.home / "limits.json", defaults=dreg.limits_defaults())

        # 1) Two Keithley 2400s at GPIB0::23::INSTR (V=2.0) and GPIB0::24::INSTR (I=0.2 A)
        g = FlowGraph("dual_2400")
        g.add_node(
            FlowNode(
                id="k23",
                kind="instrument",
                title="2400 #23",
                x=0,
                y=0,
                step_order=1,
                config={
                    "driver": "keithley2400",
                    "address": "GPIB0::23::INSTR",
                    "mode": "dc_bias_hold",
                    "params": {"voltage_v": 2.0, "ilim_a": 0.01, "settle_s": 0.0},
                },
                outputs=["record", "set_V", "meas_V", "meas_I_A", "trip"],
            )
        )
        g.add_node(
            FlowNode(
                id="k24",
                kind="instrument",
                title="2400 #24",
                x=0,
                y=150,
                step_order=1,
                config={
                    "driver": "keithley2400",
                    "address": "GPIB0::24::INSTR",
                    "mode": "cc_hold",
                    "params": {"current_a": 0.2, "compliance_v": 12.0, "settle_s": 0.0},
                },
                outputs=["record", "set_I_A", "meas_V", "meas_I_A", "trip"],
            )
        )
        g.add_node(FlowNode(id="sink23", kind="sink", title="S23", x=250, y=0, inputs=["in"]))
        g.add_node(FlowNode(id="sink24", kind="sink", title="S24", x=250, y=150, inputs=["in"]))
        g.add_edge("k23", "record", "sink23", "in")
        g.add_edge("k24", "record", "sink24", "in")

        eng = FlowEngine(g)
        key23 = "keithley2400@GPIB0::23::INSTR"
        events = []
        ex = WorkflowExecutor(g, eng, dreg, mreg, store, limits, self.home / "bench.yaml", log=lambda _m: None,
                              output_callback=lambda key, on: events.append((key, on)))
        emitted, resume = threading.Event(), threading.Event()
        bias = mreg.get("keithley2400", "dc_bias_hold")
        original_run = bias.run

        def pause_before_registration(ctx):
            result = original_run(ctx)
            emitted.set()
            if not resume.wait(5):
                raise TimeoutError("Hold registration barrier")
            return result

        bias.run = pause_before_registration
        evt = threading.Event()
        err_box: dict = {}

        def _wait_for(pred, timeout=3.0):
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                if pred():
                    return True
                time.sleep(0.01)
            return False

        def _run():
            try:
                ex.execute(sim=True, abort_event=evt, keep_alive_poll_s=0.02, hybrid_live=True)
            except BaseException as e:  # noqa: BLE001
                err_box["err"] = e

        th = threading.Thread(target=_run, daemon=True)
        th.start()
        try:
            self.assertTrue(emitted.wait(3))
            self.assertAlmostEqual(eng.sink_rows("sink23")[0]["meas_V"], 2.0, delta=0.05)
            self.assertTrue(_wait_for(lambda: eng.sink_count("sink24") > 0))

            # Finish OFF after the first row but before the worker registers its Hold.
            ex.set_device_output(key23, False)
            self.assertIn((key23, False), events)
            resume.set()
            self.assertTrue(_wait_for(lambda: eng.sink_count("sink23") >= 2 and eng.sink_count("sink24") >= 2))
            self.assertNotIn((key23, True), events)
            self.assertTrue(all(r["meas_V"] == 0 and r["out_on"] == 0 for r in eng.sink_rows("sink23")[1:]))
            self.assertTrue(any(r["meas_I_A"] > 0.19 and r["meas_V"] > 6.5 for r in eng.sink_rows("sink24")[1:]))

            # Toggle GPIB0::23 back ON -> restores 2.0 V
            before = eng.sink_count("sink23")
            self.assertTrue(ex.set_device_output(key23, True))
            self.assertTrue(_wait_for(lambda: any(r["out_on"] == 1 and abs(r["meas_V"] - 2.0) < 0.05
                                                  for r in eng.sink_rows("sink23")[before:])))
        finally:
            resume.set()
            evt.set()
            th.join(timeout=5.0)
            bias.run = original_run
        self.assertNotIn("err", err_box)

        # 2) Studio creates two independent toolbar toggle buttons
        try:
            from PySide6.QtWidgets import QApplication
            from lablive.core.studio import StudioWindow

            app = QApplication.instance() or QApplication([])
            win = StudioWindow(home=str(self.home), sim=True)
            try:
                win.load_graph(g)
                self.assertIn("keithley2400@GPIB0::23::INSTR", win._toolbar_toggles)
                self.assertIn("keithley2400@GPIB0::24::INSTR", win._toolbar_toggles)
                self.assertIn("GPIB0::23", win._toolbar_toggles["keithley2400@GPIB0::23::INSTR"].text())
                self.assertIn("GPIB0::24", win._toolbar_toggles["keithley2400@GPIB0::24::INSTR"].text())
                app.processEvents()
            finally:
                win.close()
                app.processEvents()
        except ImportError:
            pass

        # 3) bench scan --save assigns smu and smu2 without overwriting
        from unittest.mock import patch
        from lablive.core.bench import load_bench

        fake_hits = [
            {"address": "GPIB0::23::INSTR", "transport": "gpib", "driver": "keithley2400", "roles": ["source_meter"], "idn": "2400 #23"},
            {"address": "GPIB0::24::INSTR", "transport": "gpib", "driver": "keithley2400", "roles": ["source_meter"], "idn": "2400 #24"},
        ]
        with patch("lablive.cli.platform.scan_all_buses", return_value=fake_hits):
            rc = cli_platform.main(["--home", str(self.home), "bench", "scan", "--save"])
        self.assertEqual(rc, 0)
        saved = load_bench(self.home / "bench.yaml")["devices"]
        self.assertEqual(saved["smu"]["address"], "GPIB0::23::INSTR")
        self.assertEqual(saved["smu2"]["address"], "GPIB0::24::INSTR")

    def test_studio_canvas_reset_view_and_zoom_bounds(self):
        try:
            from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
            from PySide6.QtGui import QKeyEvent, QWheelEvent
            from PySide6.QtWidgets import QApplication
            from lablive.core.studio import FlowCanvas, StudioWindow
        except ImportError as e:
            self.skipTest(f"PySide6/pyqtgraph 없음: {e}")

        app = QApplication.instance() or QApplication([])
        win = StudioWindow(home=str(self.home), sim=True)
        try:
            win.show()
            app.processEvents()

            canvas = win.canvas
            vp = canvas.viewport().rect()
            init_center = canvas.mapToScene(vp.center())
            self.assertAlmostEqual(canvas.current_zoom(), 1.0, places=4)
            self.assertIn("100%", canvas.btn_reset_view.text())
            self.assertTrue(canvas.btn_reset_view.isVisible())
            self.assertLessEqual(canvas.btn_reset_view.geometry().right(), vp.right())
            self.assertLessEqual(canvas.btn_reset_view.geometry().bottom(), vp.bottom())

            def _wheel(dy: int) -> None:
                ev = QWheelEvent(
                    QPointF(vp.center()),
                    QPointF(vp.center()),
                    QPoint(0, 0),
                    QPoint(0, dy),
                    Qt.MouseButton.NoButton,
                    Qt.KeyboardModifier.NoModifier,
                    Qt.ScrollPhase.NoScrollPhase,
                    False,
                )
                canvas.wheelEvent(ev)

            # Excessive zoom-out is clamped to MIN_ZOOM and panning away can be reset via button
            for _ in range(30):
                _wheel(-120)
            self.assertAlmostEqual(canvas.current_zoom(), FlowCanvas.MIN_ZOOM, places=4)
            self.assertIn("20%", canvas.btn_reset_view.text())

            canvas.centerOn(-3000, -3000)
            app.processEvents()
            far_center = canvas.mapToScene(vp.center())
            self.assertGreater(abs(far_center.x() - init_center.x()), 1000.0)

            canvas.btn_reset_view.click()
            app.processEvents()
            reset_center = canvas.mapToScene(vp.center())
            self.assertAlmostEqual(canvas.current_zoom(), 1.0, places=4)
            self.assertIn("100%", canvas.btn_reset_view.text())
            self.assertAlmostEqual(reset_center.x(), init_center.x(), delta=2.0)
            self.assertAlmostEqual(reset_center.y(), init_center.y(), delta=2.0)

            # Excessive zoom-in is clamped to MAX_ZOOM and Ctrl+0 resets view
            for _ in range(30):
                _wheel(120)
            self.assertAlmostEqual(canvas.current_zoom(), FlowCanvas.MAX_ZOOM, places=4)
            self.assertIn("300%", canvas.btn_reset_view.text())
            canvas.keyPressEvent(QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_0, Qt.KeyboardModifier.ControlModifier))
            app.processEvents()
            self.assertAlmostEqual(canvas.current_zoom(), 1.0, places=4)

            # Loading another preset resets zoom and records that preset's initial position
            _wheel(-120)
            self.assertLess(canvas.current_zoom(), 1.0)
            win.load_graph(preset_segment_sweep_flow())
            app.processEvents()
            seg_init = canvas.mapToScene(vp.center())
            self.assertAlmostEqual(canvas.current_zoom(), 1.0, places=4)

            _wheel(-120)
            canvas.centerOn(2500, 2500)
            app.processEvents()
            canvas.keyPressEvent(QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Home, Qt.KeyboardModifier.NoModifier))
            app.processEvents()
            seg_reset = canvas.mapToScene(vp.center())
            self.assertAlmostEqual(canvas.current_zoom(), 1.0, places=4)
            self.assertAlmostEqual(seg_reset.x(), seg_init.x(), delta=2.0)
            self.assertAlmostEqual(seg_reset.y(), seg_init.y(), delta=2.0)
        finally:
            win.close()
            app.processEvents()


if __name__ == "__main__":
    unittest.main()
