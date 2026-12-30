import io
import json
import threading
import unittest
from contextlib import redirect_stderr, redirect_stdout
from tempfile import TemporaryDirectory
from unittest.mock import patch

from lablive.cli import platform
from lablive.core.bus import BusWorker
from lablive.core.driver import DriverRegistry
from lablive.core.poll_benchmark import interval_stats, poll_report
from lablive.core.store import LabStore
from lablive.core.timeline import RunTimeline


class PollBenchmarkTests(unittest.TestCase):
    def test_interval_boundaries_and_empty_slots(self):
        # The four windows are [150,250), [250,350), [350,450), [450,550).
        stats = interval_stats([149, 150, 249, 350, 550], 100, 100, 4)
        self.assertEqual(stats, dict(samples=3, intervals=2, missed=2, p99_ms=0.101, max_ms=0.101))
        single = interval_stats([200], 100, 100, 4)
        self.assertEqual(single["missed"], 3)
        self.assertIsNone(single["p99_ms"])
        self.assertIsNone(single["max_ms"])
        self.assertEqual(interval_stats([], 100, 100, 4)["missed"], 4)

    def test_nearest_rank_p99_and_max(self):
        samples = list(range(1000, 100001, 1000)) + [110000]
        stats = interval_stats(samples, 0, 1000, 110)
        self.assertEqual((stats["p99_ms"], stats["max_ms"], stats["missed"]), (1, 10, 9))

    def test_bus_failure_has_no_response(self):
        worker = BusWorker("GPIB0")
        self.addCleanup(worker.close)
        worker.timeline = RunTimeline(threading.Event())

        def fail():
            raise OSError("no response")

        with self.assertRaises(OSError):
            worker.submit(fail)
        trace = worker.timeline.finish("failed", {}, "error")
        event, = [e for e in trace["events"] if e["kind"] == "bus"]
        self.assertEqual(event["status"], "failed")
        self.assertNotIn("response_us", event)
        self.assertLessEqual(event["sent_us"], event["end_us"])
        self.assertLessEqual(event["end_us"], event["processed_us"])

    def test_benchmark_roundtrip_and_bus_stages(self):
        with TemporaryDirectory() as home, patch.object(platform.config, "_home", home), \
                patch.object(platform.common, "_utf8_console"), redirect_stdout(io.StringIO()) as output:
            self.assertEqual(platform.main(["--home", home, "poll-benchmark", "--sim",
                                            "--period-ms", "50", "--slots", "10"]), 0)
            runs = json.loads(output.getvalue())
            self.assertEqual([r["load"] for r in runs], ["off", "on"])
            store = LabStore(platform.config.db_file())
            for result in runs:
                rid = result["run_id"]
                self.assertEqual([s["bus"] for s in result["sensors"]], ["GPIB0", "GPIB0", "SIM-TEMP"])
                trace = store.get_timeline(rid)
                self.assertEqual(store.get_run(rid)["status"], "completed")
                self.assertEqual(result, {"run_id": rid, **poll_report(trace)})
                for bus in result["buses"]:
                    self.assertGreater(bus["calls"], 0)
                    self.assertEqual(set(bus["p99_ms"]), {"admission", "queue", "call", "delivery"})
                    self.assertGreaterEqual(min(bus["p99_ms"].values()), 0)
                with self.assertRaises(ValueError):
                    poll_report({**trace, "dropped": 1})
                events = trace["events"]
                window, = [e for e in events if e["kind"] == "benchmark"]
                self.assertEqual(window["blocks"] > 0, result["load"] == "on")
                stages = ("scheduled_us", "queued_us", "start_us", "sent_us",
                          "response_us", "end_us", "processed_us")
                calls = [e for e in events if e["kind"] == "bus"]
                self.assertEqual({e["key"] for e in calls}, {"GPIB0", "SIM-TEMP"})
                for call in calls:
                    times = [call[k] for k in stages]
                    self.assertEqual(times, sorted(times))
                polls = [e for e in events if e["kind"] == "poll"]
                if result["load"] == "off":
                    self.assertTrue(polls)
                for poll in polls:
                    self.assertEqual(poll["period_us"], 50000)
                    self.assertLessEqual(poll["start_us"], poll["sample_us"])
                    self.assertLessEqual(poll["sample_us"], poll["end_us"])
                    commands = [e for e in calls if e["owner"] == ["poll", poll["key"], poll["attempt"]]]
                    self.assertTrue(commands)
                    self.assertEqual({e["key"] for e in commands}, {poll["bus"]})
                    self.assertTrue(all(e["processed_us"] <= poll["sample_us"] for e in commands))
                with patch.object(DriverRegistry, "load_all", side_effect=AssertionError), \
                        redirect_stdout(io.StringIO()) as replay:
                    self.assertEqual(platform.main(["runs", "polling", rid]), 0)
                self.assertEqual(json.loads(replay.getvalue()), result)

    def test_sim_required_and_limits(self):
        with TemporaryDirectory() as home, patch.object(platform.config, "_home", home), \
                patch.object(platform.common, "_utf8_console"), redirect_stderr(io.StringIO()), \
                patch.object(DriverRegistry, "load_all", side_effect=AssertionError):
            with self.assertRaises(SystemExit):
                platform.main(["poll-benchmark"])
            self.assertEqual(platform.main(["--home", home, "poll-benchmark", "--sim", "--slots", "0"]), 1)
            with self.assertRaises(ValueError):
                poll_report({"events": []})
