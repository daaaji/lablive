"""ESTOP cancellation, latching, timeout, and bus-isolation regression tests (mock I/O only)."""
from __future__ import annotations

import threading
import time
import unittest

import lablive.core.bus as bus_mod
from lablive.core.bus import BusManager, BusWorker, Priority
from lablive.core.driver import DriverRegistry

# Resolve dynamically so the pre-fix test run still executes every assertion
# instead of aborting at module import time.
_BusCancelledError = getattr(bus_mod, "BusCancelledError", None)


class TestBusWorkerEstop(unittest.TestCase):
    def setUp(self) -> None:
        self.events: list[threading.Event] = []
        self.threads: list[threading.Thread] = []
        self.workers: list[BusWorker] = []
        self.bus_managers: list[BusManager] = []
        self.addCleanup(self._cleanup)

    def _event(self) -> threading.Event:
        ev = threading.Event()
        self.events.append(ev)
        return ev

    def _worker(self, key: str = "GPIB0") -> BusWorker:
        w = BusWorker(key)
        self.workers.append(w)
        return w

    def _bus_manager(self) -> BusManager:
        bm = BusManager()
        self.bus_managers.append(bm)
        return bm

    def _spawn(self, target, name: str) -> threading.Thread:
        t = threading.Thread(target=target, name=name, daemon=True)
        self.threads.append(t)
        t.start()
        return t

    def _cleanup(self) -> None:
        for ev in self.events:
            ev.set()
        for t in self.threads:
            if t.is_alive():
                t.join(timeout=2.0)
        for w in self.workers:
            w.close(timeout=2.0)
        for bm in self.bus_managers:
            bm.close_all()

    def _wait_queue_size(self, worker: BusWorker, expected: int, timeout: float = 2.0) -> None:
        deadline = time.monotonic() + timeout
        while worker._q.qsize() < expected:
            if time.monotonic() >= deadline:
                self.fail(
                    f"Timed out waiting for queue size >= {expected} (actual={worker._q.qsize()})"
                )
            time.sleep(0.001)

    def _wait_event(self, ev: threading.Event, label: str, timeout: float = 2.0) -> None:
        self.assertTrue(ev.wait(timeout=timeout), f"Timed out waiting for {label}")

    def _join(self, thread: threading.Thread, timeout: float = 3.0) -> None:
        thread.join(timeout=timeout)
        self.assertFalse(thread.is_alive(), f"Thread {thread.name} did not finish within {timeout}s")

    def test_emergency_cancel_blocks_queued_control_bulk_poll_on_normal_return(self) -> None:
        worker = self._worker("GPIB0")
        io_started = self._event()
        io_release = self._event()
        order: list[str] = []
        order_lock = threading.Lock()
        timings: dict[str, float] = {}
        results: dict[str, object] = {}
        errors: dict[str, BaseException] = {}

        def record(label: str) -> None:
            with order_lock:
                order.append(label)

        def in_flight() -> str:
            record("in_flight_start")
            io_started.set()
            io_release.wait(timeout=2.0)
            timings["io_end"] = time.monotonic()
            record("in_flight_end")
            return "ok"

        t_in_flight = self._spawn(
            lambda: results.__setitem__("in_flight", worker.submit(in_flight, Priority.CONTROL, "dev_a")),
            name="in-flight",
        )
        self._wait_event(io_started, "in_flight start")

        def run_submit(name: str, fn, priority: Priority, device_id: str) -> None:
            try:
                results[name] = worker.submit(fn, priority, device_id, timeout=3.0)
            except BaseException as exc:  # noqa: BLE001
                errors[name] = exc

        t_ctrl = self._spawn(
            lambda: run_submit("ctrl", lambda: record("queued_ctrl") or "re_enabled", Priority.CONTROL, "dev_a"),
            name="queued-ctrl",
        )
        t_bulk = self._spawn(
            lambda: run_submit("bulk", lambda: record("queued_bulk") or b"bulk", Priority.BULK, "dev_a"),
            name="queued-bulk",
        )
        t_poll = self._spawn(
            lambda: run_submit("poll", lambda: record("queued_poll") or "polled", Priority.POLL, "dev_a"),
            name="queued-poll",
        )
        self._wait_queue_size(worker, 3)

        timings["estop_req"] = time.monotonic()
        worker.emergency_cancel("dev_a")

        def emergency_off() -> str:
            timings["off_start"] = time.monotonic()
            record("emergency_off")
            return "off"

        def emergency_status() -> str:
            record("emergency_status")
            timings["status_done"] = time.monotonic()
            return "0"

        t_off = self._spawn(
            lambda: run_submit("off", emergency_off, Priority.EMERGENCY, "dev_a"),
            name="emergency-off",
        )
        self._wait_queue_size(worker, 4)
        t_status = self._spawn(
            lambda: run_submit("status", emergency_status, Priority.EMERGENCY, "dev_a"),
            name="emergency-status",
        )
        self._wait_queue_size(worker, 5)

        io_release.set()
        for t in (t_in_flight, t_ctrl, t_bulk, t_poll, t_off, t_status):
            self._join(t)

        self.assertEqual(order, ["in_flight_start", "in_flight_end", "emergency_off", "emergency_status"])
        self.assertIsNotNone(_BusCancelledError, "BusCancelledError is missing from lablive.core.bus")
        self.assertIsInstance(errors.get("ctrl"), _BusCancelledError)
        self.assertIsInstance(errors.get("bulk"), _BusCancelledError)
        self.assertNotIn("poll", errors)
        self.assertIsNone(results.get("poll"))
        self.assertEqual(results.get("off"), "off")
        self.assertEqual(results.get("status"), "0")
        self.assertLessEqual(timings["estop_req"], timings["io_end"])
        self.assertLessEqual(timings["io_end"], timings["off_start"])
        self.assertLessEqual(timings["off_start"], timings["status_done"])

    def test_estop_latch_blocks_new_normal_commands_but_allows_emergency(self) -> None:
        self.assertIsNotNone(_BusCancelledError, "BusCancelledError is missing from lablive.core.bus")
        worker = self._worker("GPIB0")
        self.assertTrue(hasattr(worker, "emergency_stop"), "BusWorker.emergency_stop is missing")
        self.assertTrue(hasattr(worker, "clear_emergency_stop"), "BusWorker.clear_emergency_stop is missing")

        io_started = self._event()
        io_release = self._event()
        executed: list[str] = []

        def in_flight() -> str:
            io_started.set()
            io_release.wait(timeout=2.0)
            return "done"

        t_in_flight = self._spawn(
            lambda: worker.submit(in_flight, Priority.CONTROL, "dev_a", timeout=3.0),
            name="in-flight-latch",
        )
        self._wait_event(io_started, "in_flight start")

        with worker.emergency_stop("dev_a", keep_latched=True):
            with self.assertRaises(_BusCancelledError):
                worker.submit(
                    lambda: executed.append("during_estop_ctrl"),
                    Priority.CONTROL,
                    "dev_a",
                    timeout=1.0,
                )
            io_release.set()
            self._join(t_in_flight)
            self.assertEqual(
                worker.submit(
                    lambda: executed.append("emergency_off") or "off",
                    Priority.EMERGENCY,
                    "dev_a",
                    timeout=2.0,
                ),
                "off",
            )
            self.assertEqual(
                worker.submit(
                    lambda: executed.append("emergency_status") or "0",
                    Priority.EMERGENCY,
                    "dev_a",
                    timeout=2.0,
                ),
                "0",
            )

        with self.assertRaises(_BusCancelledError):
            worker.submit(
                lambda: executed.append("post_estop_ctrl"),
                Priority.CONTROL,
                "dev_a",
                timeout=1.0,
            )
        self.assertIsNone(
            worker.submit(
                lambda: executed.append("post_estop_poll") or "polled",
                Priority.POLL,
                "dev_a",
                timeout=1.0,
            )
        )
        self.assertEqual(
            worker.submit(
                lambda: executed.append("post_estop_status") or "0",
                Priority.EMERGENCY,
                "dev_a",
                timeout=1.0,
            ),
            "0",
        )
        self.assertEqual(executed, ["emergency_off", "emergency_status", "post_estop_status"])

        worker.clear_emergency_stop("dev_a")
        self.assertEqual(
            worker.submit(lambda: "resumed", Priority.CONTROL, "dev_a", timeout=1.0),
            "resumed",
        )

    def test_estop_waits_for_in_flight_io_after_caller_timeout_and_transport_timeout(self) -> None:
        self.assertIsNotNone(_BusCancelledError, "BusCancelledError is missing from lablive.core.bus")
        worker = self._worker("GPIB0")
        self.assertTrue(hasattr(worker, "emergency_stop"), "BusWorker.emergency_stop is missing")

        io_started = self._event()
        io_release = self._event()
        off_started = self._event()
        order: list[str] = []
        order_lock = threading.Lock()
        timings: dict[str, float] = {}
        results: dict[str, object] = {}
        errors: dict[str, BaseException] = {}

        def record(label: str) -> None:
            with order_lock:
                order.append(label)

        def slow_timeout_io() -> None:
            record("in_flight_start")
            io_started.set()
            io_release.wait(timeout=2.0)
            timings["io_timeout_end"] = time.monotonic()
            record("in_flight_timeout")
            raise TimeoutError("transport timeout")

        with self.assertRaises(TimeoutError):
            worker.submit(slow_timeout_io, Priority.CONTROL, "dev_a", timeout=0.05)

        self._wait_event(io_started, "slow_timeout_io start")

        def run_submit(name: str, fn, priority: Priority, device_id: str) -> None:
            try:
                results[name] = worker.submit(fn, priority, device_id, timeout=3.0)
            except BaseException as exc:  # noqa: BLE001
                errors[name] = exc

        t_ctrl = self._spawn(
            lambda: run_submit("ctrl", lambda: record("queued_ctrl"), Priority.CONTROL, "dev_a"),
            name="timeout-queued-ctrl",
        )
        t_bulk = self._spawn(
            lambda: run_submit("bulk", lambda: record("queued_bulk"), Priority.BULK, "dev_a"),
            name="timeout-queued-bulk",
        )
        t_poll = self._spawn(
            lambda: run_submit("poll", lambda: record("queued_poll") or "polled", Priority.POLL, "dev_a"),
            name="timeout-queued-poll",
        )
        self._wait_queue_size(worker, 3)

        def estop_seq() -> None:
            timings["estop_req"] = time.monotonic()
            with worker.emergency_stop("dev_a", keep_latched=True):
                results["off"] = worker.submit(
                    lambda: (
                        timings.__setitem__("off_start", time.monotonic()),
                        off_started.set(),
                        record("emergency_off"),
                        "off",
                    )[-1],
                    Priority.EMERGENCY,
                    "dev_a",
                    timeout=3.0,
                )
                results["status"] = worker.submit(
                    lambda: (
                        record("emergency_status"),
                        timings.__setitem__("status_done", time.monotonic()),
                        "0",
                    )[-1],
                    Priority.EMERGENCY,
                    "dev_a",
                    timeout=3.0,
                )

        t_estop = self._spawn(estop_seq, name="timeout-estop")
        self._wait_queue_size(worker, 4)
        self.assertFalse(off_started.wait(timeout=0.05), "EMERGENCY OFF started before in-flight I/O ended")

        io_release.set()
        for t in (t_ctrl, t_bulk, t_poll, t_estop):
            self._join(t)

        self.assertEqual(order, ["in_flight_start", "in_flight_timeout", "emergency_off", "emergency_status"])
        self.assertIsInstance(errors.get("ctrl"), _BusCancelledError)
        self.assertIsInstance(errors.get("bulk"), _BusCancelledError)
        self.assertNotIn("poll", errors)
        self.assertIsNone(results.get("poll"))
        self.assertEqual(results.get("off"), "off")
        self.assertEqual(results.get("status"), "0")
        self.assertLessEqual(timings["estop_req"], timings["io_timeout_end"])
        self.assertLessEqual(timings["io_timeout_end"], timings["off_start"])
        self.assertLessEqual(timings["off_start"], timings["status_done"])

    def test_device_scoped_estop_isolates_other_device_on_shared_bus(self) -> None:
        self.assertIsNotNone(_BusCancelledError, "BusCancelledError is missing from lablive.core.bus")
        worker = self._worker("GPIB0")
        self.assertTrue(hasattr(worker, "emergency_stop"), "BusWorker.emergency_stop is missing")

        io_started = self._event()
        io_release = self._event()
        executed: list[str] = []
        exec_lock = threading.Lock()
        results: dict[str, object] = {}
        errors: dict[str, BaseException] = {}

        def record(label: str) -> str:
            with exec_lock:
                executed.append(label)
            return label

        t_in_flight = self._spawn(
            lambda: worker.submit(
                lambda: (io_started.set(), io_release.wait(timeout=2.0), record("a_in_flight"))[-1],
                Priority.CONTROL,
                "dev_a",
                timeout=3.0,
            ),
            name="iso-in-flight",
        )
        self._wait_event(io_started, "dev_a in-flight start")

        def run_submit(name: str, fn, priority: Priority, device_id: str) -> None:
            try:
                results[name] = worker.submit(fn, priority, device_id, timeout=3.0)
            except BaseException as exc:  # noqa: BLE001
                errors[name] = exc

        t_a_ctrl = self._spawn(
            lambda: run_submit("a_ctrl", lambda: record("a_ctrl"), Priority.CONTROL, "dev_a"),
            name="iso-a-ctrl",
        )
        t_a_bulk = self._spawn(
            lambda: run_submit("a_bulk", lambda: record("a_bulk"), Priority.BULK, "dev_a"),
            name="iso-a-bulk",
        )
        t_a_poll = self._spawn(
            lambda: run_submit("a_poll", lambda: record("a_poll"), Priority.POLL, "dev_a"),
            name="iso-a-poll",
        )
        t_b_ctrl = self._spawn(
            lambda: run_submit("b_ctrl", lambda: record("b_ctrl"), Priority.CONTROL, "dev_b"),
            name="iso-b-ctrl",
        )
        t_b_poll = self._spawn(
            lambda: run_submit("b_poll", lambda: record("b_poll"), Priority.POLL, "dev_b"),
            name="iso-b-poll",
        )
        self._wait_queue_size(worker, 5)

        t_b_new = None
        with worker.emergency_stop("dev_a", keep_latched=True):
            with self.assertRaises(_BusCancelledError):
                worker.submit(lambda: record("a_new_ctrl"), Priority.CONTROL, "dev_a", timeout=1.0)
            t_b_new = self._spawn(
                lambda: run_submit("b_new_ctrl", lambda: record("b_new_ctrl"), Priority.CONTROL, "dev_b"),
                name="iso-b-new-ctrl",
            )
            self._wait_queue_size(worker, 6)
            t_a_off = self._spawn(
                lambda: run_submit("a_off", lambda: record("a_off"), Priority.EMERGENCY, "dev_a"),
                name="iso-a-off",
            )
            self._wait_queue_size(worker, 7)
            io_release.set()
            for t in (t_in_flight, t_a_ctrl, t_a_bulk, t_a_poll, t_b_ctrl, t_b_poll, t_b_new, t_a_off):
                self._join(t)

        self.assertIsInstance(errors.get("a_ctrl"), _BusCancelledError)
        self.assertIsInstance(errors.get("a_bulk"), _BusCancelledError)
        self.assertNotIn("a_poll", errors)
        self.assertIsNone(results.get("a_poll"))
        self.assertEqual(results.get("a_off"), "a_off")
        self.assertEqual(results.get("b_ctrl"), "b_ctrl")
        self.assertEqual(results.get("b_new_ctrl"), "b_new_ctrl")
        self.assertEqual(results.get("b_poll"), "b_poll")
        self.assertNotIn("a_ctrl", executed)
        self.assertNotIn("a_bulk", executed)
        self.assertNotIn("a_poll", executed)
        self.assertNotIn("a_new_ctrl", executed)
        self.assertIn("a_off", executed)
        self.assertIn("b_ctrl", executed)
        self.assertIn("b_new_ctrl", executed)
        self.assertIn("b_poll", executed)

    def test_global_estop_cancels_all_devices_on_shared_bus(self) -> None:
        self.assertIsNotNone(_BusCancelledError, "BusCancelledError is missing from lablive.core.bus")
        worker = self._worker("GPIB0")
        self.assertTrue(hasattr(worker, "emergency_stop"), "BusWorker.emergency_stop is missing")

        io_started = self._event()
        io_release = self._event()
        executed: list[str] = []
        exec_lock = threading.Lock()
        results: dict[str, object] = {}
        errors: dict[str, BaseException] = {}

        def record(label: str) -> str:
            with exec_lock:
                executed.append(label)
            return label

        t_in_flight = self._spawn(
            lambda: worker.submit(
                lambda: (io_started.set(), io_release.wait(timeout=2.0), record("in_flight"))[-1],
                Priority.CONTROL,
                "dev_a",
                timeout=3.0,
            ),
            name="global-in-flight",
        )
        self._wait_event(io_started, "global in-flight start")

        def run_submit(name: str, fn, priority: Priority, device_id: str) -> None:
            try:
                results[name] = worker.submit(fn, priority, device_id, timeout=3.0)
            except BaseException as exc:  # noqa: BLE001
                errors[name] = exc

        t_a_ctrl = self._spawn(
            lambda: run_submit("a_ctrl", lambda: record("a_ctrl"), Priority.CONTROL, "dev_a"),
            name="global-a-ctrl",
        )
        t_b_ctrl = self._spawn(
            lambda: run_submit("b_ctrl", lambda: record("b_ctrl"), Priority.CONTROL, "dev_b"),
            name="global-b-ctrl",
        )
        t_b_poll = self._spawn(
            lambda: run_submit("b_poll", lambda: record("b_poll"), Priority.POLL, "dev_b"),
            name="global-b-poll",
        )
        self._wait_queue_size(worker, 3)

        with worker.emergency_stop(None, keep_latched=True):
            with self.assertRaises(_BusCancelledError):
                worker.submit(lambda: record("a_new_ctrl"), Priority.CONTROL, "dev_a", timeout=1.0)
            with self.assertRaises(_BusCancelledError):
                worker.submit(lambda: record("b_new_ctrl"), Priority.CONTROL, "dev_b", timeout=1.0)
            t_a_off = self._spawn(
                lambda: run_submit("a_off", lambda: record("a_off"), Priority.EMERGENCY, "dev_a"),
                name="global-a-off",
            )
            t_b_off = self._spawn(
                lambda: run_submit("b_off", lambda: record("b_off"), Priority.EMERGENCY, "dev_b"),
                name="global-b-off",
            )
            self._wait_queue_size(worker, 5)
            io_release.set()
            for t in (t_in_flight, t_a_ctrl, t_b_ctrl, t_b_poll, t_a_off, t_b_off):
                self._join(t)

        self.assertIsInstance(errors.get("a_ctrl"), _BusCancelledError)
        self.assertIsInstance(errors.get("b_ctrl"), _BusCancelledError)
        self.assertNotIn("b_poll", errors)
        self.assertIsNone(results.get("b_poll"))
        self.assertEqual(results.get("a_off"), "a_off")
        self.assertEqual(results.get("b_off"), "b_off")
        self.assertEqual(executed[0], "in_flight")
        self.assertCountEqual(executed[1:], ["a_off", "b_off"])

    def test_k2400_sim_safe_off_estop_latches_while_toggle_off_allows_resume(self) -> None:
        self.assertIsNotNone(_BusCancelledError, "BusCancelledError is missing from lablive.core.bus")
        bm = self._bus_manager()
        reg = DriverRegistry().load_all()
        dev = reg.open_driver("keithley2400", "GPIB0::24::INSTR", bm, sim=True)
        self.addCleanup(dev.close)

        self.assertTrue(dev.safe_off(reason="user_toggle_off"))
        self.assertTrue(dev.output(True))

        self.assertTrue(dev.safe_off(reason="estop"))
        with self.assertRaises(_BusCancelledError):
            dev.output(True)
        self.assertFalse(dev.output_is_on(priority=Priority.EMERGENCY))

        dev.transport.worker.clear_emergency_stop(dev.device_id)
        self.assertTrue(dev.output(True))

    def test_active_workflow_executor_estop_cancels_queued_and_blocks_manual_toggle(self) -> None:
        from lablive.core.flow import FlowEngine, FlowGraph, WorkflowExecutor

        self.assertIsNotNone(_BusCancelledError, "BusCancelledError is missing from lablive.core.bus")
        bm = self._bus_manager()
        reg = DriverRegistry().load_all()
        dev = reg.open_driver("keithley2400", "GPIB0::24::INSTR", bm, sim=True)
        self.addCleanup(dev.close)
        worker = dev.transport.worker

        graph = FlowGraph(name="estop_test")
        ex = WorkflowExecutor(
            graph=graph,
            engine=FlowEngine(graph),
            driver_registry=reg,
            mode_registry=None,
            store=None,
            limits=None,
            bench_path="bench.yaml",
            log=lambda _m: None,
        )
        with ex._dev_lock:
            ex._active_bus_manager = bm
            ex._active_devices = {"keithley2400": dev}
            ex._output_state = {"keithley2400": True}
            ex._manual_control_ready = True

        io_started = self._event()
        io_release = self._event()
        executed: list[str] = []
        results: dict[str, object] = {}
        errors: dict[str, BaseException] = {}

        t_in_flight = self._spawn(
            lambda: worker.submit(
                lambda: (io_started.set(), io_release.wait(timeout=2.0), "done")[-1],
                Priority.CONTROL,
                dev.device_id,
                timeout=3.0,
            ),
            name="wf-in-flight",
        )
        self._wait_event(io_started, "wf in-flight start")

        def run_queued_on() -> None:
            try:
                results["queued_on"] = dev.output(True)
                executed.append("queued_on")
            except BaseException as exc:  # noqa: BLE001
                errors["queued_on"] = exc

        t_queued = self._spawn(run_queued_on, name="wf-queued-on")
        self._wait_queue_size(worker, 1)

        ex.latch_emergency_stop()
        t_estop = self._spawn(
            lambda: results.__setitem__("estop", ex.emergency_stop()),
            name="wf-estop",
        )
        self._wait_queue_size(worker, 2)

        io_release.set()
        for t in (t_in_flight, t_queued, t_estop):
            self._join(t)

        self.assertIsInstance(errors.get("queued_on"), _BusCancelledError)
        self.assertEqual(executed, [])
        self.assertEqual(results.get("estop"), [("keithley2400", "GPIB0::24::INSTR", "verified_off")])
        self.assertFalse(ex.set_device_output("keithley2400", True))
        self.assertFalse(dev.output_is_on(priority=Priority.EMERGENCY))

    def test_active_recipe_runner_estop_cancels_queued_and_latches_worker(self) -> None:
        from lablive.core.recipe import RecipeRunner

        self.assertIsNotNone(_BusCancelledError, "BusCancelledError is missing from lablive.core.bus")
        bm = self._bus_manager()
        reg = DriverRegistry().load_all()
        dev = reg.open_driver("keithley2400", "GPIB0::24::INSTR", bm, sim=True)
        self.addCleanup(dev.close)
        worker = dev.transport.worker

        runner = RecipeRunner(reg, None, None, "bench.yaml", log=lambda _m: None)
        with runner._active_lock:
            runner._active_bus_manager = bm
            runner._active_devices = {"smu": dev}

        io_started = self._event()
        io_release = self._event()
        results: dict[str, object] = {}
        errors: dict[str, BaseException] = {}

        t_in_flight = self._spawn(
            lambda: worker.submit(
                lambda: (io_started.set(), io_release.wait(timeout=2.0), "done")[-1],
                Priority.CONTROL,
                dev.device_id,
                timeout=3.0,
            ),
            name="rec-in-flight",
        )
        self._wait_event(io_started, "recipe in-flight start")

        def run_queued_on() -> None:
            try:
                results["queued_on"] = dev.output(True)
            except BaseException as exc:  # noqa: BLE001
                errors["queued_on"] = exc

        t_queued = self._spawn(run_queued_on, name="rec-queued-on")
        self._wait_queue_size(worker, 1)

        runner.latch_emergency_stop()
        t_estop = self._spawn(
            lambda: results.__setitem__("estop", runner.emergency_stop()),
            name="rec-estop",
        )
        self._wait_queue_size(worker, 2)

        io_release.set()
        for t in (t_in_flight, t_queued, t_estop):
            self._join(t)

        self.assertIsInstance(errors.get("queued_on"), _BusCancelledError)
        self.assertEqual(results.get("estop"), [("keithley2400", "GPIB0::24::INSTR", "verified_off")])
        with self.assertRaises(_BusCancelledError):
            dev.output(True)
        self.assertFalse(dev.output_is_on(priority=Priority.EMERGENCY))

    def test_worker_close_wakes_queued_submitters_with_runtime_error(self) -> None:
        worker = self._worker("GPIB0")
        io_started = self._event()
        io_release = self._event()
        errors: dict[str, BaseException] = {}
        executed: list[str] = []

        t_in_flight = self._spawn(
            lambda: worker.submit(
                lambda: (io_started.set(), io_release.wait(timeout=2.0), "done")[-1],
                Priority.CONTROL,
                "dev_a",
                timeout=3.0,
            ),
            name="close-in-flight",
        )
        self._wait_event(io_started, "close in-flight start")

        def run_submit(name: str, priority: Priority) -> None:
            try:
                worker.submit(lambda: executed.append(name), priority, "dev_a", timeout=3.0)
            except BaseException as exc:  # noqa: BLE001
                errors[name] = exc

        t_ctrl = self._spawn(lambda: run_submit("ctrl", Priority.CONTROL), name="close-ctrl")
        t_em = self._spawn(lambda: run_submit("em", Priority.EMERGENCY), name="close-em")
        self._wait_queue_size(worker, 2)

        t_close = self._spawn(lambda: worker.close(timeout=3.0), name="close-call")
        deadline = time.monotonic() + 2.0
        while not worker._closed:
            if time.monotonic() >= deadline:
                self.fail("Timed out waiting for worker._closed")
            time.sleep(0.001)

        io_release.set()
        for t in (t_in_flight, t_ctrl, t_em, t_close):
            self._join(t)

        self.assertEqual(executed, [])
        self.assertIsInstance(errors.get("ctrl"), RuntimeError)
        self.assertIsInstance(errors.get("em"), RuntimeError)
        self.assertFalse(worker._thread.is_alive())

    def test_pre_start_estop_prevents_smu_iv_output_on_and_workflow_start(self) -> None:
        import tempfile
        from pathlib import Path
        from lablive.core.flow import FlowEngine, WorkflowExecutor, preset_bias_cf_flow
        from lablive.core.modes import ModeRegistry
        from lablive.core.recipe import RecipeRegistry, RecipeRunner, RunAbortedError
        from lablive.core.safety import LimitsStore
        from lablive.core.store import LabStore

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            store = LabStore(root / "lablive.db")
            limits = LimitsStore(root / "limits.yaml")
            bench_path = root / "bench.yaml"
            reg = DriverRegistry().load_all()
            rec_reg = RecipeRegistry().load_all()
            smu_iv = rec_reg.create("smu_iv")

            from unittest.mock import Mock
            reg.open_driver = Mock(side_effect=AssertionError("unexpected device open"))

            runner = RecipeRunner(reg, store, limits, bench_path, log=lambda _m: None)
            runner.latch_emergency_stop()
            with self.assertRaises(RunAbortedError):
                runner.execute(smu_iv, raw_params={"points": 3}, sim=True)
            reg.open_driver.assert_not_called()

            graph = preset_bias_cf_flow()
            ex = WorkflowExecutor(
                graph=graph,
                engine=FlowEngine(graph),
                driver_registry=reg,
                mode_registry=ModeRegistry().load_all(),
                store=store,
                limits=limits,
                bench_path=bench_path,
                log=lambda _m: None,
            )
            ex.emergency_stop()
            with self.assertRaisesRegex(RuntimeError, "실행 중단 요청됨"):
                ex.execute(sim=True, ack_warnings=True)
            reg.open_driver.assert_not_called()
            ex.emergency_stop()
            self.assertFalse(ex._estop_active)

    def test_resolve_devices_partial_open_estop_turns_off_opened_device(self) -> None:
        import tempfile
        from pathlib import Path
        from lablive.core.recipe import RecipeRegistry, RecipeRunner, RunAbortedError
        from lablive.core.safety import LimitsStore
        from lablive.core.store import LabStore

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            store = LabStore(root / "lablive.db")
            limits = LimitsStore(root / "limits.yaml")
            bench_path = root / "bench.yaml"
            reg = DriverRegistry().load_all()
            rec_reg = RecipeRegistry().load_all()
            smu_iv = rec_reg.create("smu_iv")

            first_opened = self._event()
            release_second = self._event()
            closed_addrs: list[str] = []
            safe_off_addrs: list[str] = []
            orig_open = reg.open_driver

            def gated_open(drv_name, addr, *args, **kwargs):
                if drv_name == "newport1936":
                    first_opened.set()
                    release_second.wait(timeout=2.0)
                dev = orig_open(drv_name, addr, *args, **kwargs)
                orig_safe_off = dev.safe_off
                orig_close = dev.close

                def wrapped_safe_off(*a, **kw):
                    safe_off_addrs.append(f"{drv_name}@{addr}")
                    return orig_safe_off(*a, **kw)

                def wrapped_close():
                    closed_addrs.append(f"{drv_name}@{addr}")
                    return orig_close()

                dev.safe_off = wrapped_safe_off
                dev.close = wrapped_close
                return dev

            reg.open_driver = gated_open
            runner = RecipeRunner(reg, store, limits, bench_path, log=lambda _m: None)
            abort_evt = self._event()
            run_err: dict[str, BaseException] = {}

            def run_recipe() -> None:
                try:
                    runner.execute(smu_iv, raw_params={"points": 3}, sim=True, abort_event=abort_evt)
                except BaseException as exc:  # noqa: BLE001
                    run_err["err"] = exc

            t_run = self._spawn(run_recipe, name="partial-open-run")
            self._wait_event(first_opened, "first device opened before second")

            abort_evt.set()
            estop_results = runner.emergency_stop()
            self.assertEqual(estop_results, [("keithley2400", "GPIB0::24::INSTR", "verified_off")])

            release_second.set()
            self._join(t_run)

            self.assertIsInstance(run_err.get("err"), RunAbortedError)
            self.assertEqual(
                safe_off_addrs,
                ["keithley2400@GPIB0::24::INSTR", "newport1936@SIM-PM"],
            )
            self.assertIn("keithley2400@GPIB0::24::INSTR", closed_addrs)
            self.assertIn("newport1936@SIM-PM", closed_addrs)

    def test_concurrent_finally_and_repeated_estop_single_safe_off_no_hang(self) -> None:
        from lablive.core.recipe import RecipeRunner

        bm = self._bus_manager()
        reg = DriverRegistry().load_all()
        dev = reg.open_driver("keithley2400", "GPIB0::24::INSTR", bm, sim=True)
        self.addCleanup(dev.close)

        entered_safe_off = self._event()
        release_safe_off = self._event()
        safe_off_calls = 0
        count_lock = threading.Lock()
        orig_safe_off = dev.safe_off

        def slow_safe_off(*args, **kwargs):
            nonlocal safe_off_calls
            with count_lock:
                safe_off_calls += 1
            entered_safe_off.set()
            release_safe_off.wait(timeout=2.0)
            return orig_safe_off(*args, **kwargs)

        dev.safe_off = slow_safe_off
        runner = RecipeRunner(reg, None, None, "bench.yaml", log=lambda _m: None)
        with runner._active_lock:
            runner._active_bus_manager = bm
            runner._active_devices = {"smu": dev}

        results: dict[str, object] = {}
        t_estop1 = self._spawn(
            lambda: results.__setitem__("e1", runner.emergency_stop()),
            name="dup-estop-1",
        )
        self._wait_event(entered_safe_off, "safe_off entered")

        t_estop2 = self._spawn(
            lambda: results.__setitem__("e2", runner.emergency_stop()),
            name="dup-estop-2",
        )
        t_fin = self._spawn(
            lambda: results.__setitem__("fin", runner._shutdown_active_devices("completed", close_after=True)),
            name="dup-finally",
        )

        release_safe_off.set()
        for t in (t_estop1, t_estop2, t_fin):
            self._join(t)

        expected = [("keithley2400", "GPIB0::24::INSTR", "verified_off")]
        self.assertEqual(safe_off_calls, 1)
        self.assertEqual(results.get("e1"), expected)
        self.assertEqual(results.get("e2"), expected)
        self.assertEqual(results.get("fin"), expected)
        self.assertFalse(dev.transport.worker._thread.is_alive())

    def test_final_shutdown_blocks_new_and_in_progress_toggles(self) -> None:
        from lablive.core.flow import FlowEngine, FlowGraph, WorkflowExecutor

        graph = FlowGraph(name="shutdown")
        reg = DriverRegistry().load_all()
        ex = WorkflowExecutor(graph, FlowEngine(graph), reg, None, None, None, "bench.yaml")
        bm = self._bus_manager()
        fast = reg.open_driver("keithley2400", "GPIB0::24::INSTR", bm, sim=True)
        slow = reg.open_driver("agilent81110a", "GPIB1::10::INSTR", bm, sim=True)
        ex._active_bus_manager = bm
        ex._active_devices = {"keithley2400": fast, "pulser": slow}
        ex._manual_control_ready = True
        entered, resume, off, release = (self._event() for _ in range(4))
        original_on, fast_off, slow_off = fast.output, fast.safe_off, slow.safe_off
        cancelled = self._event()

        def delayed_on(on):
            entered.set()
            resume.wait(5)
            return original_on(on)

        def toggle():
            try:
                ex.set_device_output("keithley2400", True)
            except bus_mod.BusCancelledError:
                cancelled.set()

        def finish_fast(reason):
            result = fast_off(reason=reason)
            off.set()
            return result

        def finish_slow(reason):
            release.wait(5)
            return slow_off(reason=reason)

        fast.output, fast.safe_off, slow.safe_off = delayed_on, finish_fast, finish_slow
        pending = self._spawn(toggle, "toggle")
        self._wait_event(entered, "manual ON")
        cleanup = self._spawn(lambda: ex._shutdown_active_devices("completed", True), "cleanup")
        self._wait_event(off, "fast device OFF")
        resume.set()
        self._join(pending)
        self.assertTrue(cancelled.is_set())
        self.assertFalse(ex.set_device_output("keithley2400", True))
        self.assertFalse(fast.output_is_on(priority=Priority.EMERGENCY))
        late = ex.latch_emergency_stop()
        release.set()
        self._join(cleanup)
        self.assertEqual(len(late.shutdown()), 2)
        self.assertFalse(ex._estop_active)

    def test_discovery_stops_unowned_bus_while_active_shutdown_waits(self) -> None:
        from lablive.core.bench import emergency_shutdown
        from lablive.core.recipe import RecipeRunner

        reg = DriverRegistry().load_all()
        bm = self._bus_manager()
        active = reg.open_driver("keithley2400", "GPIB1::24::INSTR", bm, sim=True)
        runner = RecipeRunner(reg, None, None, "bench.yaml")
        runner._active_bus_manager = bm
        runner._active_devices = {"smu": active}
        self.assertTrue(bm.reserve_open("gpib1::11::instr"))
        entered, release, stopped = (self._event() for _ in range(3))
        original_open, original_off = reg.open_driver, active.safe_off
        opened = []

        def slow_off(reason):
            entered.set()
            release.wait(5)
            return original_off(reason=reason)

        def track_open(name, addr, *args, **kwargs):
            opened.append(addr)
            dev = original_open(name, addr, *args, **kwargs)
            if name == "agilent81110a":
                off = dev.safe_off

                def track_off(reason):
                    result = off(reason=reason)
                    stopped.set()
                    return result

                dev.safe_off = track_off
            return dev

        active.safe_off, reg.open_driver = slow_off, track_open
        request = runner.latch_emergency_stop()
        self.assertFalse(bm.reserve_open("COM8"))
        results = []
        thread = self._spawn(lambda: results.extend(emergency_shutdown(reg, True, request)), "discovery")
        self._wait_event(entered, "active shutdown")
        self._wait_event(stopped, "independent pulser OFF")
        self.assertIn("GPIB0::24::INSTR", opened)
        release.set()
        self._join(thread)
        self.assertIn(("keithley2400", active.address, "verified_off"), results)
        self.assertIn(("활성 장비", "GPIB1::11::INSTR", "unverified"), results)
        runner._shutdown_active_devices("aborted", True)
        request.shutdown()
        self.assertFalse(runner._estop_active)

    def test_shared_bus_probes_and_off_follow_active_shutdown(self) -> None:
        from unittest.mock import Mock, patch
        from lablive.core.bench import EstopRequest, SIM_DEVICES, emergency_shutdown

        reg = DriverRegistry().load_all()
        smu, pulser = SIM_DEVICES[0], SIM_DEVICES[2]
        other = "GPIB1::10::INSTR"
        reserved = "GPIB0::11::INSTR"
        entered, release, independent_off = (self._event() for _ in range(3))
        actions = []
        rm = Mock()
        rm.list_resources.side_effect = lambda pattern: (
            [smu["address"], pulser["address"], reserved, other] if pattern.startswith("GPIB") else []
        )

        def probe(addr):
            actions.append(("probe", addr))
            inst = Mock()
            inst.query.return_value = pulser["idn"]
            return inst

        def active_shutdown():
            entered.set()
            release.wait(5)
            actions.append(("finished", smu["address"]))
            return [("keithley2400", smu["address"], "verified_off")]

        def open_fake(name, addr, bm, sim):
            actions.append(("open", addr))
            dev = Mock(address=addr)
            dev.spec.name = name
            dev.last_safe_off_status = "verified_off"

            def off(reason):
                actions.append((reason, addr))
                if addr == other:
                    independent_off.set()
                return True

            dev.safe_off.side_effect = off
            return dev

        rm.open_resource.side_effect = probe
        request = EstopRequest({smu["address"], reserved}, active_shutdown)
        results = []
        with patch("lablive.gpibdev._open_rm", return_value=rm), \
             patch("lablive.core.bench._scan_serial", return_value=[]), \
             patch.object(reg, "open_driver", side_effect=open_fake):
            thread = self._spawn(lambda: results.extend(emergency_shutdown(reg, False, request)), "mock-visa")
            try:
                self._wait_event(entered, "active GPIB0 shutdown")
                self._wait_event(independent_off, "GPIB1 OFF")
                self.assertEqual(actions, [("probe", other), ("open", other), ("estop", other)])
            finally:
                release.set()
                self._join(thread)
        self.assertEqual(actions[3:], [
            ("finished", smu["address"]), ("probe", pulser["address"]),
            ("open", pulser["address"]), ("estop", pulser["address"]),
        ])
        self.assertIn(("활성 장비", reserved, "unverified"), results)

    def test_open_timeout_keeps_shared_bus_unprobed(self) -> None:
        from unittest.mock import Mock
        from lablive.core.bench import emergency_shutdown
        from lablive.core.recipe import RecipeRunner

        reg = DriverRegistry().load_all()
        reg.match_idn = Mock(wraps=reg.match_idn)
        bm = self._bus_manager()
        runner = RecipeRunner(reg, None, None, "bench.yaml")
        runner._active_bus_manager = bm
        ready = Mock()
        ready.wait.return_value = False
        self.assertTrue(bm.reserve_open("GPIB0::24::INSTR", ready))
        results = emergency_shutdown(reg, True, runner.latch_emergency_stop())
        ready.wait.assert_called_once_with(timeout=5.0)
        self.assertIn(("연결 대기 시간 초과", "GPIB0", "unverified"), results)
        self.assertFalse(any("HP81110A" in call.args[0] for call in reg.match_idn.call_args_list))
        bm.finish_open(ready)
        self.assertEqual(bm.pending_opens(), ())

    def test_rerun_succeeds_after_estop_cleanup(self) -> None:
        import tempfile
        from pathlib import Path
        from lablive.core.recipe import RecipeRegistry, RecipeRunner, RunAbortedError
        from lablive.core.safety import LimitsStore
        from lablive.core.store import LabStore

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            store = LabStore(root / "lablive.db")
            limits = LimitsStore(root / "limits.yaml")
            bench_path = root / "bench.yaml"
            reg = DriverRegistry().load_all()
            rec_reg = RecipeRegistry().load_all()
            smu_iv = rec_reg.create("smu_iv")

            runner1 = RecipeRunner(reg, store, limits, bench_path, log=lambda _m: None)
            abort_evt = self._event()
            abort_evt.set()
            runner1.latch_emergency_stop()
            with self.assertRaises(RunAbortedError):
                runner1.execute(smu_iv, raw_params={"points": 3}, sim=True, abort_event=abort_evt)

            runner1.emergency_stop()
            _rid, summary, status = runner1.execute(
                smu_iv, raw_params={"points": 3}, sim=True, abort_event=self._event()
            )
            self.assertEqual(status, "completed")
            self.assertEqual(summary.get("points"), 3)

    def test_emergency_stop_runs_independently_per_physical_bus(self) -> None:
        from lablive.core.recipe import RecipeRunner

        bm = self._bus_manager()
        reg = DriverRegistry().load_all()
        dev_bus0 = reg.open_driver("keithley2400", "GPIB0::24::INSTR", bm, sim=True)
        dev_bus1 = reg.open_driver("agilent81110a", "GPIB1::10::INSTR", bm, sim=True)
        self.addCleanup(dev_bus0.close)
        self.addCleanup(dev_bus1.close)

        bus0_started = self._event()
        bus0_release = self._event()
        bus1_finished = self._event()
        orig_off0 = dev_bus0.safe_off
        orig_off1 = dev_bus1.safe_off

        def blocking_off0(*args, **kwargs):
            bus0_started.set()
            bus0_release.wait(timeout=2.0)
            return orig_off0(*args, **kwargs)

        def tracked_off1(*args, **kwargs):
            res = orig_off1(*args, **kwargs)
            bus1_finished.set()
            return res

        dev_bus0.safe_off = blocking_off0
        dev_bus1.safe_off = tracked_off1

        runner = RecipeRunner(reg, None, None, "bench.yaml", log=lambda _m: None)
        with runner._active_lock:
            runner._active_bus_manager = bm
            runner._active_devices = {"smu": dev_bus0, "pulser": dev_bus1}

        results: dict[str, object] = {}
        t_estop = self._spawn(
            lambda: results.__setitem__("res", runner.emergency_stop()),
            name="per-bus-estop",
        )
        self._wait_event(bus0_started, "bus0 safe_off started")
        self.assertTrue(
            bus1_finished.wait(timeout=1.5),
            "bus1 safe_off was blocked waiting for bus0 safe_off",
        )
        bus0_release.set()
        self._join(t_estop)

        self.assertEqual(
            results.get("res"),
            [
                ("keithley2400", "GPIB0::24::INSTR", "verified_off"),
                ("agilent81110a", "GPIB1::10::INSTR", "verified_off"),
            ],
        )

    def test_safe_off_status_distinguishes_verified_unverified_failed_passive(self) -> None:
        from lablive.core.driver import safe_off_status_label

        bm = self._bus_manager()
        reg = DriverRegistry().load_all()
        k2400 = reg.open_driver("keithley2400", "GPIB0::24::INSTR", bm, sim=True)
        pulser = reg.open_driver("agilent81110a", "GPIB0::10::INSTR", bm, sim=True)
        lcr = reg.open_driver("hioki3532", "GPIB0::1::INSTR", bm, sim=True)
        scope = reg.open_driver("agilent_dso6104a", "USB0::0x0957::0x1754::SIMSCOPE01::INSTR", bm, sim=True)
        pm = reg.open_driver("newport1936", "SIM-PM", bm, sim=True)
        for d in (k2400, pulser, lcr, scope, pm):
            self.addCleanup(d.close)

        self.assertTrue(k2400.safe_off(reason="estop"))
        self.assertEqual(k2400.last_safe_off_status, "verified_off")
        self.assertEqual(safe_off_status_label(k2400.last_safe_off_status), "OFF 확인")

        orig_query = k2400.raw_query
        k2400.raw_query = lambda cmd, priority=Priority.CONTROL: "1" if cmd == ":OUTP?" else orig_query(cmd, priority=priority)
        self.assertFalse(k2400.safe_off(tries=1, reason="estop"))
        self.assertEqual(k2400.last_safe_off_status, "failed")
        self.assertEqual(safe_off_status_label(k2400.last_safe_off_status), "실패 (미확인)")

        self.assertTrue(pulser.safe_off(reason="estop"))
        self.assertEqual(pulser.last_safe_off_status, "verified_off")

        self.assertTrue(lcr.safe_off(reason="estop"))
        self.assertEqual(lcr.last_safe_off_status, "unverified")
        self.assertEqual(safe_off_status_label(lcr.last_safe_off_status), "미확인")

        self.assertTrue(scope.safe_off(reason="estop"))
        self.assertEqual(scope.last_safe_off_status, "unverified")
        self.assertEqual(safe_off_status_label(scope.last_safe_off_status), "미확인")

        self.assertTrue(pm.safe_off(reason="estop"))
        self.assertEqual(pm.last_safe_off_status, "passive")
        self.assertEqual(safe_off_status_label(pm.last_safe_off_status), "출력 없음")

    def test_emergency_stop_signals_internal_abort_event(self) -> None:
        import tempfile
        from pathlib import Path
        from lablive.core.recipe import Recipe, RecipeRunner, RunAbortedError
        from lablive.core.safety import LimitsStore
        from lablive.core.store import LabStore

        entered_wait = self._event()

        class _WaitingRecipe(Recipe):
            name = "waiting_estop_test"
            description = "Blocks in ctx.wait until aborted"
            required_roles = {"smu": "source_meter"}

            def run(self, ctx):
                entered_wait.set()
                ctx.wait(5.0, label="hold_wait")
                return {"done": True}

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            store = LabStore(root / "lablive.db")
            limits = LimitsStore(root / "limits.yaml")
            bench_path = root / "bench.yaml"
            reg = DriverRegistry().load_all()
            runner = RecipeRunner(reg, store, limits, bench_path, log=lambda _m: None)
            run_err: dict[str, BaseException] = {}

            def run_recipe() -> None:
                try:
                    runner.execute(_WaitingRecipe(), sim=True, abort_event=None)
                except BaseException as exc:  # noqa: BLE001
                    run_err["err"] = exc

            t_run = self._spawn(run_recipe, name="wait-abort-recipe")
            self._wait_event(entered_wait, "recipe entered ctx.wait")

            res = runner.emergency_stop()
            self.assertEqual(res, [("keithley2400", "GPIB0::24::INSTR", "verified_off")])
            self._join(t_run, timeout=2.0)
            self.assertIsInstance(run_err.get("err"), RunAbortedError)

    def test_manual_toggle_blocked_while_resolving_devices(self) -> None:
        from lablive.core.flow import FlowEngine, FlowGraph, WorkflowExecutor

        bm = self._bus_manager()
        reg = DriverRegistry().load_all()
        dev = reg.open_driver("keithley2400", "GPIB0::24::INSTR", bm, sim=True)
        self.addCleanup(dev.close)

        graph = FlowGraph(name="resolve_gate_test")
        ex = WorkflowExecutor(
            graph=graph,
            engine=FlowEngine(graph),
            driver_registry=reg,
            mode_registry=None,
            store=None,
            limits=None,
            bench_path="bench.yaml",
            log=lambda _m: None,
        )
        with ex._dev_lock:
            ex._active_bus_manager = bm
            ex._active_devices = {"keithley2400": dev}
            ex._manual_control_ready = False

        self.assertFalse(ex.set_device_output("keithley2400", True))
        self.assertFalse(dev.output_is_on(priority=Priority.EMERGENCY))

    def test_shutdown_continues_and_records_results_when_log_raises(self) -> None:
        from lablive.core.driver import shutdown_devices_by_bus

        bm = self._bus_manager()
        reg = DriverRegistry().load_all()
        scope = reg.open_driver("agilent_dso6104a", "USB0::0x0957::0x1754::SIMSCOPE01::INSTR", bm, sim=True)
        k2400 = reg.open_driver("keithley2400", "GPIB0::24::INSTR", bm, sim=True)
        self.addCleanup(scope.close)
        self.addCleanup(k2400.close)

        calls: list[str] = []
        orig_scope_off = scope.safe_off
        orig_k2400_off = k2400.safe_off

        def failing_log(_msg: str) -> None:
            raise RuntimeError("log broken")

        def tracked_scope_off(*a, **kw):
            calls.append("scope")
            return orig_scope_off(*a, **kw)

        def tracked_k2400_off(*a, **kw):
            calls.append("k2400")
            return orig_k2400_off(*a, **kw)

        scope.safe_off = tracked_scope_off
        k2400.safe_off = tracked_k2400_off

        results = shutdown_devices_by_bus(
            [("scope", scope), ("smu", k2400)],
            reason="estop",
            log=failing_log,
        )
        self.assertCountEqual(calls, ["scope", "k2400"])
        self.assertEqual(
            results,
            [
                ("scope", "agilent_dso6104a", "USB0::0x0957::0x1754::SIMSCOPE01::INSTR", "unverified"),
                ("smu", "keithley2400", "GPIB0::24::INSTR", "verified_off"),
            ],
        )

    def test_workflow_finally_preserves_per_device_unverified_and_verified_states(self) -> None:
        import tempfile
        from pathlib import Path
        from unittest.mock import patch
        from lablive.core.flow import FlowEngine, FlowGraph, WorkflowExecutor
        from lablive.core.safety import LimitsStore
        from lablive.core.store import LabStore

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            from lablive.core.flow import FlowEngine, FlowGraph, FlowNode, WorkflowExecutor
            from lablive.core.modes import ModeRegistry
            from lablive.core.safety import LimitsStore
            from lablive.core.store import LabStore

            store = LabStore(root / "lablive.db")
            limits = LimitsStore(root / "limits.yaml")
            reg = DriverRegistry().load_all()
            mode_reg = ModeRegistry().load_all()
            output_events: dict[str, bool | None] = {}
            status_events: dict[str, str] = {}

            graph = FlowGraph(name="per_dev_status_wf")
            graph.add_node(FlowNode(id="n_smu", kind="control", title="noop", config={"driver": "control", "mode": "wait_delay", "params": {"seconds": 0.0}}))
            ex = WorkflowExecutor(
                graph=graph,
                engine=FlowEngine(graph),
                driver_registry=reg,
                mode_registry=mode_reg,
                store=store,
                limits=limits,
                bench_path=root / "bench.yaml",
                log=lambda _m: None,
                status_callback=lambda nid, txt: status_events.__setitem__(nid, txt),
                output_callback=lambda drv, on: output_events.__setitem__(drv, on),
            )

            abort_evt = self._event()

            def fake_resolve(*args, on_open=None, bus_manager=None, **kwargs):
                smu = reg.open_driver("keithley2400", "GPIB0::24::INSTR", bus_manager, sim=True)
                scope = reg.open_driver(
                    "agilent_dso6104a",
                    "USB0::0x0957::0x1754::SIMSCOPE01::INSTR",
                    bus_manager,
                    sim=True,
                )
                on_open("smu", smu)
                on_open("scope", scope)
                abort_evt.set()
                return {"smu": smu, "scope": scope}

            with patch("lablive.core.bench.resolve_devices", side_effect=fake_resolve):
                with self.assertRaises(RuntimeError):
                    ex.execute(sim=True, abort_event=abort_evt)

            self.assertIs(output_events.get("smu"), False)
            self.assertIsNone(output_events.get("scope"))

            # Verify failed Keithley reports None (unknown), not False (OFF)
            output_events.clear()
            status_events.clear()
            abort_evt2 = self._event()

            def fake_resolve_failed(*args, on_open=None, bus_manager=None, **kwargs):
                smu = reg.open_driver("keithley2400", "GPIB0::24::INSTR", bus_manager, sim=True)
                orig_query = smu.raw_query
                smu.raw_query = (
                    lambda cmd, priority=Priority.CONTROL: "1" if cmd == ":OUTP?" else orig_query(cmd, priority=priority)
                )
                orig_off = smu.safe_off
                smu.safe_off = lambda reason="finish": orig_off(tries=1, reason=reason)
                on_open("smu", smu)
                abort_evt2.set()
                return {"smu": smu}

            with patch("lablive.core.bench.resolve_devices", side_effect=fake_resolve_failed):
                with self.assertRaises(RuntimeError):
                    ex.execute(sim=True, abort_event=abort_evt2)

            self.assertIsNone(output_events.get("smu"))

    def test_recipe_bus_cancelled_error_classified_as_aborted(self) -> None:
        import tempfile
        from pathlib import Path
        from lablive.core.recipe import Recipe, RecipeRunner, RunAbortedError
        from lablive.core.safety import LimitsStore
        from lablive.core.store import LabStore

        class _CancelDuringRunRecipe(Recipe):
            name = "cancel_during_run_test"
            description = "Triggers ESTOP latch before submitting a CONTROL command"
            required_roles = {"smu": "source_meter"}

            def run(self, ctx):
                ctx._runner.latch_emergency_stop()
                ctx.devices["smu"].set_current(0.001)
                return {"done": True}

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            store = LabStore(root / "lablive.db")
            limits = LimitsStore(root / "limits.yaml")
            reg = DriverRegistry().load_all()
            runner = RecipeRunner(reg, store, limits, root / "bench.yaml", log=lambda _m: None)

            with self.assertRaises(RunAbortedError):
                runner.execute(_CancelDuringRunRecipe(), sim=True, abort_event=self._event())

            runs = store.list_runs()
            self.assertEqual(len(runs), 1)
            self.assertEqual(runs[0]["status"], "aborted")


if __name__ == "__main__":
    unittest.main()
