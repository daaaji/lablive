"""lablive 범용 계측 플랫폼 Phase 1 (MVP) 검증 테스트."""
from __future__ import annotations

import os
import tempfile
import threading
import time
import unittest
import zipfile
from pathlib import Path

import openpyxl

from lablive.cli import platform as cli_platform
from lablive.core.bus import BusManager, Priority, bus_key
from lablive.core.driver import DriverRegistry
from lablive.core.export import export_runs
from lablive.core.recipe import RecipeRegistry, RecipeRunner
from lablive.core.safety import HardLimitError, LimitsStore, SafetyCheck, SafetyGate, WarningAckRequiredError
from lablive.core.store import LabStore


class TestBusScheduler(unittest.TestCase):
    def test_bus_key_grouping(self):
        self.assertEqual(bus_key("GPIB0::10::INSTR"), "GPIB0")
        self.assertEqual(bus_key("gpib0::24::instr"), "GPIB0")
        self.assertEqual(bus_key("GPIB1::5::INSTR"), "GPIB1")
        self.assertNotEqual(bus_key("COM7"), bus_key("USB0::0x0957::0x1754::MY44001915::INSTR"))
        self.assertNotEqual(bus_key("COM4"), bus_key("COM7"))

    def test_gpib_shared_bus_serialized(self):
        bm = BusManager()
        active = 0
        max_active = 0
        lock = threading.Lock()

        def job(duration):
            nonlocal active, max_active
            with lock:
                active += 1
                max_active = max(max_active, active)
            time.sleep(duration)
            with lock:
                active -= 1

        w10 = bm.worker_for("GPIB0::10::INSTR")
        w24 = bm.worker_for("GPIB0::24::INSTR")
        self.assertIs(w10, w24)

        t1 = threading.Thread(target=lambda: w10.submit(lambda: job(0.08), Priority.CONTROL, "d10"))
        t2 = threading.Thread(target=lambda: w24.submit(lambda: job(0.08), Priority.CONTROL, "d24"))
        t1.start()
        t2.start()
        t1.join()
        t2.join()
        bm.close_all()
        self.assertEqual(max_active, 1)

    def test_dedicated_buses_parallel(self):
        bm = BusManager()
        barrier = threading.Barrier(2, timeout=2.0)

        w_com = bm.worker_for("COM7")
        w_usb = bm.worker_for("USB0::0x0957::0x1754::MY44001915::INSTR")
        self.assertIsNot(w_com, w_usb)

        results = []

        def hit_barrier():
            idx = barrier.wait()
            results.append(idx)

        t1 = threading.Thread(target=lambda: w_com.submit(hit_barrier, Priority.CONTROL, "pm"))
        t2 = threading.Thread(target=lambda: w_usb.submit(hit_barrier, Priority.CONTROL, "scope"))
        t1.start()
        t2.start()
        t1.join()
        t2.join()
        bm.close_all()
        self.assertEqual(sorted(results), [0, 1])

    def test_emergency_preempts_poll_and_bulk_skips_poll(self):
        bm = BusManager()
        w = bm.worker_for("GPIB0::24::INSTR")
        gate = threading.Event()
        order = []

        def hold():
            order.append("hold_start")
            gate.wait(timeout=2.0)
            order.append("hold_end")

        t_hold = threading.Thread(target=lambda: w.submit(hold, Priority.CONTROL, "k2400"))
        t_hold.start()
        time.sleep(0.03)

        poll_res = {}

        def enqueue_poll():
            poll_res["val"] = w.submit(lambda: order.append("poll") or "polled", Priority.POLL, "k2400")

        t_poll = threading.Thread(target=enqueue_poll)
        t_poll.start()
        time.sleep(0.02)

        t_em = threading.Thread(
            target=lambda: (
                w.emergency_cancel("k2400"),
                w.submit(lambda: order.append("emergency"), Priority.EMERGENCY, "k2400"),
            )
        )
        t_em.start()
        time.sleep(0.02)
        gate.set()

        t_hold.join()
        t_poll.join()
        t_em.join()

        self.assertIn("emergency", order)
        self.assertNotIn("poll", order)
        self.assertIsNone(poll_res["val"])

        with w.bulk_context("k2400"):
            res = w.submit(lambda: "should_skip", Priority.POLL, "k2400")
            self.assertIsNone(res)

        bm.close_all()


class TestPlatformIntegration(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="lablive_platform_test_")
        self.home = Path(self.tmp.name)
        (self.home / "drivers").mkdir()
        (self.home / "recipes").mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def test_dynamic_plugin_driver_and_recipe(self):
        (self.home / "drivers" / "my_meter.yaml").write_text(
            """
name: my_meter
model: Custom Test Meter
roles:
  - custom_meter
match_idn:
  - MY_METER
transports:
  - gpib
commands:
  idn: "*IDN?"
  measure: "MEAS?"
""",
            encoding="utf-8",
        )
        (self.home / "drivers" / "my_meter.py").write_text(
            """
from lablive.core.driver import BaseDriver

class Driver(BaseDriver):
    def read_custom(self):
        return 42.5
""",
            encoding="utf-8",
        )
        (self.home / "recipes" / "my_recipe.py").write_text(
            """
from lablive.core.recipe import Param, Recipe

class MyRecipe(Recipe):
    name = "my_recipe"
    description = "User plugin recipe"
    required_roles = {"m": "custom_meter"}
    params = [Param("scale", type=float, default=2.0)]

    def run(self, ctx):
        val = ctx.devices["m"].read_custom() * ctx.params["scale"]
        ctx.add_series("custom", ["val"], [[val]])
        return {"val": val}
""",
            encoding="utf-8",
        )

        dreg = DriverRegistry().load_all(extra_dirs=(self.home / "drivers",))
        rreg = RecipeRegistry().load_all(extra_dirs=(self.home / "recipes",))
        store = LabStore(self.home / "lablive.db")
        limits = LimitsStore(self.home / "limits.json", defaults=dreg.limits_defaults())
        runner = RecipeRunner(dreg, store, limits, self.home / "bench.yaml", log=lambda m: None)

        rid, summary, status = runner.execute(
            rreg.create("my_recipe"),
            raw_params={"scale": "3.0"},
            mode="manual",
            bindings={"m": "my_meter@GPIB0::19::INSTR"},
            sim=True,
        )
        self.assertEqual(status, "completed")
        self.assertEqual(summary["val"], 127.5)
        series = store.get_series(rid)
        self.assertEqual(series[0]["rows"], [[127.5]])

    def test_safety_two_tier_and_admin_pin_audit(self):
        dreg = DriverRegistry().load_all()
        store = LabStore(self.home / "lablive.db")
        limits = LimitsStore(self.home / "limits.json", defaults=dreg.limits_defaults())

        # 경고 기준 초과 (current 0.3 > warn 0.2, <= hard 1.0)
        rep = SafetyGate.evaluate([SafetyCheck("keithley2400", "current_A", 0.3, "test")], limits.data)
        self.assertFalse(rep.hard_violations)
        self.assertEqual(len(rep.warnings), 1)

        # 절대 상한 초과 (current 1.5 > hard 1.0)
        rep2 = SafetyGate.evaluate([SafetyCheck("keithley2400", "current_A", 1.5, "test")], limits.data)
        self.assertEqual(len(rep2.hard_violations), 1)

        # PIN 미설정 시 수정 거부
        with self.assertRaises(PermissionError):
            limits.update_limit("keithley2400", "current_A", 0.3, 0.8, pin="1234", operator="kim", reason="test", store=store)

        limits.set_admin_pin("5678", operator="lead", reason="init", store=store)
        with self.assertRaises(PermissionError):
            limits.update_limit("keithley2400", "current_A", 0.3, 0.8, pin="wrong", operator="kim", reason="test", store=store)

        limits.update_limit("keithley2400", "current_A", 0.3, 0.8, pin="5678", operator="kim", reason="led rating", store=store)
        self.assertEqual(limits.data["drivers"]["keithley2400"]["current_A"]["hard"], 0.8)

        logs = store.list_audit_logs(target_prefix="keithley2400.current_A")
        self.assertEqual(len(logs), 1)
        self.assertEqual(logs[0]["event_type"], "limit_change")
        self.assertEqual(logs[0]["operator"], "kim")
        self.assertEqual(logs[0]["reason"], "led rating")
        self.assertEqual(logs[0]["old"]["hard"], 1.0)
        self.assertEqual(logs[0]["new"]["hard"], 0.8)

        # RecipeRunner 차단/경고 확인 테스트
        rreg = RecipeRegistry().load_all()
        runner = RecipeRunner(dreg, store, limits, self.home / "bench.yaml", log=lambda m: None)
        with self.assertRaises(HardLimitError):
            runner.execute(
                rreg.create("smu_iv"),
                raw_params={"i_stop": 0.9, "compliance_v": 5.0},
                ack_warnings=True,
                sim=True,
            )
        with self.assertRaises(WarningAckRequiredError):
            runner.execute(
                rreg.create("smu_iv"),
                raw_params={"i_stop": 0.4, "compliance_v": 2.0},
                ack_warnings=False,
                sim=True,
            )
        rid, summary, status = runner.execute(
            rreg.create("smu_iv"),
            raw_params={"i_stop": 0.4, "compliance_v": 2.0, "points": 4, "dwell_s": 0},
            operator="kim",
            ack_warnings=True,
            sim=True,
        )
        self.assertEqual(status, "completed")
        ack_logs = store.list_audit_logs(target_prefix=f"{rid}:")
        self.assertTrue(any(l["event_type"] == "warning_ack" for l in ack_logs))

    def test_cli_recipes_store_and_multisheet_export(self):
        h = ["--home", str(self.home)]
        self.assertEqual(cli_platform.main(h + ["bench", "scan", "--sim", "--save"]), 0)
        self.assertEqual(cli_platform.main(h + ["run", "bus_check", "--sim"]), 0)
        self.assertEqual(
            cli_platform.main(h + ["run", "tdr", "--sim", "-P", "cable=nA1", "-P", "reps=1"]),
            0,
        )
        self.assertEqual(
            cli_platform.main(
                h + ["run", "smu_iv", "--sim", "-P", "points=5", "-P", "dwell_s=0", "-P", "i_stop=0.02"]
            ),
            0,
        )
        self.assertEqual(cli_platform.main(h + ["estop", "--sim"]), 0)

        store = LabStore(self.home / "lablive.db")
        runs = store.list_runs(limit=10)
        self.assertEqual(len(runs), 3)
        tdr_run = next(r for r in runs if r["recipe"] == "tdr")
        self.assertEqual(tdr_run["status"], "completed")
        self.assertAlmostEqual(tdr_run["summary"]["delay_ns_mean"], 10.5, delta=1.5)
        wfs = store.get_waveforms(tdr_run["id"])
        self.assertEqual(len(wfs), 1)
        self.assertEqual(len(wfs[0]["x"]), 1000)

        # 다중 시트 .xlsx 내보내기 (전체 + 선택 항목)
        xlsx_all = self.home / "export_all.xlsx"
        export_runs(store, [r["id"] for r in runs], xlsx_all, fmt="xlsx")
        wb = openpyxl.load_workbook(str(xlsx_all))
        self.assertIn("Summary", wb.sheetnames)
        self.assertGreaterEqual(len(wb.sheetnames), 5)  # Summary + bus_scan + tdr_summary + tdr_wave + iv
        self.assertEqual(wb["Summary"].max_row, 4)
        wb.close()

        xlsx_sel = self.home / "export_sel.xlsx"
        export_runs(store, [tdr_run["id"]], xlsx_sel, fmt="xlsx", selected_items=["tdr_summary"])
        wb2 = openpyxl.load_workbook(str(xlsx_sel))
        self.assertEqual(wb2.sheetnames, ["Summary", "tdr_summary"])
        wb2.close()

        # CSV 폴더 및 ZIP 내보내기
        csv_dir = self.home / "export_csv"
        export_runs(store, [tdr_run["id"]], csv_dir, fmt="csv")
        self.assertTrue((csv_dir / "summary.csv").is_file())
        self.assertTrue((csv_dir / "tdr_summary.csv").is_file())
        self.assertTrue((csv_dir / "tdr_wave_nA1_1.csv").is_file())

        csv_zip = self.home / "export_csv.zip"
        export_runs(store, [tdr_run["id"]], csv_zip, fmt="csv-zip", selected_items=["tdr_summary"])
        with zipfile.ZipFile(str(csv_zip), "r") as zf:
            self.assertEqual(sorted(zf.namelist()), ["summary.csv", "tdr_summary.csv"])


if __name__ == "__main__":
    unittest.main()
