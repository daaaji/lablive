import io
import itertools
import json
import math
import threading
import unittest
from collections import Counter
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from lablive.cli import platform
from lablive.core.driver import DriverRegistry
from lablive.core.flow import FlowEngine, WorkflowExecutor, preset_admittance_flow
from lablive.core.modes import ModeRegistry
from lablive.core.point_quality import quality_fields
from lablive.core.safety import LimitsStore
from lablive.core.store import LabStore
from lablive.drivers.sim_temperature import Driver


class AdmittanceTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name)
        self.graph = preset_admittance_flow()
        self.params = self.graph.nodes["sweep"].config["params"]
        self.drivers = DriverRegistry().load_all()
        self.modes = ModeRegistry().load_all()
        self.store = LabStore(home / "runs.db")
        self.limits = LimitsStore(home / "limits.json", defaults=self.drivers.limits_defaults())
        self.bench = home / "bench.yaml"

    def executor(self):
        return WorkflowExecutor(self.graph, FlowEngine(self.graph), self.drivers, self.modes,
                                self.store, self.limits, self.bench, log=lambda _: None)

    def cli(self, *args, expected=0):
        output = io.StringIO()
        with patch.object(platform.config, "db_file", return_value=self.store.db_path), \
                patch.object(platform.common, "_utf8_console"), redirect_stdout(output), \
                redirect_stderr(io.StringIO()), patch.object(DriverRegistry, "load_all", side_effect=AssertionError):
            self.assertEqual(platform.main(["runs", "quality", *args]), expected)
        return json.loads(output.getvalue()) if not expected else None

    def test_default_combinations_and_flagged_cli(self):
        rid, summary, status = self.executor().execute(sim=True)
        self.assertEqual(status, "completed")
        self.assertEqual(summary["shutdown"]["sim_temperature"], "verified_off")
        points = self.store.get_quality_points(rid)
        expected = set(itertools.product([30, 27], [0, 1], [0, -1],
                                         [2, 2.75, 3.5, 4.25, 5], [1, 2]))
        actual = {(p["setpoint_c"], p["light"], p["bias_V"],
                   round(math.log10(p["freq_Hz"]), 6), p["repeat"]) for p in points}
        self.assertEqual(actual, expected)
        self.assertEqual(len(points), len(expected))
        self.assertEqual(Counter(p["quality_flags"] for p in points),
                         {"OK": 48, "COMPLIANCE": 16, "OVERLOAD": 12, "OVERLOAD|COMPLIANCE": 4})
        for p in points:
            self.assertAlmostEqual(p["Y"], math.hypot(p["G"], p["B"]))
            self.assertEqual(p["overload"], p["Y"] > p["range_S"])
            self.assertEqual(p["trip"], abs(p["raw_I_A"]) >= p["limit_A"])
        result = self.cli("latest", "--flagged")
        self.assertEqual((result["total"], result["flagged"]), (80, 32))
        self.assertEqual(result["points"], [p for p in points if p["quality_flags"] != "OK"])

    def test_thresholds_and_negative_current(self):
        values = dict(admittance=1, range_s=1, current=-1, limit_a=1,
                      temp_c=30.1, setpoint_c=30, tolerance_c=0.1)
        self.assertEqual(quality_fields(**values)["quality_flags"], "COMPLIANCE")
        values.update(temp_c=29.9, current=0)
        self.assertEqual(quality_fields(**values)["quality_flags"], "OK")
        values.update(temp_c=29.89)
        self.assertEqual(quality_fields(**values)["quality_flags"], "TEMP_DEVIATION")
        values.update(temp_c=math.nan)
        with self.assertRaises(ValueError):
            quality_fields(**values)

    def test_fresh_temperature_and_multiple_flags(self):
        self.graph.groups["cycle"].for_values = "25"
        self.graph.groups["illumination"].for_values = "1"
        self.graph.groups["bias"].for_values = "-1"
        self.params.update(points=1, f_start=1e5)
        original = Driver.read_temperature
        temps = iter([26.0, 25.0])

        def read(dev, *, poll=False):
            row = original(dev, poll=poll)
            if not poll:
                row["temp_c"] = next(temps)
            return row

        with patch.object(Driver, "read_temperature", read):
            rid, _, _ = self.executor().execute(sim=True)
        first, second = self.store.get_quality_points(rid)
        self.assertEqual(first["quality_flags"], "OVERLOAD|COMPLIANCE|TEMP_DEVIATION")
        self.assertEqual((first["temp_c"], first["setpoint_c"], first["tolerance_c"]), (26, 25, 0.1))
        self.assertEqual(second["quality_flags"], "OVERLOAD|COMPLIANCE")
        self.assertEqual(second["temp_deviation"], 0)

    def test_partial_then_new_run(self):
        self.graph.groups["cycle"].for_values = "25"
        self.graph.groups["illumination"].for_values = "0"
        self.params.update(points=2, repeats=1)
        abort = threading.Event()
        save = self.store.save_sample

        def cancel(rid, stream, row):
            seq = save(rid, stream, row)
            if stream == "sweep" and row["bias_V"] == -1:
                abort.set()
            return seq

        with patch.object(self.store, "save_sample", side_effect=cancel), self.assertRaises(RuntimeError):
            self.executor().execute(sim=True, abort_event=abort)
        partial = self.cli("latest")
        self.assertEqual((partial["status"], partial["total"]), ("aborted", 3))
        self.assertEqual(partial["points"][-1]["series"], "partial_sweep")
        rid, _, _ = self.executor().execute(sim=True)
        self.assertNotEqual(rid, partial["run_id"])
        self.assertEqual(len(self.store.get_quality_points(rid)), 4)
        self.assertEqual(self.cli(partial["run_id"]), partial)

    def test_preflight_before_open_and_legacy_query(self):
        with patch("lablive.core.bench.resolve_devices") as resolve:
            with self.assertRaisesRegex(RuntimeError, "--sim"):
                self.executor().execute(sim=False)
            for name, value in (("limit_a", 0), ("range_s", -1), ("tolerance_c", -1),
                                ("f_start", 0), ("points", 0), ("repeats", 0), ("repeats", 1.5)):
                with self.subTest(name=name), patch.dict(self.params, {name: value}):
                    with self.assertRaises(RuntimeError):
                        self.executor().execute(sim=True)
            self.graph.groups["illumination"].for_values = "0,1.2"
            with self.assertRaisesRegex(RuntimeError, "조명"):
                self.executor().execute(sim=True)
            resolve.assert_not_called()
        self.store.create_run("old", "studio_flow")
        self.cli("old", expected=1)
