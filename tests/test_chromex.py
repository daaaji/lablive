import json
import math
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from lablive import config
from lablive.cli.platform import main
from lablive.core.bus import BusManager, SimBusTransport
from lablive.core.driver import DriverRegistry
from lablive.core.flow import FlowEngine, PresetLibrary, WorkflowExecutor, preset_spectral_responsivity_flow
from lablive.core.safety import LimitsStore
from lablive.core.modes import ModeContext, ModeRegistry
from lablive.core.recipe import RecipeRegistry, RecipeRunner
from lablive.core.store import LabStore
from lablive.drivers.chromex250is import (
    BLOCKED_PERSISTENT_CMDS,
    clean_prompt_response,
    parse_qm_config,
    wavelength_to_photon_energy_ev,
    wavelength_to_photon_freq_thz,
)

# Neo-Chromex-Control 실측 원문 응답 샘플
_SAMPLE_QM_RAW = """QM
 Firmware Version               :1.021
 Model Name                     :NEOCHROMEX250IS
 Design Angle                   :26.8
 Power Up Configuration         :User data
 Turret ID                      :1
 Grating 1 ID                   :600
 Grating 1 Blaze Wavelength     :300
 Grating 1 Default Wavelength   :0.00
 Grating 1 Maximum Wavelength   :3220.00
 Grating 1 Default Scan Speed   :10
 Grating 1 Maximum Scan Speed   :2000
 Grating 2 ID                   :1200
 Grating 2 Blaze Wavelength     :500
 Grating 2 Default Wavelength   :0.00
 Grating 2 Maximum Wavelength   :1610.00
 Grating 2 Default Scan Speed   :10
 Grating 2 Maximum Scan Speed   :1000
 Grating 3 ID                   :1200
 Grating 3 Blaze Wavelength     :750
 Grating 3 Default Wavelength   :0.00
 Grating 3 Maximum Wavelength   :1610.00
 Grating 3 Default Scan Speed   :10
 Grating 3 Maximum Scan Speed   :1000
 Current Grating                :3
 Default Grating                :3
 Current Wavelength             :0.00
 Current Scan Speed             :10
 Current Entrance Slit Width    :20
 Default Entrance Slit Width    :20
 Current Exit Slit Width        :20
 Default Exit Slit Width        :20
 Exit Mirror Position           :Front
>
"""


class TestChromex250is(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.addCleanup(config.set_home, config._home)
        self.reg = DriverRegistry().load_all()
        self.bm = BusManager()
        self.addCleanup(self.bm.close_all)

    def test_parse_real_qm_qw_qs_qe_qx_responses(self):
        cleaned = clean_prompt_response("QM", _SAMPLE_QM_RAW)
        cfg = parse_qm_config(cleaned)
        self.assertEqual(cfg["Model Name"], "NEOCHROMEX250IS")
        self.assertEqual(cfg["Firmware Version"], "1.021")
        self.assertEqual(cfg["Current Grating"], "3")
        self.assertEqual(cfg["Grating 1 Maximum Wavelength"], "3220.00")
        self.assertEqual(clean_prompt_response("QW", "QW\n\r   0.00nm\n\r>"), "   0.00nm")
        self.assertEqual(clean_prompt_response("QE", "QE\n\r20\n\r@\n\r>"), "20")
        self.assertEqual(clean_prompt_response("QX", "QX\n\r20\n\r@\n\r>"), "20")
        self.assertEqual(
            clean_prompt_response("QS", "QS\n\r Current Scan Speed : 10 nm/min\n\r>"),
            " Current Scan Speed : 10 nm/min",
        )

    def test_photon_conversion_helpers(self):
        self.assertAlmostEqual(wavelength_to_photon_freq_thz(500.0), 599.584916, places=4)
        self.assertAlmostEqual(wavelength_to_photon_energy_ev(500.0), 2.479684, places=4)
        self.assertTrue(math.isnan(wavelength_to_photon_freq_thz(0.0)))
        self.assertTrue(math.isnan(wavelength_to_photon_energy_ev(-10.0)))

    def test_persistent_commands_blocked(self):
        dev = self.reg.open_driver("chromex250is", "SIM-MONO", self.bm, sim=True)
        self.addCleanup(dev.close)
        for cmd in sorted(BLOCKED_PERSISTENT_CMDS):
            with self.assertRaises(ValueError):
                dev.raw_query(cmd)
            with self.assertRaises(ValueError):
                dev.raw_write(f"{cmd} 1")

    def test_limits_validation_and_safe_off_passive_no_zero_move(self):
        dev = self.reg.open_driver("chromex250is", "SIM-MONO", self.bm, sim=True)
        self.addCleanup(dev.close)
        self.assertEqual(dev.idn(), "NEO,NEOCHROMEX250IS,FW1.021")
        dev.set_wavelength(550.0)
        with self.assertRaises(ValueError):
            dev.set_wavelength(1700.0)  # G3 최대 1610 nm 초과
        dev.set_grating(1)
        dev.set_wavelength(2500.0)  # G1 최대 3220 nm 이내
        self.assertAlmostEqual(dev.wavelength(), 2500.0, places=2)

        dev.set_entrance_slit(0)
        dev.set_exit_slit(500)
        self.assertEqual(dev.entrance_slit(), 0)
        self.assertEqual(dev.exit_slit(), 500)
        with self.assertRaises(ValueError):
            dev.set_entrance_slit(5)  # 1~9 um 차단
        with self.assertRaises(ValueError):
            dev.set_exit_slit(2500)  # 2000 um 초과 차단

        with patch.object(SimBusTransport, "write") as write, patch.object(SimBusTransport, "query") as query:
            ok = dev.safe_off(reason="finish")
            write.assert_not_called()
            query.assert_not_called()
        self.assertTrue(ok)
        self.assertEqual(dev.last_safe_off_status, "passive")
        # safe_off 이후 파장이 0 nm로 바뀌지 않았는지 재확인
        self.assertAlmostEqual(dev.wavelength(), 2500.0, places=2)

    def test_verify_sim_mono_pass_and_off_rejected(self):
        args = ["--home", str(self.root), "verify", "--sim", "--device", "mono", "--out", str(self.root)]
        rc = main(args)
        self.assertTrue((self.root / "reservations.db").is_file())
        self.assertEqual(rc, 0)
        path, = self.root.glob("*/report.json")
        data = json.loads(path.read_text(encoding="utf-8"))
        dev = data["devices"][0]
        self.assertEqual((dev["alias"], dev["result"], dev["state"]), ("mono", "PASS", "N/A"))
        self.assertEqual(data["remaining_workers"], [])
        self.assertEqual(main([*args, "--off"]), 2)

    def test_modes_hold_and_sweep(self):
        modes = ModeRegistry().load_all()
        dev = self.reg.open_driver("chromex250is", "SIM-MONO", self.bm, sim=True)
        self.addCleanup(dev.close)

        emitted = []
        ctx = ModeContext(
            node_id="mono",
            driver=dev,
            params={"wavelength_nm": 600.0, "grating": 3, "entrance_slit_um": 50, "exit_slit_um": 50},
            emit=emitted.append,
            set_status=lambda _s: None,
            sim=True,
        )
        hold_mode = modes.get("chromex250is", "monochromator_hold")
        res = hold_mode.run(ctx)
        self.assertTrue(res["hold"])
        self.assertAlmostEqual(res["wavelength_nm"], 600.0, places=2)
        polled = hold_mode.poll_once(ctx, res)
        self.assertIsNotNone(polled)
        self.assertAlmostEqual(polled["wavelength_nm"], 600.0, places=2)

        emitted.clear()
        sweep_ctx = ModeContext(
            node_id="mono",
            driver=dev,
            params={
                "wl_start_nm": 400.0,
                "wl_stop_nm": 500.0,
                "wl_step_nm": 50.0,
                "grating": 0,
                "entrance_slit_um": -1,
                "exit_slit_um": -1,
                "settle_s": 0.0,
            },
            emit=emitted.append,
            set_status=lambda _s: None,
            sim=True,
        )
        sweep_res = modes.get("chromex250is", "wavelength_sweep").run(sweep_ctx)
        self.assertEqual(sweep_res["points"], 3)
        self.assertEqual([r["wavelength_nm"] for r in emitted], [400.0, 450.0, 500.0])

    def test_spectral_responsivity_recipe_sim(self):
        recipes = RecipeRegistry().load_all()
        store = LabStore(self.root / "lablive.db")
        limits = LimitsStore(self.root / "limits.json", defaults=self.reg.limits_defaults())
        runner = RecipeRunner(self.reg, store, limits, self.root / "bench.yaml", log=lambda _msg: None)
        recipe = recipes.create("spectral_responsivity")
        rid, summary, status = runner.execute(
            recipe,
            {"wl_start_nm": 400.0, "wl_stop_nm": 600.0, "wl_step_nm": 100.0, "bias_v": 0.5, "settle_s": 0.0},
            sim=True,
        )
        self.assertEqual(status, "completed")
        self.assertEqual(summary["points"], 3)
        series = store.get_series(rid)
        self.assertEqual(len(series), 1)
        self.assertEqual(series[0]["name"], "spectral_responsivity")
        self.assertEqual(len(series[0]["rows"]), 3)
        cols = series[0]["columns"]
        for row in series[0]["rows"]:
            rec = dict(zip(cols, row))
            self.assertTrue(math.isfinite(rec["photon_freq_THz"]))
            self.assertTrue(math.isfinite(rec["responsivity_A_W"]))
            self.assertTrue(math.isfinite(rec["eqe_pct"]))

    def test_studio_preset_spectral_responsivity_sim(self):
        preset_names = [p["name"] for p in PresetLibrary.list_presets()]
        self.assertIn("광 파장/f 의존 응답도 (Chromex + 2400 + 1936-R)", preset_names)
        graph = preset_spectral_responsivity_flow()
        for key in ("plot_f", "plot_eqe", "sink_origin"):
            self.assertEqual(graph.nodes[key].group_id, "scan")
        graph.groups["scan"].for_values = "450->550:50"
        store = LabStore(self.root / "studio.db")
        limits = LimitsStore(self.root / "limits.json", defaults=self.reg.limits_defaults())
        eng = FlowEngine(graph)
        ex = WorkflowExecutor(
            graph,
            eng,
            self.reg,
            ModeRegistry().load_all(),
            store,
            limits,
            self.root / "bench.yaml",
            log=lambda _m: None,
        )
        _rid, _summary, status = ex.execute(sim=True)
        self.assertEqual(status, "completed")
        sink_rows = eng.sink_buffers["sink_origin"]
        self.assertEqual(len(sink_rows), 3)
        self.assertTrue(all("photon_freq_THz" in r and "photon_energy_eV" in r for r in sink_rows))

    def test_read_bias_external_source_and_output_off(self):
        dev = self.reg.open_driver("keithley2400", "GPIB0::23::INSTR", self.bm, sim=True)
        self.addCleanup(dev.close)
        mode = ModeRegistry().load_all().get("keithley2400", "read_bias")
        rows = []
        ctx = ModeContext("smu", dev, {}, rows.append, lambda _: None, sim=True)
        with patch.object(dev, "raw_query", return_value="0") as query:
            with self.assertRaisesRegex(RuntimeError, "출력 OFF"):
                mode.run(ctx)
            self.assertEqual([c.args[0] for c in query.call_args_list], [":OUTP?"])
        for func, limit in [('"VOLT"', "CURR"), ("CURR", "VOLT")]:
            with patch.object(dev, "raw_query", side_effect=["1", "0,0", func, "1"]) as query:
                mode.run(ctx)
                self.assertEqual([c.args[0] for c in query.call_args_list],
                                 [":OUTP?", ":READ?", ":SOUR:FUNC?", f":SENS:{limit}:PROT:TRIP?"])
        with patch.object(dev, "raw_query", side_effect=["1", "0,0", "UNKNOWN"]):
            with self.assertRaisesRegex(RuntimeError, "소스 모드"):
                mode.run(ctx)
        self.assertEqual([r["trip"] for r in rows], [1, 1])

    def test_spectral_trip_skips_only_affected_sample(self):
        graph = preset_spectral_responsivity_flow()
        graph.groups["scan"].for_values = "500,600"
        engine = FlowEngine(graph)
        store = LabStore(self.root / "trip.db")
        limits = LimitsStore(self.root / "limits.json", defaults=self.reg.limits_defaults())
        ex = WorkflowExecutor(graph, engine, self.reg, ModeRegistry().load_all(), store, limits,
                              self.root / "bench.yaml", log=lambda _: None)
        with patch("lablive.drivers.keithley2400.Driver.tripped", side_effect=[False, True, False]), \
                patch("lablive.drivers.newport1936.Driver.read_value", return_value=0.02):
            _, summary, status = ex.execute(sim=True)
        self.assertEqual(status, "completed")
        self.assertEqual([r["verdict"] for r in summary["branch_results"]], ["FAIL", "PASS"])
        self.assertEqual([r["wavelength_nm"] for r in engine.sink_rows("sink_origin")], [600])

    def test_spectral_preset_matches_recipe_and_skips_zero_power(self):
        store = LabStore(self.root / "spectral.db")
        limits = LimitsStore(self.root / "limits.json", defaults=self.reg.limits_defaults())
        bench = self.root / "bench.yaml"
        runner = RecipeRunner(self.reg, store, limits, bench, log=lambda _: None)
        recipe = RecipeRegistry().load_all().create("spectral_responsivity")
        read = "lablive.drivers.keithley2400.Driver.read"
        power = "lablive.drivers.newport1936.Driver.read_value"
        with patch(read, return_value=(0.0, 0.003)), patch(power, side_effect=[0.02, 0.01, 0.0]):
            rid, _, status = runner.execute(recipe, {
                "wl_start_nm": 500, "wl_stop_nm": 700, "wl_step_nm": 100,
                "dark_i_a": 0.001, "settle_s": 0.0,
            }, sim=True)
        self.assertEqual(status, "completed")
        series = store.get_series(rid)[0]
        expected = [dict(zip(series["columns"], row)) for row in series["rows"]]
        graph = preset_spectral_responsivity_flow()
        graph.groups["scan"].for_values = "500,600,700"
        graph = type(graph).from_dict(graph.to_dict())
        engine = FlowEngine(graph)
        ex = WorkflowExecutor(graph, engine, self.reg, ModeRegistry().load_all(), store, limits,
                              bench, log=lambda _: None)
        with patch(read, side_effect=[(0.0, 0.001)] + [(0.0, 0.003)] * 3) as smu, \
                patch(power, side_effect=[0.02, 0.01, 0.0]):
            rid, _, status = ex.execute(sim=True, hybrid_live=True)
        self.assertEqual(status, "completed")
        self.assertEqual(smu.call_count, 4)
        summary = store.get_run(rid)["summary"]
        self.assertEqual([r["verdict"] for r in summary["branch_results"]], ["PASS", "PASS", "FAIL"])
        self.assertEqual(summary["started_batches"], [["inst_2400_bias"], ["uncover"]] +
                         [["inst_chromex_wl"], ["settle"], ["inst_1936_pm"], ["smu"]] * 3)
        self.assertEqual([p["params"]["lambda_nm"] for p in summary["applied_params"]], [500, 600, 700])
        rows = engine.sink_rows("sink_origin")
        self.assertEqual(len(rows), 2)
        for actual, reference, resp in zip(rows, expected, (0.1, 0.2)):
            self.assertAlmostEqual(actual["responsivity_A_W"], resp)
            for key, value in reference.items():
                self.assertAlmostEqual(actual[key], value, msg=key)
