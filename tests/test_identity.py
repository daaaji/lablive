"""장비 식별과 실행 전 점유 검사. 모의 드라이버만 사용한다."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from lablive.core.bench import load_bench, resolve_devices, save_bench
from lablive.core.bus import BusCancelledError, BusManager
from lablive.core.driver import DriverRegistry
from lablive.core.flow import FlowEngine, FlowGraph, FlowNode, WorkflowExecutor
from lablive.core.identity import MappingError, address_key, identity_keys
from lablive.core.modes import ModeRegistry
from lablive.core.safety import LimitsStore
from lablive.core.store import LabStore


class TestIdentity(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.path = self.root / "bench.yaml"
        self.reg = DriverRegistry().load_all()
        self.bm = BusManager()
        self.addCleanup(self.bm.close_all)
        self.a, self.b = "GPIB0::23::INSTR", "GPIB0::24::INSTR"
        self.roles = {"a": "source_meter", "b": "source_meter"}

    def resolve(self, bindings):
        return resolve_devices(self.roles, self.reg, self.bm, self.path, bindings=bindings, sim=True)

    def configure(self, first, second):
        save_bench(self.path, {"devices": {
            "a": {"driver": "keithley2400", "address": self.a, "physical_id": first},
            "b": {"driver": "keithley2400", "address": self.b, "physical_id": second},
        }})

    def test_preflight_driver_cannot_be_replaced_by_bench_alias(self):
        self.configure("first", "second")
        with patch.object(self.reg, "open_driver") as opened:
            with self.assertRaisesRegex(MappingError, "드라이버 불일치"):
                resolve_devices({"a": "source_meter"}, self.reg, self.bm, self.path,
                                expected_drivers={"a": "different_smu"}, sim=True)
            opened.assert_not_called()

    def test_duplicate_address_rejected_before_open(self):
        self.assertEqual(address_key("ASRL7::INSTR"), address_key("com7"))
        with patch.object(self.reg, "open_driver") as opened:
            with self.assertRaisesRegex(MappingError, "동일 주소"):
                self.resolve({"a": self.a, "b": "gpib::023"})
            opened.assert_not_called()

    def test_duplicate_serial_cannot_be_overridden_and_both_connections_close(self):
        self.configure("left", "right")
        opened = []
        original = self.reg.open_driver

        def tracked(*args, **kwargs):
            dev = original(*args, **kwargs)
            dev.idn = Mock(return_value="KEITHLEY,MODEL 2400,TEST123,REV1")
            dev.close = Mock(wraps=dev.close)
            dev.output = Mock()
            opened.append(dev)
            return dev

        with patch.object(self.reg, "open_driver", side_effect=tracked):
            with self.assertRaisesRegex(MappingError, "동일 물리 장비"):
                self.resolve({})
        self.assertEqual(len(opened), 2)
        for dev in opened:
            dev.output.assert_not_called()
            dev.close.assert_called_once()

    def test_manual_mapping_is_by_address_and_survives_alias_change(self):
        self.configure("bench-1", "BENCH-1")
        with patch.object(self.reg, "open_driver") as opened:
            with self.assertRaisesRegex(MappingError, "동일 물리 장비"):
                self.resolve({"a": self.b, "b": self.a})
            opened.assert_not_called()
        self.configure("bench-1", "bench-2")
        devs = self.resolve({"a": self.b, "b": self.a})
        for dev in devs.values():
            self.addCleanup(dev.close)
        self.assertEqual(devs["a"].physical_id, "manual:BENCH-2")
        self.assertEqual(devs["b"].physical_id, "manual:BENCH-1")

    def test_cli_manual_id_preserved_only_for_matching_address(self):
        from lablive.cli.platform import main
        from lablive import config

        args = ["--home", str(self.root), "bench", "set", "smu", "keithley2400"]
        with patch.object(config, "_home", None):
            self.assertEqual(main(args + [self.a, "--physical-id", "LEFT"]), 0)
            self.assertEqual(main(args + [self.a]), 0)
            self.assertEqual(load_bench(self.path)["devices"]["smu"]["physical_id"], "LEFT")
            self.assertEqual(main(args + [self.b]), 0)
            self.assertNotIn("physical_id", load_bench(self.path)["devices"]["smu"])

    def test_estop_during_idn_keeps_driver_in_shutdown_path(self):
        original = self.reg.open_driver
        opened = []

        def stop_before_query(*args, **kwargs):
            dev = original(*args, **kwargs)
            dev.safe_off = Mock(wraps=dev.safe_off)
            dev.close = Mock(wraps=dev.close)
            opened.append(dev)
            self.bm.emergency_cancel_all(latch=True)
            return dev

        with patch.object(self.reg, "open_driver", side_effect=stop_before_query):
            with self.assertRaises(BusCancelledError):
                self.resolve({"a": self.a, "b": self.b})
        self.assertEqual(len(opened), 1)
        opened[0].safe_off.assert_called_once()
        opened[0].close.assert_called_once()
        self.assertFalse(self.bm.pending_opens())

    def test_firmware_commas_preserve_serial_fingerprint(self):
        dev = Mock(address=self.a)
        dev.spec.name = "keithley2400"
        dev.idn.return_value = "KEITHLEY,MODEL 2400,TEST123,REV1"
        expected = identity_keys(dev, "", False, "smu")
        dev.idn.return_value += ",BUILD2,PATCH3"
        self.assertEqual(identity_keys(dev, "", False, "smu"), expected)

    def test_role_candidates_merge_equivalent_bench_and_scan_addresses(self):
        entries = [
            {"driver": "keithley2400", "address": addr, "roles": ["source_meter"]}
            for addr in ("GPIB24", self.b)
        ]
        for source in ("bench", "scan"):
            with self.subTest(source=source):
                devices = {"left": entries[0], "right": entries[1]} if source == "bench" else {}
                save_bench(self.path, {"devices": devices})
                with patch("lablive.core.bench.scan_all_buses", return_value=entries) as scan:
                    devs = resolve_devices({"smu": "source_meter"}, self.reg, self.bm, self.path, sim=True)
                self.addCleanup(devs["smu"].close)
                self.assertEqual(scan.call_count, int(source == "scan"))
                self.assertEqual(devs["smu"].address, "GPIB24")

    def test_serial_fingerprint_and_missing_serial(self):
        dev = Mock(address=self.a)
        dev.spec.name = "keithley2400"
        ids = []
        for serial in ("TEST001", "TEST002"):
            dev.idn.return_value = f"KEITHLEY,MODEL 2400,{serial},REV1"
            key, = identity_keys(dev, "", False, "smu")
            self.assertNotIn(serial, key)
            ids.append(key)
        self.assertNotEqual(*ids)
        for serial in ("", "0000", "N/A", "UNKNOWN"):
            dev.idn.return_value = f"KEITHLEY,MODEL 2400,{serial},REV1"
            with self.assertRaisesRegex(MappingError, "physical_id"):
                identity_keys(dev, "", False, "smu")
        dev.spec.name = "hioki3532"
        dev.idn.return_value = "HIOKI,3532,50,V01.01"
        with self.assertRaises(MappingError):
            identity_keys(dev, "", False, "lcr")
        self.assertEqual(identity_keys(dev, "LCR-A", False, "lcr"), ["manual:LCR-A"])

    def test_ambiguous_role_requires_explicit_address(self):
        self.configure("left", "right")
        with self.assertRaisesRegex(MappingError, "여러 대"):
            resolve_devices({"unknown": "source_meter"}, self.reg, self.bm, self.path, sim=True)

    def executor(self, driver, mode, params, addresses=("", "")):
        graph = FlowGraph("claims")
        for i, values in enumerate(params):
            graph.add_node(FlowNode(str(i), "instrument", f"device {i}", config={
                "driver": driver, "mode": mode, "params": values, "address": addresses[i],
            }))
        self.statuses = {}
        self.store = LabStore(self.root / "lab.db")
        return WorkflowExecutor(
            graph, FlowEngine(graph), self.reg, ModeRegistry().load_all(), self.store,
            LimitsStore(self.root / "limits.yaml"), self.path, status_callback=self.statuses.__setitem__,
        )

    def test_parallel_writers_mark_both_nodes_before_open(self):
        ex = self.executor("keithley2400", "dc_bias_hold", [{"voltage_v": 1}, {"voltage_v": 2}])
        with patch.object(self.reg, "open_driver") as opened:
            with self.assertRaisesRegex(RuntimeError, "제어 충돌"):
                ex.execute(sim=True, ack_warnings=True)
            opened.assert_not_called()
        self.assertEqual(set(self.statuses), {"0", "1"})

    def test_duplicate_physical_mapping_marks_both_nodes(self):
        self.configure("smu-one", "smu-one")
        ex = self.executor("keithley2400", "dc_bias_hold", [{}, {}], (self.a, self.b))
        with self.assertRaises(MappingError):
            ex.execute(sim=True, ack_warnings=True)
        self.assertEqual(set(self.statuses), {"0", "1"})
        self.assertTrue(all("중복 점유" in value for value in self.statuses.values()))

    def test_parallel_channels_require_driver_capability(self):
        ex = self.executor("agilent_dso6104a", "scope_capture", [{"channel": 1}, {"channel": 2}])
        with self.assertRaisesRegex(RuntimeError, "제어 충돌"):
            ex.execute(sim=True)
        self.reg.get("agilent_dso6104a").independent_channels = True
        rid, summary, status = ex.execute(sim=True)
        self.assertEqual((status, summary["nodes_run"]), ("completed", 2))
        self.assertIn("physical_id", self.store.get_run(rid)["instruments"]["agilent_dso6104a"])
        ex.graph.nodes["1"].config["params"]["channel"] = 1
        with self.assertRaisesRegex(RuntimeError, "제어 충돌"):
            ex.execute(sim=True)
        ex.graph.nodes["1"].step_order = 2
        self.assertEqual(ex.execute(sim=True)[2], "completed")
