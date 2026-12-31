import json
import shutil
import sqlite3
import tempfile
import unittest
from pathlib import Path

from lablive.core.flow import FlowGraph
from lablive.core.group_library import GroupLibrary
from lablive.core.safety import LimitsStore
from lablive.core.store import LabStore


BASE = Path(__file__).resolve().parents[1] / "docs" / "upgrade-0.9.0b8"


class UpgradeBaselineTest(unittest.TestCase):
    def test_upgrade_copy(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = shutil.copytree(BASE, Path(tmp) / "home")
            self.check_copy(home)

    def check_copy(self, home):
        for name in ("workflow.json", "groups/Timing.v1.json", "limits.json"):
            self.assertEqual(json.loads((home / name).read_bytes()),
                             json.loads((BASE / name).read_bytes()))
        flow = FlowGraph.load_json(home / "workflow.json")
        group, root = GroupLibrary(home / "groups").load("Timing", 1)
        self.assertEqual(root, "sequence")
        self.assertEqual(group.to_dict()["nodes"], flow.to_dict()["nodes"])
        limits = LimitsStore(home / "limits.json").data
        self.assertIsNone(limits["admin_pin_hash"])
        self.assertEqual(limits["drivers"]["keithley2400"]["current_A"]["hard"], 1.0)

        db = home / "lablive.db"
        self.assertTrue(db.is_file())
        with sqlite3.connect(db) as conn:
            self.assertEqual(conn.execute("PRAGMA integrity_check").fetchall(), [("ok",)])
        conn.close()
        store = LabStore(db)
        self.assertEqual(store.get_run("sim-001")["status"], "completed")
        series, = store.get_series("sim-001")
        self.assertEqual(series["name"], "raw_live:bias1")
        self.assertEqual(series["columns"], ["set_V", "meas_V", "meas_I_A", "trip", "out_on"])
        self.assertEqual(series["rows"], [[1.0, 1.0, 6e-5, 0, 1]] * 553)
