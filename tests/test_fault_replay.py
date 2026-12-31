import io
import json
import unittest
from collections import Counter
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from lablive.cli import platform
from lablive.core.driver import DriverRegistry
from lablive.core.fault_replay import LCR, SMU, STAGE, compare_keys, inject, run_suite, virtual_trace
from lablive.core.store import LabStore
from lablive.core.virtual_bus import ReplayMismatch, VirtualBus, VirtualClock


class VirtualBusTests(unittest.TestCase):
    def test_shared_and_independent_buses(self):
        clock = VirtualClock()
        clock.advance(9_000_000_000_000)
        with self.assertRaises(ValueError):
            clock.advance(-1)
        start = clock.now_us
        bus = VirtualBus(clock)
        requests = [(SMU, "I?", lambda: "1"), (LCR, "Y?", lambda: "2"), (STAGE, "T?", lambda: "25")]
        replies = bus.batch(1, requests, transform=lambda *args: inject("delay", *args))
        self.assertEqual(replies, ["1", "2", "25"])
        rows = [dict(zip(bus.columns, row)) for row in bus.rows]
        self.assertEqual(rows[1]["sent_us"], rows[0]["response_us"])
        self.assertEqual(rows[1]["sent_us"] - start, 502_000)
        self.assertEqual(rows[2]["sent_us"], start)
        self.assertEqual(clock.now_us - start, 504_000)

    def test_strict_replay_never_calls_simulator(self):
        normal = VirtualBus(VirtualClock())
        normal.batch(1, [(SMU, "I?", lambda: "1.2")])
        row = dict(zip(normal.columns, normal.rows[0]))
        reply = Mock(side_effect=AssertionError)
        replay = VirtualBus(VirtualClock(), [row])
        with self.assertRaisesRegex(ReplayMismatch, "#1"):
            replay.check_exhausted()
        with self.assertRaisesRegex(ReplayMismatch, "V[?]"):
            replay.batch(1, [(SMU, "V?", reply)])
        self.assertEqual(replay.batch(1, [(SMU, "I?", reply)]), ["1.2"])
        replay.check_exhausted()
        with self.assertRaisesRegex(ReplayMismatch, "#2"):
            replay.batch(2, [(SMU, "I?", reply)])
        for change in (dict(response_us=None), dict(sent_us=-1), dict(response=None), dict(point=2)):
            with self.subTest(change=change), self.assertRaises(ReplayMismatch):
                VirtualBus(VirtualClock(), [{**row, **change}]).batch(1, [(SMU, "I?", reply)])
        reply.assert_not_called()

    def test_key_counts_detect_equal_size_substitution(self):
        self.assertEqual(compare_keys(Counter("aab"), Counter("acc")),
                         dict(missing=1, extra=1, reference_duplicates=1, restart_duplicates=1))


class FaultReplayTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.store = LabStore(self.home / "lablive.db")

    def test_faults_and_fresh_restart(self):
        with patch("time.sleep", side_effect=AssertionError), \
                patch.object(DriverRegistry, "open_driver", side_effect=AssertionError):
            result = run_suite(self.store, at=4)
        self.assertTrue(result["passed"])
        self.assertEqual(len(self.store.list_runs()), 7)
        delay, missing, corrupt, drift, stopped = result["trials"]
        self.assertEqual(delay["effect"]["queue_wait_us"], 502_000)
        for trial in result["trials"]:
            raw = virtual_trace(self.store, trial["run_id"])
            self.assertEqual(raw["point"], 4)
            self.assertEqual([r["address"] for r in raw["commands"]], [SMU, LCR, STAGE])
            self.assertEqual([r["request"] for r in raw["shutdown"]], ["OUTPUT OFF", "OUTPUT?"] * 2)
            self.assertEqual([r["response"] for r in raw["shutdown"]], ["OK", "0"] * 2)
        for trial in (missing, corrupt, stopped):
            self.assertEqual(len(self.store.get_quality_points(trial["run_id"])), 3)
        absent = virtual_trace(self.store, missing["run_id"])["commands"][1]
        self.assertIsNone(absent["response_us"])
        self.assertIsNone(absent["response"])
        self.assertEqual(absent["processed_us"] - absent["sent_us"], absent["timeout_us"])
        self.assertEqual(virtual_trace(self.store, corrupt["run_id"])["commands"][1]["response"],
                         "invalid,response")
        self.assertEqual(virtual_trace(self.store, stopped["run_id"])["commands"],
                         virtual_trace(self.store, result["normal"], 4)["commands"])
        points = self.store.get_quality_points(drift["run_id"])
        self.assertEqual([p["point"] for p in points if p["temp_deviation"]], [4])
        self.assertIn("TEMP_DEVIATION", points[3]["quality_flags"])
        new = result["restart"]["run_id"]
        self.assertNotEqual(new, result["normal"])
        self.assertEqual(self.store.get_run(new)["params"]["source"], stopped["run_id"])
        self.assertEqual(self.store.get_quality_points(new), self.store.get_quality_points(result["normal"]))
        self.assertGreater(result["restart"]["virtual_us"], 2_400_000_000)

    def test_repeated_source_and_boundary_injection(self):
        first = run_suite(self.store, at=1)
        self.assertEqual(first["trials"][1]["points"], 0)
        source = first["normal"]
        old = self.store.get_run(source)
        repeated = run_suite(self.store, source=source, at=1)
        self.assertEqual(repeated["normal"], source)
        for a, b in zip(first["trials"], repeated["trials"]):
            self.assertNotEqual(a["run_id"], b["run_id"])
            self.assertEqual(self.store.get_series(a["run_id"])[0]["rows"],
                             self.store.get_series(b["run_id"])[0]["rows"])
        self.assertEqual(self.store.get_run(source), old)
        for opts in (dict(at=81), dict(at=0), dict(source=first["restart"]["run_id"])):
            with self.assertRaises(ValueError):
                run_suite(self.store, **opts)

    def test_changed_command_stops_and_preserves_failure(self):
        source = run_suite(self.store)["normal"]
        with self.store._connect() as conn:
            rows = json.loads(conn.execute("SELECT rows_json FROM series WHERE run_id=? AND name='commands'",
                                           (source,)).fetchone()[0])
            rows[3][4] = "UNEXPECTED"
            conn.execute("UPDATE series SET rows_json=? WHERE run_id=? AND name='commands'",
                         (json.dumps(rows), source))
        with self.assertRaisesRegex(ReplayMismatch, "#4.*UNEXPECTED"):
            run_suite(self.store, source=source)
        last = self.store.list_runs()[0]
        self.assertEqual(last["status"], "failed")
        self.assertEqual(last["summary"]["points"], 1)
        self.assertEqual(set(last["summary"]["shutdown"].values()), {"verified_off"})

    def test_cli_is_sim_only_and_reads_raw_trace(self):
        with patch.object(platform.config, "_home", str(self.home)), \
                patch.object(platform.common, "_utf8_console"), redirect_stderr(io.StringIO()), \
                patch.object(DriverRegistry, "load_all", side_effect=AssertionError):
            with self.assertRaises(SystemExit):
                platform.main(["fault-replay"])
            with redirect_stdout(io.StringIO()) as out:
                self.assertEqual(platform.main(["--home", str(self.home), "fault-replay", "--sim"]), 0)
            result = json.loads(out.getvalue())
            with redirect_stdout(io.StringIO()) as raw:
                self.assertEqual(platform.main(["runs", "virtual-trace", result["normal"], "--point", "80"]), 0)
            self.assertEqual(json.loads(raw.getvalue())["point"], 80)
            self.assertEqual(platform.main(["runs", "virtual-trace", "unknown"]), 1)
