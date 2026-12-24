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
        self.assertNotEqual(bus_key("COM7"), bus_key("USB0::0x0957::0x1754::SIMSCOPE01::INSTR"))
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
        w_usb = bm.worker_for("USB0::0x0957::0x1754::SIMSCOPE01::INSTR")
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
        from contextlib import redirect_stdout
        from io import StringIO

        with redirect_stdout(StringIO()) as output:
            self.assertEqual(cli_platform.main(h + ["estop", "--sim"]), 1)
        self.assertRegex(output.getvalue(), r"hioki3532 @ .*: 미확인")
        self.assertRegex(output.getvalue(), r"keithley2400 @ .*: OFF 확인")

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


class TestPhase2Platform(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="lablive_p2_test_")
        self.home = Path(self.tmp.name)
        (self.home / "drivers").mkdir()
        (self.home / "recipes").mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def test_legacy_runs_migration_and_resolve_run_id(self):
        import sqlite3

        db_path = self.home / "legacy.db"
        conn = sqlite3.connect(str(db_path))
        conn.execute(
            """CREATE TABLE runs (
                id TEXT PRIMARY KEY,
                recipe TEXT NOT NULL,
                status TEXT NOT NULL,
                started_at TEXT NOT NULL,
                ended_at TEXT,
                operator TEXT,
                note TEXT,
                params_json TEXT,
                instruments_json TEXT,
                summary_json TEXT,
                warnings_ack_json TEXT
            )"""
        )
        conn.execute(
            """INSERT INTO runs VALUES
               ('20261221_100000_000_tdr', 'tdr', 'completed', '2026-12-21T10:00:00',
                '2026-12-21T10:00:05', 'kim', 'old', '{}', '{}', '{}', '[]')"""
        )
        conn.commit()
        conn.close()

        store = LabStore(db_path)
        old_run = store.get_run("20261221_100000_000_tdr")
        self.assertIsNotNone(old_run)
        self.assertIsNone(old_run["parent_run_id"])
        self.assertIsNone(old_run["step_index"])
        self.assertEqual(old_run["conditions"], {})

        # 새 회차 추가 후 latest / -1 / -2 단축 참조 확인
        store.create_run(
            "20261222_110000_000_smu_iv",
            "smu_iv",
            parent_run_id="20261221_100000_000_tdr",
            step_index=1,
            conditions={"temp_k": 300, "light": "dark"},
        )
        store.add_series("20261222_110000_000_smu_iv", "iv", ["V", "I"], [[1.0, 0.01]])
        store.create_run(
            "20261222_110100_000_smu_iv",
            "smu_iv",
            parent_run_id="20261221_100000_000_tdr",
            step_index=2,
            conditions={"temp_k": 300, "light": "light"},
        )
        store.add_series("20261222_110100_000_smu_iv", "iv", ["V", "I"], [[1.1, 0.02]])

        self.assertEqual(store.resolve_run_id("latest"), "20261222_110100_000_smu_iv")
        self.assertEqual(store.resolve_run_id("-1"), "20261222_110100_000_smu_iv")
        self.assertEqual(store.resolve_run_id("-2"), "20261222_110000_000_smu_iv")
        children = store.list_child_runs("20261221_100000_000_tdr")
        self.assertEqual([c["step_index"] for c in children], [1, 2])

        # 부모 회차 내보내기 시 자식 회차 자동 포함 + 조건 기반 짧은 시트명
        xlsx = self.home / "parent_export.xlsx"
        export_runs(store, ["20261221_100000_000_tdr"], xlsx, fmt="xlsx")
        wb = openpyxl.load_workbook(str(xlsx))
        self.assertIn("Summary", wb.sheetnames)
        self.assertTrue(any("dark" in s for s in wb.sheetnames), wb.sheetnames)
        self.assertTrue(any("light" in s for s in wb.sheetnames), wb.sheetnames)
        for sname in wb.sheetnames:
            self.assertLessEqual(len(sname), 31)
        wb.close()

    def test_custom_sdk_transport_hook(self):
        (self.home / "drivers" / "versastat_mock.yaml").write_text(
            """
name: versastat_mock
model: VersaSTAT 3 Mock
roles:
  - impedance_analyzer
transports:
  - sdk
commands:
  idn: "*IDN?"
""",
            encoding="utf-8",
        )
        (self.home / "drivers" / "versastat_mock.py").write_text(
            """
from lablive.core.bus import BaseBusTransport, Priority
from lablive.core.driver import BaseDriver

class MockSdkTransport(BaseBusTransport):
    transport = "sdk"
    def __init__(self, address, worker, device_id=None):
        super().__init__(address, worker, device_id=device_id)
        self.closed = False
    def write(self, cmd, pause=0.0, priority=Priority.CONTROL):
        pass
    def query(self, cmd, priority=Priority.CONTROL):
        if cmd == "*IDN?":
            return "AMETEK,VERSASTAT3,SDK,1.0"
        return "123.4"
    def close(self):
        self.closed = True

class Driver(BaseDriver):
    @classmethod
    def create_transport(cls, spec, address, worker, device_id=None, sim=False):
        return MockSdkTransport(address, worker, device_id=device_id)
    def safe_off(self, reason="finish"):
        self.last_reason = reason
        return True
""",
            encoding="utf-8",
        )
        dreg = DriverRegistry().load_all(extra_dirs=(self.home / "drivers",))
        bm = BusManager()
        try:
            drv = dreg.open_driver("versastat_mock", "SDK::VS3::0", bm, sim=True)
            self.assertEqual(drv.transport.transport, "sdk")
            self.assertIn("VERSASTAT3", drv.idn())
            self.assertTrue(drv.safe_off(reason="test"))
            self.assertEqual(drv.last_reason, "test")
            drv.close()
        finally:
            bm.close_all()

    def test_wait_wait_until_and_abort_event(self):
        from lablive.core.recipe import RunAbortedError, RunContext

        dreg = DriverRegistry().load_all()
        store = LabStore(self.home / "lablive.db")
        rreg = RecipeRegistry().load_all()
        rec = rreg.create("bus_check")
        ev = threading.Event()
        ctx = RunContext(run_id="r1", recipe=rec, devices={}, params={}, store=store, registry=dreg, abort_event=ev, log=lambda m: None)

        t0 = time.monotonic()
        ctx.wait(0.08, label="short")
        self.assertGreaterEqual(time.monotonic() - t0, 0.06)

        vals = iter([295.0, 299.2, 299.9, 300.0, 300.0])
        res = ctx.wait_until(
            read_fn=lambda: next(vals, 300.0),
            predicate=lambda v: abs(v - 300.0) <= 0.5,
            stable_for_s=0.05,
            timeout_s=2.0,
            poll_s=0.02,
            label="temp",
        )
        self.assertAlmostEqual(res, 300.0)

        ev.set()
        with self.assertRaises(RunAbortedError):
            ctx.wait(5.0, label="aborted")

    def test_loop_example_nested_and_export(self):
        h = ["--home", str(self.home)]
        self.assertEqual(
            cli_platform.main(
                h + ["run", "loop_example", "--sim", "-P", "cycles=2", "-P", "settle_s=0.02", "-P", "points=3"]
            ),
            0,
        )
        store = LabStore(self.home / "lablive.db")
        parents = [r for r in store.list_runs(limit=20) if r["recipe"] == "loop_example"]
        self.assertEqual(len(parents), 1)
        parent = parents[0]
        self.assertEqual(parent["status"], "completed")
        self.assertEqual(parent["summary"]["steps_executed"], 4)

        children = store.list_child_runs(parent["id"])
        self.assertEqual(len(children), 4)
        self.assertEqual([c["conditions"]["light"] for c in children], ["dark", "light", "dark", "light"])
        self.assertEqual([c["step_index"] for c in children], [1, 2, 3, 4])

        out_xlsx = self.home / "loop_export.xlsx"
        self.assertEqual(cli_platform.main(h + ["export", parent["id"], "-o", str(out_xlsx), "--format", "xlsx"]), 0)
        wb = openpyxl.load_workbook(str(out_xlsx))
        self.assertIn("Summary", wb.sheetnames)
        self.assertTrue(any("loop_summary" in s for s in wb.sheetnames), wb.sheetnames)
        self.assertGreaterEqual(len(wb.sheetnames), 6)  # Summary + loop_summary + 4 child iv sheets
        self.assertEqual(wb["Summary"].max_row, 6)  # header + parent + 4 children
        wb.close()

        # runs show latest 확인
        self.assertEqual(cli_platform.main(h + ["runs", "show", "latest"]), 0)

    def test_bench_recipes_sim(self):
        h = ["--home", str(self.home)]
        self.assertEqual(cli_platform.main(h + ["run", "ito_link", "--sim", "-P", "mode=cal", "-P", "reps=3"]), 0)
        self.assertTrue((self.home / "ito_cal.json").is_file())
        self.assertEqual(cli_platform.main(h + ["run", "ito_link", "--sim", "-P", "mode=meas", "-P", "reps=3"]), 0)
        self.assertEqual(cli_platform.main(h + ["run", "pulse_scope", "--sim", "-P", "shots=2"]), 0)
        self.assertEqual(
            cli_platform.main(
                h + ["run", "precise_timing", "--sim", "-P", "acquisitions=1", "-P", "case_filter=1us/100ns", "-P", "settle_s=0"]
            ),
            0,
        )

        store = LabStore(self.home / "lablive.db")
        runs = store.list_runs(limit=20)
        by_recipe: dict[str, list[dict]] = {}
        for r in runs:
            by_recipe.setdefault(r["recipe"], []).append(r)

        ito_meas = next(r for r in by_recipe["ito_link"] if r["summary"].get("mode") == "meas")
        self.assertTrue(ito_meas["summary"]["calibrated"])
        self.assertAlmostEqual(ito_meas["summary"]["R_ohm"], 0.0, delta=0.5)

        ps = by_recipe["pulse_scope"][0]
        self.assertGreaterEqual(ps["summary"]["ok_count"], 8)
        self.assertEqual(ps["summary"]["fail_count"], 0)

        pt = by_recipe["precise_timing"][0]
        self.assertEqual(pt["summary"]["cases_run"], 2)
        self.assertEqual(pt["summary"]["ok_cases"], 2)

    def test_platform_gui_smoke(self):
        try:
            import tkinter as tk
            from lablive.core.gui_launcher import PlatformApp
        except ImportError:
            self.skipTest("tkinter 없음")

        try:
            app = PlatformApp(home=str(self.home), sim=True)
        except tk.TclError as e:
            self.skipTest(f"Tk 디스플레이 사용 불가: {e}")

        try:
            app.update_idletasks()
            self.assertEqual(len(app.nb.tabs()), 4)

            # 경고/절대 상한 체크박스 게이팅 확인
            app.run_tab.recipe_var.set("smu_iv")
            app.run_tab.rebuild_form()
            # 정상 범위 -> 실행 가능
            app.run_tab._param_vars["i_stop"].set("0.01")
            app.run_tab._param_vars["compliance_v"].set("10")
            app.run_tab.evaluate_safety_preview()
            self.assertEqual(str(app.run_tab.run_btn["state"]), "normal")

            # 경고 범위 (0.3 A > 0.2 A warn, <= 1.0 A hard) -> 체크 전 비활성, 체크 후 활성
            app.run_tab._param_vars["i_stop"].set("0.3")
            app.run_tab._param_vars["compliance_v"].set("2.0")
            app.run_tab.evaluate_safety_preview()
            self.assertEqual(str(app.run_tab.run_btn["state"]), "disabled")
            app.run_tab.ack_var.set(True)
            app.run_tab._update_run_button()
            self.assertEqual(str(app.run_tab.run_btn["state"]), "normal")

            # 절대 상한 초과 (2.0 A > 1.0 A hard) -> 체크해도 비활성
            app.run_tab._param_vars["i_stop"].set("2.0")
            app.run_tab.evaluate_safety_preview()
            self.assertEqual(str(app.run_tab.run_btn["state"]), "disabled")

            # 데이터 탐색 트리 체크박스 + 내보내기 선택 수집 확인
            rid = app.store.create_run("gui_test_run", "smu_iv")
            app.store.add_series(rid, "iv", ["V", "I"], [[1.0, 0.01]])
            app.data_tab.refresh()
            app.data_tab.toggle_item(f"item:{rid}:iv")
            rids, items, inc_children = app.data_tab.collect_export_selection()
            self.assertEqual(rids, [rid])
            self.assertEqual(items, [f"{rid}:iv"])
            self.assertFalse(inc_children)
        finally:
            app.on_close()


if __name__ == "__main__":
    unittest.main()
