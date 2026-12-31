import io
import json
import os
import sqlite3
import subprocess
import sys
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from lablive.cli import platform
from lablive.core.bench import emergency_shutdown, resolve_devices, save_bench, scan_all_buses
from lablive.core.bus import BusManager
from lablive.core.driver import DriverRegistry
from lablive.core.flow import FlowEngine, FlowGraph, FlowNode, WorkflowExecutor
from lablive.core.identity import MappingError
from lablive.core.modes import ModeRegistry
from lablive.core.recipe import Recipe, RecipeRunner
from lablive.core.reservations import DeviceLease, OccupiedError, ReservationBook, endpoint_keys
from lablive.core.safety import LimitsStore
from lablive.core.store import LabStore


class ReservationTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.path = self.home / "bench.yaml"
        self.book = ReservationBook(self.path, True)
        self.smu = endpoint_keys("GPIB24", {})
        self.other = endpoint_keys("GPIB23", {})
        self.registry = DriverRegistry().load_all()
        self.store = LabStore(self.home / "lablive.db")
        self.limits = LimitsStore(self.home / "limits.json", defaults=self.registry.limits_defaults())
        for context in (patch.dict(os.environ, {"LABLIVE_RESERVATION_TOKEN": ""}),
                        patch.object(platform.config, "_home", str(self.home)),
                        patch.object(platform.common, "_utf8_console")):
            context.start()
            self.addCleanup(context.stop)

    def cli(self, *args, rc=0):
        with redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()):
            self.assertEqual(platform.main(["--home", str(self.home), *args]), rc)
        return out.getvalue()

    def test_half_open_schedule_and_cancellation(self):
        with patch("lablive.core.reservations.time.time", return_value=1000):
            start = datetime.fromtimestamp(1060, timezone.utc)
            end = datetime.fromtimestamp(1120, timezone.utc)
            a = self.book.create(self.smu, "a", start=start, minutes=1)
            self.book.create(self.smu, "b", start=end, minutes=1)
            with self.assertRaises(OccupiedError):
                self.book.create(self.smu | self.other, "c", start=start)
            self.book.create(self.other, "c", start=start)
            self.assertEqual(len(self.book.listing()), 3)
            self.assertNotIn(a["token"], str(self.book.listing()))
            with self.assertRaises(ValueError):
                self.book.cancel(a["id"], "wrong")
            self.book.cancel(a["id"], a["token"])
            self.assertEqual(len(self.book.listing()), 2)

    def test_concurrent_booking_atomic(self):
        barrier = threading.Barrier(2)

        def book(name):
            barrier.wait(3)
            try:
                return self.book.create(self.smu | self.other, name)
            except OccupiedError:
                return None

        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(book, ["A", "B"]))
        self.assertEqual(sum(bool(x) for x in results), 1)
        only, = self.book.listing()
        self.assertEqual(len(only["addresses"]), 2)

    def test_cross_process_exclusion_and_dead_process(self):
        code = """from lablive.core.reservations import DeviceLease, OccupiedError, endpoint_keys
import sys
lease = DeviceLease(sys.argv[1], True, "child")
try:
    lease.claim(endpoint_keys("gpib::024", {}))
except OccupiedError:
    sys.exit(7)
"""
        cmd = [sys.executable, "-B", "-c", code, str(self.path)]
        lease = DeviceLease(self.path, True, "parent")
        lease.claim(self.smu)
        self.assertEqual(subprocess.run(cmd, timeout=10).returncode, 7)
        lease.release()
        self.assertEqual(subprocess.run(cmd, timeout=10).returncode, 0)
        self.assertEqual(self.book.listing(), [])

    def test_upgrade_keeps_legacy_claim_until_pid_exits(self):
        db = sqlite3.connect(self.book.path)
        try:
            db.execute("""CREATE TABLE allocations (
                scope TEXT, id TEXT, resource TEXT, owner TEXT, started REAL, ended REAL,
                digest TEXT, pid INTEGER, PRIMARY KEY(scope,id,resource))""")
            db.execute("INSERT INTO allocations VALUES ('sim','old',?,'A',1,NULL,NULL,?)",
                       (next(iter(self.smu)), os.getpid()))
            db.commit()
        finally:
            db.close()
        with patch("lablive.core.reservations._process_start", return_value=101) as stamp:
            self.assertEqual(self.book.listing()[0]["id"], "old")
            with self.assertRaises(OccupiedError):
                DeviceLease(self.path, True).claim(self.smu)
            stamp.return_value = 0
            self.assertEqual(self.book.listing(), [])

    def test_pid_reuse_reaps_only_old_process(self):
        with patch("lablive.core.reservations._process_start", return_value=101) as stamp:
            DeviceLease(self.path, True).claim(self.smu)
            stamp.return_value = None
            self.assertEqual(len(self.book.listing()), 1)
            stamp.return_value = 202
            new = DeviceLease(self.path, True)
            new.claim(self.smu)
            self.assertEqual([entry["id"] for entry in self.book.listing()], [new.id])
            new.release()

    @unittest.skipUnless(os.name == "nt", "Windows process creation time")
    def test_windows_access_denied_retries_query_only_and_keeps_unknown_owner(self):
        lease = DeviceLease(self.path, True)
        lease.claim(self.smu)
        entry, = self.book.listing()
        self.assertEqual((entry["pid"], entry["process_check"]), (os.getpid(), "matched"))

        with patch("ctypes.WinDLL") as kernel_dll, patch("ctypes.get_last_error", return_value=5):
            kernel = kernel_dll.return_value
            kernel.OpenProcess.return_value = 0
            entry, = self.book.listing()
            self.assertEqual(entry["process_check"], "unverified")
            with self.assertRaises(OccupiedError):
                DeviceLease(self.path, True).claim(self.smu)
            kernel.OpenProcess.assert_called_with(0x1000, False, os.getpid())

            def different_creation_time(handle, created, *unused):
                created._obj.dwLowDateTime = 42
                return True

            kernel.OpenProcess.side_effect = [0, 123]
            kernel.GetProcessTimes.side_effect = different_creation_time
            self.assertEqual(self.book.listing(), [])
            kernel.WaitForSingleObject.assert_not_called()
            kernel.CloseHandle.assert_called_once()

    @unittest.skipUnless(os.name == "nt", "Windows process creation time")
    def test_windows_process_stamp_is_recorded(self):
        lease = DeviceLease(self.path, True)
        lease.claim(self.smu)
        with self.book.transaction() as db:
            stamp, = db.execute("SELECT pid_start FROM allocations").fetchone()
            self.assertGreater(stamp, 0)
        lease.release()

    def test_reserve_cli_storage_errors(self):
        for error in (PermissionError("denied"), sqlite3.OperationalError("locked")):
            with self.subTest(error=error), patch.object(ReservationBook, "listing", side_effect=error), \
                    redirect_stderr(io.StringIO()) as err:
                self.assertEqual(platform.main(["--home", str(self.home), "reserve", "list"]), 1)
                self.assertIn("예약 처리 실패", err.getvalue())
                self.assertIn(str(error), err.getvalue())
                self.assertNotIn("Traceback", err.getvalue())

    def test_failed_direct_resolution_releases_only_new_claims(self):
        bm = BusManager()
        self.addCleanup(bm.close_all)

        def resolve(address):
            return resolve_devices({"smu": "source_meter"}, self.registry, bm, self.path,
                                   bindings={"smu": "keithley2400@" + address}, sim=True)

        with patch.object(self.registry, "open_driver", side_effect=OSError("open")):
            with self.assertRaisesRegex(OSError, "open"):
                resolve("GPIB24")
        self.assertFalse(self.book.listing())
        self.assertIsNone(bm.device_lease)
        dev = resolve("GPIB24")["smu"]
        self.addCleanup(dev.close)
        with patch("lablive.core.bench.identity_keys", side_effect=ValueError("identity")):
            with self.assertRaisesRegex(ValueError, "identity"):
                resolve("GPIB23")
        other = DeviceLease(self.path, True)
        other.claim(self.other)
        self.addCleanup(other.release)
        with self.assertRaises(OccupiedError):
            other.claim(self.smu)

    def test_expiry_never_evicts_running_owner_or_allows_second_run(self):
        with patch("lablive.core.reservations.time.time", return_value=2000) as now:
            a = self.book.create(self.smu, "a", minutes=1)
            b = self.book.create(self.smu, "b", start=datetime.fromtimestamp(2060, timezone.utc))
            os.environ["LABLIVE_RESERVATION_TOKEN"] = a["token"]
            first = DeviceLease(self.path, True, "a")
            first.claim(self.smu)
            with self.assertRaises(OccupiedError):
                DeviceLease(self.path, True, "a").claim(self.smu)
            now.return_value = 2060
            os.environ["LABLIVE_RESERVATION_TOKEN"] = b["token"]
            second = DeviceLease(self.path, True, "b")
            with self.assertRaises(OccupiedError):
                second.claim(self.smu | self.other)
            independent = DeviceLease(self.path, True)
            independent.claim(self.other)
            independent.release()
            first.release()
            second.claim(self.smu)
            second.release()
            self.assertEqual(self.book.listing()[0]["operator"], "b")

    def test_manual_alias_cli_and_verify(self):
        save_bench(self.path, {"devices": {name: {"driver": "keithley2400", "address": addr,
                                                "physical_id": "device-a"}
                                           for name, addr in (("one", "GPIB24"), ("two", "GPIB23"))}})
        booking = json.loads(self.cli("reserve", "create", "--operator", "A", "--device", "one", "--sim"))
        self.cli("reserve", "create", "--operator", "B", "--device", "two", "--sim", rc=1)
        self.assertEqual(json.loads(self.cli("reserve", "list")), [])
        self.assertNotIn(booking["token"], self.cli("reserve", "list", "--sim"))
        with patch.object(DriverRegistry, "open_driver", side_effect=AssertionError) as opened:
            self.cli("verify", "--sim", "--device", "smu", "--off", rc=1)
            opened.assert_not_called()
            bm = BusManager()
            self.addCleanup(bm.close_all)
            with self.assertRaisesRegex(MappingError, "예약"):
                resolve_devices({"two": "source_meter"}, self.registry, bm, self.path, sim=True)
        self.cli("reserve", "cancel", booking["id"], "--sim", rc=1)
        os.environ["LABLIVE_RESERVATION_TOKEN"] = booking["token"]
        self.cli("reserve", "cancel", booking["id"], "--sim")
        self.assertFalse(self.book.listing())

    def test_serial_learned_after_reservation(self):
        booking = self.book.create(self.smu, "A")
        os.environ["LABLIVE_RESERVATION_TOKEN"] = booking["token"]
        one = DeviceLease(self.path, True)
        one.claim(self.smu)
        one.claim(["serial:test:123"], identified_address="GPIB24")
        other = DeviceLease(self.path, True)
        other.claim(self.other)
        with self.assertRaises(OccupiedError):
            other.claim(["serial:test:123"], identified_address="GPIB23")
        one.release()
        os.environ["LABLIVE_RESERVATION_TOKEN"] = ""
        with self.assertRaises(OccupiedError):
            DeviceLease(self.path, True).claim(["serial:test:123"], identified_address="GPIB23")
        other.release()

    def test_estop_bypasses_active_lease(self):
        lease = DeviceLease(self.path, True)
        lease.claim(self.smu)
        self.addCleanup(lease.release)
        with patch.object(DeviceLease, "claim", side_effect=AssertionError):
            results = emergency_shutdown(self.registry, True, None)
        self.assertIn(("keithley2400", "GPIB0::24::INSTR", "verified_off"), results)
        self.assertTrue(self.book.listing())

    def test_scan_excludes_occupied_addresses(self):
        lease = DeviceLease(self.path, False)
        lease.claim(self.smu)
        self.addCleanup(lease.release)

        def probe(registry, warn, skip, eligible):
            self.assertFalse(eligible("gpib::024"))
            self.assertTrue(eligible("GPIB23"))
            return []

        with patch("lablive.core.bench._scan_live", side_effect=probe):
            scan_all_buses(self.registry, bench_path=self.path)
        self.assertEqual(len(lease.book.listing()), 1)

    def test_release_waits_for_worker_exit(self):
        bm = BusManager()
        lease = bm.device_lease = DeviceLease(self.path, True)
        lease.claim(self.smu)
        worker = bm.worker_for("GPIB24")
        entered, resume, released = threading.Event(), threading.Event(), threading.Event()
        original_release = lease.release

        def release():
            original_release()
            released.set()

        lease.release = release
        with ThreadPoolExecutor(1) as pool:
            future = pool.submit(worker.submit, lambda: (entered.set(), resume.wait(5)))
            try:
                self.assertTrue(entered.wait(2))
                close = worker.close
                with patch.object(worker, "close", side_effect=lambda: close(timeout=0)):
                    bm.close_all()
                with self.assertRaises(OccupiedError):
                    DeviceLease(self.path, True).claim(self.smu)
            finally:
                resume.set()
            future.result(3)
            self.assertTrue(released.wait(3))
        self.assertFalse(self.book.listing())

    def test_recipe_and_workflow_exclusion_until_shutdown(self):
        class Hold(Recipe):
            name = "hold"
            required_roles = {"smu": "source_meter"}

            def run(self, ctx):
                entered.set()
                release.wait(5)
                raise RuntimeError("deliberate")

        graph = FlowGraph()
        graph.add_node(FlowNode("bias", "instrument", "Bias", config={
            "driver": "keithley2400", "mode": "dc_bias_hold",
            "address": "GPIB0::24::INSTR", "params": {"voltage_v": 1, "settle_s": 0}}))
        executor = WorkflowExecutor(graph, FlowEngine(graph), self.registry, ModeRegistry().load_all(),
                                    self.store, self.limits, self.path, log=lambda _: None)
        runner = RecipeRunner(self.registry, self.store, self.limits, self.path, log=lambda _: None)
        entered, release = threading.Event(), threading.Event()
        reservation = self.book.create(self.smu, "Alice")
        with self.assertRaisesRegex(MappingError, "예약"):
            executor.execute(sim=True, operator="Alice")
        os.environ["LABLIVE_RESERVATION_TOKEN"] = reservation["token"]
        with ThreadPoolExecutor(1) as pool:
            future = pool.submit(runner.execute, Hold(), sim=True, operator="Alice",
                                 bindings={"smu": "keithley2400@GPIB24"})
            try:
                self.assertTrue(entered.wait(3))
                with patch.object(self.registry, "open_driver") as opened:
                    with self.assertRaisesRegex(MappingError, "사용 중"):
                        executor.execute(sim=True, operator="Alice")
                    opened.assert_not_called()
            finally:
                release.set()
            with self.assertRaisesRegex(RuntimeError, "deliberate"):
                future.result(timeout=5)
        self.assertEqual(executor.execute(sim=True)[2], "completed")
        self.assertEqual([r["status"] for r in self.book.listing()], ["reserved"])
