"""물리 버스별 전용 워커 + 우선순위 큐 (EMERGENCY > CONTROL > BULK > POLL).

- 공유 버스(GPIB0::10, GPIB0::24 등): 같은 보드 번호("GPIB0")를 쓰는 장비끼리
  단일 워커 스레드에서 직렬화해 주소 간 경합과 타임아웃을 막는다.
- 독립 채널(COMx, USB0::..., SIM-...): 각자 독립 워커 스레드로 병렬 실행한다.
- 대용량 전송(bulk_context): 같은 장비의 POLL 작업을 자동 일시정지/건너뛴다.
- 비상 명령(emergency_cancel): 대기 중인 POLL 작업을 취소해 EMERGENCY 명령이
  즉시 실행되게 한다.
"""
from __future__ import annotations

import contextlib
import itertools
import math
import queue
import re
import struct
import threading
import time
from enum import IntEnum
from typing import Any, Callable

_GPIB_BOARD_RE = re.compile(r"^GPIB(\d*)(?:::|:|$)", re.IGNORECASE)
_NUM_RE = re.compile(r"[-+]?\d+(?:\.\d*)?(?:[Ee][-+]?\d+)?")


class Priority(IntEnum):
    EMERGENCY = 0
    CONTROL = 10
    BULK = 20
    POLL = 30


class BusCancelledError(RuntimeError):
    """비상 정지(ESTOP)로 대기 중이거나 신규 제출된 일반 명령이 취소됨."""


def bus_key(address: str) -> str:
    """장비 주소에서 물리 버스 식별자를 추출한다.

    - GPIB0::10::INSTR, GPIB0::24::INSTR -> 'GPIB0' (공유 버스 직렬화)
    - USB0::0x0957::..., COM7, ASRL7::INSTR, SIM-PM -> 정규화된 전체 주소 (독립 병렬)
    """
    s = str(address).strip()
    u = s.upper()
    m = _GPIB_BOARD_RE.match(u)
    if m and ("::" in u or ":" in u or u == "GPIB"):
        board = m.group(1) or "0"
        return f"GPIB{board}"
    if u.startswith("GPIB") and u[4:].isdigit():
        return "GPIB0"
    return u


class _Task:
    __slots__ = ("priority", "seq", "device_id", "fn", "done", "result", "error", "cancelled")

    def __init__(self, priority: int, seq: int, device_id: str | None, fn: Callable[[], Any]):
        self.priority = int(priority)
        self.seq = seq
        self.device_id = device_id
        self.fn = fn
        self.done = threading.Event()
        self.result: Any = None
        self.error: BaseException | None = None
        self.cancelled = False

    def __lt__(self, other: _Task) -> bool:
        if self.priority != other.priority:
            return self.priority < other.priority
        return self.seq < other.seq


class BusWorker:
    """물리 버스 1개에 대응하는 전용 우선순위 워커 스레드."""

    def __init__(self, key: str):
        self.key = key
        self.timeline = None
        self._q: queue.PriorityQueue[_Task | None] = queue.PriorityQueue()
        self._seq = itertools.count()
        self._lock = threading.Lock()
        self._bulk_pause: dict[str, int] = {}
        self._cancel_all_gen = 0
        self._cancel_dev_gen: dict[str, int] = {}
        self._estop_all_latched = False
        self._estop_dev_latched: set[str] = set()
        self._estop_all_active = 0
        self._estop_dev_active: dict[str, int] = {}
        self._task_gen: dict[int, tuple[int, int]] = {}
        self._closed = False
        self._thread = threading.Thread(target=self._loop, name=f"bus-{key}", daemon=True)
        self._thread.start()

    def _is_blocked_locked(self, device_id: str | None) -> bool:
        if self._estop_all_latched or self._estop_all_active > 0:
            return True
        if device_id is not None and (
            device_id in self._estop_dev_latched or self._estop_dev_active.get(device_id, 0) > 0
        ):
            return True
        return False

    def _drain_on_close(self) -> None:
        while True:
            try:
                rem = self._q.get_nowait()
            except queue.Empty:
                return
            if rem is None or rem.priority < 0:
                continue
            with self._lock:
                self._task_gen.pop(rem.seq, None)
            rem.cancelled = True
            if rem.error is None:
                rem.error = RuntimeError(f"버스 워커({self.key})가 종료됨")
            rem.done.set()

    def _loop(self) -> None:
        while True:
            item = self._q.get()
            if item is None:
                self._drain_on_close()
                return
            if item.priority < 0:
                # sentinel
                self._drain_on_close()
                return
            if item.cancelled:
                with self._lock:
                    self._task_gen.pop(item.seq, None)
                item.done.set()
                continue
            if item.priority > Priority.EMERGENCY:
                with self._lock:
                    gen_all, gen_dev = self._task_gen.pop(item.seq, (0, 0))
                    paused = item.priority >= Priority.POLL and bool(
                        item.device_id and self._bulk_pause.get(item.device_id, 0) > 0
                    )
                    cancelled = (
                        gen_all < self._cancel_all_gen
                        or (
                            item.device_id is not None
                            and gen_dev < self._cancel_dev_gen.get(item.device_id, 0)
                        )
                    )
                if paused or cancelled:
                    item.cancelled = True
                    if item.priority >= Priority.POLL:
                        item.result = None
                    else:
                        item.error = BusCancelledError(
                            f"버스({self.key}) 비상 정지로 명령 취소됨 (device={item.device_id})"
                        )
                    item.done.set()
                    continue
            else:
                with self._lock:
                    self._task_gen.pop(item.seq, None)
            try:
                item.result = item.fn()
            except BaseException as e:  # noqa: BLE001
                item.error = e
            finally:
                item.done.set()

    def submit(
        self,
        fn: Callable[[], Any],
        priority: Priority | int = Priority.CONTROL,
        device_id: str | None = None,
        timeout: float | None = None,
    ) -> Any:
        pri = int(priority)
        if threading.current_thread() is self._thread:
            with self._lock:
                if self._closed:
                    raise RuntimeError(f"버스 워커({self.key})가 이미 닫힘")
                blocked = pri > Priority.EMERGENCY and self._is_blocked_locked(device_id)
            if blocked:
                if pri >= Priority.POLL:
                    return None
                raise BusCancelledError(
                    f"버스({self.key}) 비상 정지 중 일반 명령 차단됨 (device={device_id})"
                )
            return fn()
        trace = self.timeline.bus_task(self.key, device_id, pri, fn) if self.timeline is not None else None
        with self._lock:
            if self._closed:
                raise RuntimeError(f"버스 워커({self.key})가 이미 닫힘")
            if pri > Priority.EMERGENCY and self._is_blocked_locked(device_id):
                if pri >= Priority.POLL:
                    return None
                raise BusCancelledError(
                    f"버스({self.key}) 비상 정지 중 일반 명령 차단됨 (device={device_id})"
                )
            seq = next(self._seq)
            task = _Task(pri, seq, device_id, trace or fn)
            if pri > Priority.EMERGENCY:
                self._task_gen[seq] = (
                    self._cancel_all_gen,
                    self._cancel_dev_gen.get(device_id, 0) if device_id is not None else 0,
                )
            if trace is not None:
                trace.queued()
            self._q.put(task)
        if not task.done.wait(timeout):
            task.cancelled = True
            raise TimeoutError(f"버스({self.key}) 명령 타임아웃 ({timeout} s)")
        if trace is not None:
            trace.received()
        if task.error is not None:
            raise task.error
        return task.result

    @contextlib.contextmanager
    def bulk_context(self, device_id: str):
        """대용량 전송 중 같은 장비의 POLL 작업을 자동 건너뛴다."""
        with self._lock:
            self._bulk_pause[device_id] = self._bulk_pause.get(device_id, 0) + 1
        try:
            yield
        finally:
            with self._lock:
                cnt = self._bulk_pause.get(device_id, 1) - 1
                if cnt <= 0:
                    self._bulk_pause.pop(device_id, None)
                else:
                    self._bulk_pause[device_id] = cnt

    def emergency_cancel(self, device_id: str | None = None, *, latch: bool = False) -> None:
        """대기 중인 일반 명령(CONTROL/BULK/POLL)을 취소 표시해 EMERGENCY 작업이 즉시 실행되게 한다."""
        with self._lock:
            if device_id is None:
                self._cancel_all_gen += 1
                if latch:
                    self._estop_all_latched = True
            else:
                self._cancel_dev_gen[device_id] = self._cancel_dev_gen.get(device_id, 0) + 1
                if latch:
                    self._estop_dev_latched.add(device_id)

    def clear_emergency_stop(self, device_id: str | None = None) -> None:
        """비상 정지 래치를 해제한다."""
        with self._lock:
            if device_id is None:
                self._estop_all_latched = False
                self._estop_dev_latched.clear()
            else:
                self._estop_dev_latched.discard(device_id)

    def is_emergency_stopped(self, device_id: str | None = None) -> bool:
        """대상 장비 또는 전체 버스가 비상 정지 상태(진행 중 또는 래치됨)인지 반환한다."""
        with self._lock:
            return self._is_blocked_locked(device_id)

    @contextlib.contextmanager
    def emergency_stop(self, device_id: str | None = None, *, keep_latched: bool = False):
        """비상 정지 구간: 대기 중인 일반 명령을 취소하고 구간 내 신규 일반 명령을 차단한다."""
        with self._lock:
            if device_id is None:
                self._cancel_all_gen += 1
                self._estop_all_active += 1
                if keep_latched:
                    self._estop_all_latched = True
            else:
                self._cancel_dev_gen[device_id] = self._cancel_dev_gen.get(device_id, 0) + 1
                self._estop_dev_active[device_id] = self._estop_dev_active.get(device_id, 0) + 1
                if keep_latched:
                    self._estop_dev_latched.add(device_id)
        try:
            yield
        finally:
            with self._lock:
                if device_id is None:
                    self._estop_all_active = max(0, self._estop_all_active - 1)
                else:
                    cnt = self._estop_dev_active.get(device_id, 1) - 1
                    if cnt <= 0:
                        self._estop_dev_active.pop(device_id, None)
                    else:
                        self._estop_dev_active[device_id] = cnt

    def is_alive(self) -> bool:
        return self._thread.is_alive()

    def close(self, timeout: float = 3.0) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            sentinel = _Task(-1, next(self._seq), None, lambda: None)
            self._q.put(sentinel)
        if self._thread.is_alive() and threading.current_thread() is not self._thread:
            self._thread.join(timeout)


class BusManager:
    """물리 버스 키별 BusWorker를 생성·재사용·종료하는 관리자."""

    def __init__(self):
        self._lock = threading.Lock()
        self._workers: dict[str, BusWorker] = {}
        self.device_lease = None
        self.timeline = None
        self._estop_latched = False
        self._reserved_addresses: set[str] = set()
        self._opening: dict[threading.Event, str] = {}
        self._sim_shared: dict[str, Any] = {
            "high": 1.0,
            "low": 0.0,
            "per": 1e-6,
            "wid": 100e-9,
            "tran": 2e-9,
        }

    def reserve_open(self, address: str, ready: threading.Event | None = None) -> bool:
        """Reserve before opening so ESTOP discovery skips in-flight opens too."""
        with self._lock:
            if self._estop_latched:
                return False
            self._reserved_addresses.add(address.strip().upper())
            if ready is not None:
                self._opening[ready] = bus_key(address)
            return True

    def finish_open(self, ready: threading.Event) -> None:
        with self._lock:
            self._opening.pop(ready, None)
            ready.set()

    def pending_opens(self) -> tuple[tuple[threading.Event, str], ...]:
        with self._lock:
            return tuple(self._opening.items())

    def reserved_addresses(self) -> set[str]:
        with self._lock:
            return self._reserved_addresses.copy()

    def worker_for(self, address: str) -> BusWorker:
        key = bus_key(address)
        with self._lock:
            w = self._workers.get(key)
            if w is None or w._closed:
                w = BusWorker(key)
                w.timeline = self.timeline
                if self._estop_latched:
                    w.emergency_cancel(None, latch=True)
                self._workers[key] = w
            return w

    def workers(self) -> list[BusWorker]:
        with self._lock:
            return list(self._workers.values())

    def emergency_cancel_all(self, *, latch: bool = True) -> None:
        """관리 중인 모든 BusWorker의 일반 명령을 취소하고 선택적으로 래치한다."""
        with self._lock:
            if latch:
                self._estop_latched = True
            ws = list(self._workers.values())
        for w in ws:
            w.emergency_cancel(None, latch=latch)

    def clear_emergency_stop_all(self) -> None:
        """관리 중인 모든 BusWorker의 비상 정지 래치를 해제한다."""
        with self._lock:
            self._estop_latched = False
            ws = list(self._workers.values())
        for w in ws:
            w.clear_emergency_stop(None)

    def close_all(self) -> None:
        with self._lock:
            ws = list(self._workers.values())
            self._workers.clear()
            lease, self.device_lease = self.device_lease, None
        for w in ws:
            w.close()
        if lease is not None:
            def release_after_exit():
                for worker in ws:
                    worker._thread.join()
                lease.release()

            if any(w.is_alive() for w in ws):
                threading.Thread(target=release_after_exit, daemon=True).start()
            else:
                lease.release()


class BaseBusTransport:
    """모든 버스 전송 계층의 공통 인터페이스."""

    transport: str = "generic"

    def __init__(self, address: str, worker: BusWorker, device_id: str | None = None):
        self.address = address
        self.worker = worker
        self.device_id = device_id or address
        self.io_errors: tuple[type[BaseException], ...] = (OSError,)

    def _run(self, fn: Callable[[], Any], priority: Priority = Priority.CONTROL) -> Any:
        return self.worker.submit(fn, priority=priority, device_id=self.device_id)

    def clear(self, priority: Priority = Priority.CONTROL) -> None:
        pass

    def write(self, cmd: str, pause: float = 0.0, priority: Priority = Priority.CONTROL) -> None:
        raise NotImplementedError

    def query(self, cmd: str, priority: Priority = Priority.CONTROL) -> str:
        raise NotImplementedError

    def write_opc(self, cmd: str, pause: float = 0.0, priority: Priority = Priority.CONTROL) -> bool:
        resp = self.query(f"{cmd};*OPC?", priority=priority)
        if pause:
            time.sleep(pause)
        return resp.strip().endswith("1")

    def read_raw(self, priority: Priority = Priority.BULK) -> bytes:
        raise NotImplementedError

    def query_binary_values(
        self,
        cmd: str,
        datatype: str = "H",
        is_big_endian: bool = False,
        priority: Priority = Priority.BULK,
    ) -> list[Any]:
        raise NotImplementedError

    def reopen(self, priority: Priority = Priority.EMERGENCY) -> None:
        pass

    def close(self) -> None:
        pass


class SerialBusTransport(BaseBusTransport):
    """RS-232 전송 (lablive.serialdev.SerialDevice를 BusWorker 위에서 실행)."""

    transport = "rs232"

    def __init__(
        self,
        address: str,
        worker: BusWorker,
        baud: int = 9600,
        term: str = "\r",
        eol: bytes = b"\r",
        timeout: float = 2.0,
        device_id: str | None = None,
    ):
        super().__init__(address, worker, device_id=device_id)
        import serial
        from ..serialdev import SerialDevice

        self.io_errors = (serial.SerialException, OSError)
        self._dev = SerialDevice(address, baud, term=term, eol=eol, timeout=timeout)

    def clear(self, priority: Priority = Priority.CONTROL) -> None:
        from ..serialdev import kick

        def _do():
            kick(self._dev)
            self._dev.flush_input()

        self._run(_do, priority=priority)

    def write(self, cmd: str, pause: float = 0.0, priority: Priority = Priority.CONTROL) -> None:
        self._run(lambda: self._dev.write(cmd, pause), priority=priority)

    def query(self, cmd: str, priority: Priority = Priority.CONTROL) -> str:
        return self._run(lambda: self._dev.query(cmd), priority=priority)

    def write_opc(self, cmd: str, pause: float = 0.0, priority: Priority = Priority.CONTROL) -> bool:
        return self._run(lambda: self._dev.write_opc(cmd, pause), priority=priority)

    def flush_input(self, priority: Priority = Priority.CONTROL) -> None:
        self._run(lambda: self._dev.flush_input(), priority=priority)

    def read_raw_until(self, marker: bytes, timeout: float = 60.0, priority: Priority = Priority.BULK) -> bytes:
        def _do() -> bytes:
            s = self._dev.s
            buf = bytearray()
            t_end = time.monotonic() + timeout
            while time.monotonic() < t_end:
                chunk = s.read(max(1, s.in_waiting))
                if chunk:
                    buf += chunk
                    if marker in buf:
                        time.sleep(0.02)
                        if s.in_waiting:
                            buf += s.read(s.in_waiting)
                        break
                elif marker in buf:
                    break
            return bytes(buf)

        return self._run(_do, priority=priority)

    def reopen(self, priority: Priority = Priority.EMERGENCY) -> None:
        self._run(lambda: self._dev.reopen(), priority=priority)

    def close(self) -> None:
        self._run(lambda: self._dev.close(), priority=Priority.EMERGENCY)


class VisaBusTransport(BaseBusTransport):
    """GPIB 및 USBTMC (NI-VISA / pyvisa) 공통 전송.

    pyvisa는 선택 의존성 — 인스턴스 생성 시점에만 로드하므로 RS-232 전용 환경에서도
    이 모듈을 안전하게 import 할 수 있다.
    """

    def __init__(
        self,
        address: str,
        worker: BusWorker,
        timeout: float = 5.0,
        write_term: str = "\n",
        read_term: str | None = None,
        chunk_size: int | None = None,
        device_id: str | None = None,
    ):
        super().__init__(address, worker, device_id=device_id)
        from ..gpibdev import _open_rm, _visa_io_error

        self.transport = "usb" if address.upper().startswith("USB") else "gpib"
        self.timeout = timeout
        self.write_term = write_term
        self.read_term = read_term
        self.chunk_size = chunk_size
        self.io_errors = _visa_io_error()
        self._open_rm = _open_rm
        self.rm = None
        self.inst = None
        self._open()

    def _open(self) -> None:
        def _do():
            self.rm = self._open_rm()
            try:
                inst = self.rm.open_resource(self.address)
                inst.timeout = int(self.timeout * 1000)
                inst.write_termination = self.write_term
                inst.read_termination = self.read_term
                if self.chunk_size:
                    inst.chunk_size = self.chunk_size
                self.inst = inst
            except Exception:
                try:
                    self.rm.close()
                except Exception:  # noqa: BLE001
                    pass
                self.rm = None
                raise

        self._run(_do, priority=Priority.CONTROL)

    def _close_raw(self) -> None:
        try:
            if self.inst is not None:
                self.inst.close()
        except Exception:  # noqa: BLE001
            pass
        finally:
            self.inst = None
        try:
            if self.rm is not None:
                self.rm.close()
        except Exception:  # noqa: BLE001
            pass
        finally:
            self.rm = None

    def clear(self, priority: Priority = Priority.CONTROL) -> None:
        def _do():
            try:
                self.inst.clear()
            except self.io_errors:
                pass

        self._run(_do, priority=priority)

    def write(self, cmd: str, pause: float = 0.0, priority: Priority = Priority.CONTROL) -> None:
        def _do():
            self.inst.write(cmd)

        self._run(_do, priority=priority)
        if pause:
            time.sleep(pause)

    def query(self, cmd: str, priority: Priority = Priority.CONTROL) -> str:
        return self._run(lambda: self.inst.query(cmd).strip(), priority=priority)

    def write_opc(self, cmd: str, pause: float = 0.0, priority: Priority = Priority.CONTROL) -> bool:
        ok = self._run(lambda: self.inst.query(f"{cmd};*OPC?").strip().endswith("1"), priority=priority)
        if pause:
            time.sleep(pause)
        return ok

    def read_raw(self, priority: Priority = Priority.BULK) -> bytes:
        with self.worker.bulk_context(self.device_id):
            return self._run(lambda: self.inst.read_raw(), priority=priority)

    def query_binary_values(
        self,
        cmd: str,
        datatype: str = "H",
        is_big_endian: bool = False,
        priority: Priority = Priority.BULK,
    ) -> list[Any]:
        with self.worker.bulk_context(self.device_id):
            return self._run(
                lambda: self.inst.query_binary_values(
                    cmd, datatype=datatype, is_big_endian=is_big_endian, container=list
                ),
                priority=priority,
            )

    def reopen(self, priority: Priority = Priority.EMERGENCY) -> None:
        def _do():
            self._close_raw()
            time.sleep(0.3)
            self.rm = self._open_rm()
            inst = self.rm.open_resource(self.address)
            inst.timeout = int(self.timeout * 1000)
            inst.write_termination = self.write_term
            inst.read_termination = self.read_term
            if self.chunk_size:
                inst.chunk_size = self.chunk_size
            self.inst = inst
            try:
                self.inst.clear()
            except self.io_errors:
                pass

        self._run(_do, priority=priority)

    def close(self) -> None:
        try:
            self._run(self._close_raw, priority=Priority.EMERGENCY)
        except Exception:  # noqa: BLE001
            self._close_raw()


class SimBusTransport(BaseBusTransport):
    """--sim 모드용 가상 장비 전송 (4종 기본 장비 + 커스텀 응답 지원)."""

    transport = "sim"

    def __init__(
        self,
        address: str,
        worker: BusWorker,
        kind: str,
        device_id: str | None = None,
        shared_state: dict[str, Any] | None = None,
    ):
        super().__init__(address, worker, device_id=device_id)
        self.kind = kind
        self._shared = shared_state if shared_state is not None else {
            "high": 1.0,
            "low": 0.0,
            "per": 1e-6,
            "wid": 100e-9,
            "tran": 2e-9,
        }
        self._state: dict[str, Any] = {
            "func": "CURR",
            "I": 0.0,
            "V": 0.0,
            "irng": 1e-3,
            "vrng": 20.0,
            "vcomp": 12.0,
            "icomp": 0.1,
            "rsense": False,
            "out": False,
            "out1": False,
            "out2": False,
            "trig_src": "INT",
            "errs": [],
            "pm": {
                "PM:MODE?": "0",
                "PM:UNITs?": "3",
                "PM:Lambda?": "275",
                "PM:AUTO?": "1",
                "PM:RANge?": "4",
                "PM:FILTer?": "2",
                "PM:ANALOGFILTER?": "0",
                "PM:DIGITALFILTER?": "500",
                "PM:DS:INTerval?": "1",
            },
            "wav_points": 1000,
            "wav_mode": "NORM",
            "wav_sour": 1,
            "tim_scal": 5e-9,
            "tim_pos": -5e-9,
            "tim_ref": "LEFT",
            "trig_slope": "POS",
            "chan_imp": {1: "ONEM", 2: "ONEM"},
            "dual_dig": False,
            "h_freq": 1000.0,
            "h_lev_mode": "V",
            "h_lev_v": 1.0,
            "h_lev_cv": 1.0,
            "h_lev_cc": 0.01,
            "h_rang_auto": "ON",
            "h_speed": "NORMAL",
            "h_avg": "OFF",
            "h_trig": "INT",
            "h_trig_delay": 0.0,
            "h_mr0": 5,
            "h_mr1": 0,
            "h_head": False,
            "chromex": {
                "model": "NEOCHROMEX250IS",
                "firmware": "1.021",
                "grating": 3,
                "wavelength": 550.0,
                "entrance_slit": 20,
                "exit_slit": 20,
                "scan_speed": 10.0,
                "exit_mirror": "Front",
                "max_wl": {1: 3220.0, 2: 1610.0, 3: 1610.0},
            },
        }

    def clear(self, priority: Priority = Priority.CONTROL) -> None:
        self._run(lambda: None, priority=priority)

    def write(self, cmd: str, pause: float = 0.0, priority: Priority = Priority.CONTROL) -> None:
        self._run(lambda: self._handle(cmd.strip()), priority=priority)
        if pause:
            time.sleep(pause)

    def query(self, cmd: str, priority: Priority = Priority.CONTROL) -> str:
        return self._run(lambda: self._handle(cmd.strip()), priority=priority)

    def write_opc(self, cmd: str, pause: float = 0.0, priority: Priority = Priority.CONTROL) -> bool:
        c = cmd.strip()
        def _do():
            if c.endswith(";*OPC?"):
                self._handle(c[:-6])
            else:
                self._handle(c)
            return True

        ok = self._run(_do, priority=priority)
        if pause:
            time.sleep(pause)
        return ok

    def query_binary_values(
        self,
        cmd: str,
        datatype: str = "H",
        is_big_endian: bool = False,
        priority: Priority = Priority.BULK,
    ) -> list[Any]:
        with self.worker.bulk_context(self.device_id):
            return self._run(lambda: self._binary_waveform(datatype, is_big_endian), priority=priority)

    def read_raw(self, priority: Priority = Priority.BULK) -> bytes:
        with self.worker.bulk_context(self.device_id):
            vals = self._run(lambda: self._binary_waveform("B", False), priority=priority)
            payload = bytes(int(v) & 0xFF for v in vals)
            header = f"#6{len(payload):06d}".encode("ascii")
            return header + payload

    def _waveform_axis(self) -> tuple[int, float, float, int]:
        st = self._state
        n = int(st.get("wav_points", 1000))
        if st.get("tim_ref", "LEFT") == "LEFT" and st.get("wav_mode", "NORM") == "NORM" and not st.get("dual_dig"):
            xinc = 50e-9 / max(1, n - 1)
            return n, xinc, -5e-9, 0
        span = 10.0 * float(st.get("tim_scal", 5e-9))
        pos = float(st.get("tim_pos", 0.0))
        xinc = span / max(1, n - 1)
        xorg = pos - 0.5 * span
        return n, xinc, xorg, 0

    def _binary_waveform(self, datatype: str, is_big_endian: bool) -> list[int]:
        st = self._state
        n, xinc, xorg, xref = self._waveform_axis()
        yinc = 4.0 / 65535.0 if datatype == "H" else 4.0 / 255.0
        yorg = -0.5
        max_code = 65535 if datatype == "H" else 255
        is_tdr = (
            st.get("tim_ref", "LEFT") == "LEFT"
            and st.get("wav_mode", "NORM") == "NORM"
            and not st.get("dual_dig")
        )
        out: list[int] = []
        if is_tdr:
            # 합성 TDR 파형: t = -5 ~ +45 ns, 0 ns에 첫 계단(~1.0 V), 10.5 ns에 반사 계단(~1.95 V)
            for i in range(n):
                t_ns = -5.0 + 50.0 * i / max(1, n - 1)
                v = 0.0
                if t_ns >= 0.0:
                    v += 1.0 * (1.0 - math.exp(-t_ns / 0.6))
                if t_ns >= 10.5:
                    v += 0.95 * (1.0 - math.exp(-(t_ns - 10.5) / 0.8))
                code = int(round((v - yorg) / yinc))
                out.append(max(0, min(max_code, code)))
            return out

        ch = int(st.get("wav_sour", 1))
        lo = float(self._shared.get("low", 0.0))
        hi = float(self._shared.get("high", 1.0))
        per = max(1e-9, float(self._shared.get("per", 1e-6)))
        wid = max(1e-10, min(per * 0.9, float(self._shared.get("wid", 100e-9))))
        tran = max(0.5e-9, float(self._shared.get("tran", 2e-9)))
        scale = 1.0 if ch == 1 else (0.95 if st.get("chan_imp", {}).get(2) == "FIFT" else 0.99)
        delay = 0.0 if ch == 1 else 0.45e-9
        slope = st.get("trig_slope", "POS")
        # 하강 트리거면 펄스 하강 에지를 t=0 근처로 이동
        phase_shift = -wid if (slope == "NEG" and float(st.get("tim_scal", 5e-9)) <= 50e-9) else 0.0

        def _pulse_v(t: float) -> float:
            ph = (t - delay - phase_shift) % per
            if ph < tran:
                return lo + (hi - lo) * (ph / tran)
            if ph < wid:
                return hi
            if ph < wid + tran:
                return hi - (hi - lo) * ((ph - wid) / tran)
            return lo

        for i in range(n):
            t = xorg + (i - xref) * xinc
            v = _pulse_v(t) * scale
            code = int(round((v - yorg) / yinc))
            out.append(max(0, min(max_code, code)))
        return out

    def _handle(self, cmd: str) -> str:
        time.sleep(0.002)
        if cmd.endswith(";*OPC?"):
            self._handle(cmd[:-6])
            return "1"
        if cmd == "*OPC?":
            return "1"
        if cmd == "*CLS":
            self._state["errs"].clear()
            return ""
        if cmd == "*RST":
            return ""
        if cmd == "*TST?":
            return "0"
        if self.kind == "keithley2400":
            return self._k2400(cmd)
        if self.kind == "newport1936":
            return self._n1936(cmd)
        if self.kind == "agilent81110a":
            return self._a81110(cmd)
        if self.kind == "agilent_dso6104a":
            return self._dso6104(cmd)
        if self.kind == "hioki3532":
            return self._h3532(cmd)
        if self.kind == "chromex250is":
            return self._chromex(cmd)
        if cmd == "*IDN?":
            return f"SIM,{self.kind.upper()},0000,1.0"
        return ""

    def _k2400(self, c: str) -> str:
        st = self._state
        if c == "*IDN?":
            return "KEITHLEY INSTRUMENTS INC.,MODEL 2400,SIMULATOR,C34"
        if c == ":SYST:ERR?":
            return st["errs"].pop(0) if st["errs"] else '0,"No error"'
        arg = c.split(None, 1)[1] if " " in c else None
        if c.startswith(":SOUR:FUNC "):
            st["func"] = arg.strip('"')
        elif c == ":SOUR:FUNC?":
            return st["func"]
        elif c.startswith(":SOUR:CURR:LEV "):
            st["I"] = float(arg)
        elif c == ":SOUR:CURR:LEV?":
            return f"{st['I']:.6E}"
        elif c.startswith(":SOUR:CURR:RANG "):
            if "AUTO" not in c:
                st["irng"] = float(arg)
        elif c == ":SOUR:CURR:RANG?":
            return f"{st['irng']:.6E}"
        elif c.startswith(":SOUR:VOLT:LEV "):
            st["V"] = float(arg)
        elif c == ":SOUR:VOLT:LEV?":
            return f"{st['V']:.6E}"
        elif c.startswith(":SOUR:VOLT:RANG "):
            st["vrng"] = float(arg)
        elif c == ":SOUR:VOLT:RANG?":
            return f"{st['vrng']:.6E}"
        elif c.startswith(":SENS:VOLT:PROT "):
            st["vcomp"] = float(arg)
        elif c == ":SENS:VOLT:PROT?":
            return f"{st['vcomp']:.6E}"
        elif c.startswith(":SENS:CURR:PROT "):
            st["icomp"] = float(arg)
        elif c == ":SENS:CURR:PROT?":
            return f"{st['icomp']:.6E}"
        elif c.startswith(":SYST:RSEN "):
            st["rsense"] = arg.upper() in ("ON", "1")
        elif c == ":SYST:RSEN?":
            return "1" if st["rsense"] else "0"
        elif c == ":OUTP ON":
            st["out"] = True
        elif c == ":OUTP OFF":
            st["out"] = False
        elif c == ":OUTP?":
            return "1" if st["out"] else "0"
        elif c == ":SENS:VOLT:PROT:TRIP?":
            v = 6.20 + 5.3 * st["I"]
            return "1" if (st["out"] and st["func"] == "CURR" and v > st["vcomp"]) else "0"
        elif c == ":SENS:CURR:PROT:TRIP?":
            i = max(0.0, (st["V"] - 6.20) / 5.3)
            return "1" if (st["out"] and st["func"] == "VOLT" and i > st["icomp"]) else "0"
        elif c == ":READ?":
            if not st["out"]:
                return "+0.000000E+00,+0.000000E+00"
            if st["func"] == "CURR":
                v = min(st["vcomp"], 6.20 + 5.3 * st["I"])
                i = st["I"]
            else:
                v = st["V"]
                i = min(st["icomp"], max(6e-5, (v - 6.20) / 5.3))
                if i >= st["icomp"]:
                    v = 6.20 + 5.3 * i
            return f"{v:+.6E},{i:+.6E}"
        return ""

    def _n1936(self, c: str) -> str:
        pm = self._state["pm"]
        if c == "*IDN?":
            return "NEWPORT 1936-R v1.2.4 (SIMULATOR)"
        if c == "ERRSTR?":
            return "0,No Error"
        if c == "PM:P?":
            unit = str(pm.get("PM:UNITs?", "0")).strip()
            if unit == "2":
                return f"{1.357e-3:.6E}"
            if unit == "3":
                return f"{1.357e-3:.6E}"
            if unit == "6":
                return f"{1.33:.6E}"
            return f"{1.33e-4:.6E}"
        if c in pm:
            return pm[c]
        if " " in c:
            k, v = c.split(" ", 1)
            if k + "?" in pm:
                pm[k + "?"] = v
            if k == "PM:FILTer":
                pm["PM:DIGITALFILTER?"] = "100"
        return ""

    def _a81110(self, c: str) -> str:
        st = self._state
        if c == "*IDN?":
            return "HEWLETT-PACKARD,HP81110A,SIMPULSE01,REV 01.11.00"
        if c == ":SYST:ERR?":
            return '+0,"No error"'
        if c == ":CAL?":
            return "0"
        if c == ":OUTP1 ON":
            st["out1"] = True
        elif c == ":OUTP1 OFF":
            st["out1"] = False
        elif c == ":OUTP1?":
            return "1" if st["out1"] else "0"
        elif c == ":OUTP2 ON":
            st["out2"] = True
        elif c == ":OUTP2 OFF":
            st["out2"] = False
        elif c == ":OUTP2?":
            return "1" if st["out2"] else "0"
        elif c.startswith(":VOLT1:HIGH "):
            m = _NUM_RE.search(c[12:])
            if m:
                self._shared["high"] = float(m.group())
        elif c == ":VOLT1:HIGH?":
            return f"{self._shared['high']:.6E}"
        elif c.startswith(":VOLT1:LOW "):
            m = _NUM_RE.search(c[11:])
            if m:
                self._shared["low"] = float(m.group())
        elif c == ":VOLT1:LOW?":
            return f"{self._shared['low']:.6E}"
        elif c.startswith(":PULS:PER "):
            m = _NUM_RE.search(c[10:])
            if m:
                self._shared["per"] = float(m.group())
        elif c == ":PULS:PER?":
            return f"{self._shared['per']:.6E}"
        elif c.startswith(":PULS:WIDT1 "):
            m = _NUM_RE.search(c[12:])
            if m:
                self._shared["wid"] = float(m.group())
        elif c == ":PULS:WIDT1?":
            return f"{self._shared['wid']:.6E}"
        elif c.startswith(":PULS:TRAN1 "):
            m = _NUM_RE.search(c[12:])
            if m:
                self._shared["tran"] = float(m.group())
        elif c == ":PULS:TRAN1?" or c == ":PULS:TRAN1:TRA?":
            return f"{self._shared['tran']:.6E}"
        elif c.startswith(":TRIG:SOUR "):
            st["trig_src"] = c.split(None, 1)[1].strip()
        elif c == ":TRIG:SOUR?":
            return str(st.get("trig_src", "INT"))
        elif c == ":SYST:WARN:STR?":
            return '""'
        elif c == ":PULS:DEL1?":
            return "0.000000E+00"
        elif c == ":PULS:DOUB1?":
            return "0"
        elif c == ":VOLT1:LIM?":
            return "5.000000E+00"
        elif c == ":VOLT1:LIM:LOW?":
            return "-5.000000E+00"
        elif c == ":VOLT1:LIM:STAT?":
            return "0"
        elif c == ":OUTP1:IMP:EXT?":
            return "50OHM"
        return ""

    def _dso6104(self, c: str) -> str:
        st = self._state
        if c == "*IDN?":
            return "AGILENT TECHNOLOGIES,DSO6104A,SIMSCOPE01,06.16.0001"
        if c == ":SYST:ERR?":
            return '+0,"No error"'
        if c == "*OPT?":
            return "0"
        if c == ":OPER:COND?":
            return "0"
        if c.startswith(":DIG "):
            st["dual_dig"] = "CHAN2" in c.upper()
            return ""
        if c == ":ACQ:POIN?":
            return "25000"
        if c.startswith(":WAV:POIN:MODE "):
            st["wav_mode"] = c.split(None, 1)[1].strip().upper()
            return ""
        if c == ":WAV:POIN:MODE?":
            return str(st.get("wav_mode", "NORM"))
        if c.startswith(":WAV:SOUR "):
            s = c.split(None, 1)[1].strip().upper()
            if s.startswith("CHAN") and s[4:].isdigit():
                st["wav_sour"] = int(s[4:])
            return ""
        if c.startswith(":TIM:SCAL "):
            m = _NUM_RE.search(c[10:])
            if m:
                st["tim_scal"] = float(m.group())
            return ""
        if c.startswith(":TIM:POS "):
            m = _NUM_RE.search(c[9:])
            if m:
                st["tim_pos"] = float(m.group())
            return ""
        if c.startswith(":TIM:REF "):
            st["tim_ref"] = c.split(None, 1)[1].strip().upper()
            return ""
        if c.startswith(":TRIG:EDGE:SLOP "):
            st["trig_slope"] = c.split(None, 1)[1].strip().upper()
            return ""
        if c.startswith(":CHAN") and ":IMP " in c:
            ch_str, imp = c[5:].split(":IMP ", 1)
            if ch_str.isdigit():
                st.setdefault("chan_imp", {})[int(ch_str)] = imp.strip().upper()
            return ""
        if c.startswith(":WAV:POIN "):
            m = _NUM_RE.search(c[10:])
            if m:
                st["wav_points"] = int(float(m.group()))
        elif c == ":WAV:PRE?":
            n, xinc, xorg, xref = self._waveform_axis()
            yinc = 4.0 / 65535.0 if st.get("wav_mode", "NORM") == "NORM" and not st.get("dual_dig") else 4.0 / 255.0
            yorg = -0.5
            yref = 0
            return f"1,0,{n},1,{xinc:.6E},{xorg:.6E},{xref},{yinc:.6E},{yorg:.6E},{yref}"
        elif c.startswith(":MEAS:PER?"):
            return f"{float(self._shared.get('per', 1e-6)):.6E}"
        elif c.startswith(":MEAS:PWID?"):
            return f"{float(self._shared.get('wid', 100e-9)):.6E}"
        elif c.startswith(":MEAS:VTOP?"):
            return f"{float(self._shared.get('high', 1.0)):.6E}"
        elif c.startswith(":MEAS:VBAS?"):
            return f"{float(self._shared.get('low', 0.0)):.6E}"
        elif c.startswith(":MEAS:RIS?") or c.startswith(":MEAS:FALL?"):
            return f"{math.hypot(float(self._shared.get('tran', 2e-9)), 0.35e-9):.6E}"
        elif c.startswith(":MEAS:COUN?"):
            return f"{1.0 / max(1e-12, float(self._shared.get('per', 1e-6))):.3f}"
        elif c.endswith(":IMP?"):
            if c.startswith(":CHAN") and c[5:6].isdigit():
                return str(st.get("chan_imp", {}).get(int(c[5:6]), "ONEM"))
            return "ONEM"
        elif c.endswith(":PROT?"):
            return "0"
        return ""

    def _h3532(self, c: str) -> str:
        st = self._state
        # 복합 명령 (;*WAI, *TRG;:MEAS? 등) 처리
        if c == "*IDN?":
            return "HIOKI,3532,50,V01.01"
        if c == "*ESR?" or c == ":ESR0?" or c == ":ESR1?":
            return "0"
        if c == "*WAI":
            return ""
        if ";" in c:
            out = ""
            for part in [p.strip() for p in c.split(";") if p.strip()]:
                if part == "*TRG":
                    continue
                res = self._h3532(part)
                if res:
                    out = res
            return out
        up = c.upper()
        if up.startswith(":HEAD "):
            st["h_head"] = up.endswith("ON")
            return ""
        if up == ":HEAD?":
            return "ON" if st["h_head"] else "OFF"
        if up.startswith(":FREQ "):
            m = _NUM_RE.search(c[6:])
            if m:
                st["h_freq"] = max(42.0, min(5e6, float(m.group())))
            return ""
        if up == ":FREQ?" or up == ":FREQUENCY?":
            val = f"{st['h_freq']:.3E}"
            return f":FREQUENCY {val}" if st["h_head"] else val
        if up.startswith(":LEV:VOLT "):
            m = _NUM_RE.search(c[10:])
            if m:
                st["h_lev_v"] = float(m.group())
            return ""
        if up == ":LEV:VOLT?":
            val = f"{st['h_lev_v']:.3f}"
            return f":LEVEL:VOLTAGE {val}" if st["h_head"] else val
        if up.startswith(":LEV:CVOLT "):
            m = _NUM_RE.search(c[11:])
            if m:
                st["h_lev_cv"] = float(m.group())
            return ""
        if up == ":LEV:CVOLT?":
            val = f"{st['h_lev_cv']:.3f}"
            return f":LEVEL:CVOLTAGE {val}" if st["h_head"] else val
        if up.startswith(":LEV:CCURR "):
            m = _NUM_RE.search(c[11:])
            if m:
                st["h_lev_cc"] = float(m.group())
            return ""
        if up == ":LEV:CCURR?":
            val = f"{st['h_lev_cc']:.3E}"
            return f":LEVEL:CCURRENT {val}" if st["h_head"] else val
        if up.startswith(":LEV "):
            st["h_lev_mode"] = up.split(None, 1)[1].strip()
            return ""
        if up == ":LEV?":
            val = str(st["h_lev_mode"])
            return f":LEVEL {val}" if st["h_head"] else val
        if up.startswith(":RANG:AUTO "):
            st["h_rang_auto"] = up.split(None, 1)[1].strip()
            return ""
        if up == ":RANG:AUTO?":
            val = str(st["h_rang_auto"])
            return f":RANGE:AUTO {val}" if st["h_head"] else val
        if up.startswith(":SPEE "):
            st["h_speed"] = up.split(None, 1)[1].strip()
            return ""
        if up == ":SPEE?":
            val = str(st["h_speed"])
            return f":SPEED {val}" if st["h_head"] else val
        if up.startswith(":AVER "):
            st["h_avg"] = up.split(None, 1)[1].strip()
            return ""
        if up == ":AVER?":
            val = str(st["h_avg"])
            return f":AVERAGING {val}" if st["h_head"] else val
        if up.startswith(":TRIG:DELA "):
            m = _NUM_RE.search(c[11:])
            if m:
                st["h_trig_delay"] = float(m.group())
            return ""
        if up.startswith(":TRIG "):
            st["h_trig"] = "EXTERNAL" if "EXT" in up else "INTERNAL"
            return ""
        if up == ":TRIG?":
            val = str(st["h_trig"])
            return f":TRIGGER {val}" if st["h_head"] else val
        if up.startswith(":MEAS:ITEM "):
            nums = [int(float(x)) for x in _NUM_RE.findall(c[11:])]
            if len(nums) >= 2:
                st["h_mr0"], st["h_mr1"] = nums[0], nums[1]
            return ""
        if up == ":MEAS:ITEM?":
            val = f"{st['h_mr0']},{st['h_mr1']}"
            return f":MEASURE:ITEM {val}" if st["h_head"] else val
        if up == ":DISP:MONI?":
            f = float(st["h_freq"])
            z_mag = abs(self._h3532_z(f))
            v = float(st["h_lev_v"])
            i = v / max(1e-6, z_mag)
            val = f"{v:.2f},{i:.2E}"
            return f":DISPLAY:MONITOR {val}" if st["h_head"] else val
        if up == ":MEAS?" or up == ":MEASURE?":
            return self._h3532_measure()
        return ""

    def _h3532_z(self, freq_hz: float) -> complex:
        # 합성 등가회로: R_s + (R_p || C_p)  (R_s=12 Ω, R_p=50 kΩ, C_p=4.7 nF)
        rs, rp, cp = 12.0, 50e3, 4.7e-9
        w = 2.0 * math.pi * max(1.0, freq_hz)
        y_par = (1.0 / rp) + 1j * w * cp
        return rs + 1.0 / y_par

    def _h3532_measure(self) -> str:
        st = self._state
        f = float(st["h_freq"])
        w = 2.0 * math.pi * max(1.0, f)
        z = self._h3532_z(f)
        y = 1.0 / z
        z_mag = abs(z)
        phase = math.degrees(math.atan2(z.imag, z.real))
        rs = z.real
        x = z.imag
        g = y.real
        b = y.imag
        rp = (1.0 / g) if abs(g) > 1e-18 else 99999e99
        cp = (b / w) if w > 0 else 0.0
        cs = (-1.0 / (w * x)) if abs(x) > 1e-18 else 99999e99
        ls = (x / w) if w > 0 else 0.0
        lp = (-1.0 / (w * b)) if abs(b) > 1e-18 else 99999e99
        d = abs(rs / x) if abs(x) > 1e-18 else 999999.0
        q = abs(x / rs) if abs(rs) > 1e-18 else 9999.0
        vals = {
            "Z": (st["h_mr0"] & 1, f"{z_mag:.4E}"),
            "Y": (st["h_mr0"] & 2, f"{abs(y):.4E}"),
            "PHASE": (st["h_mr0"] & 4, f"{phase:.2f}"),
            "CS": (st["h_mr0"] & 8, f"{cs:.4E}"),
            "CP": (st["h_mr0"] & 16, f"{cp:.4E}"),
            "D": (st["h_mr0"] & 32, f"{min(99999.0, d):.5f}"),
            "LS": (st["h_mr0"] & 64, f"{ls:.4E}"),
            "LP": (st["h_mr0"] & 128, f"{lp:.4E}"),
            "Q": (st["h_mr1"] & 1, f"{min(999.0, q):.2f}"),
            "RS": (st["h_mr1"] & 2, f"{rs:.4E}"),
            "G": (st["h_mr1"] & 4, f"{g:.4E}"),
            "RP": (st["h_mr1"] & 8, f"{rp:.4E}"),
            "X": (st["h_mr1"] & 16, f"{x:.4E}"),
            "B": (st["h_mr1"] & 32, f"{b:.4E}"),
        }
        order = ("Z", "Y", "PHASE", "CS", "CP", "D", "LS", "LP", "Q", "RS", "G", "RP", "X", "B")
        parts = []
        for k in order:
            on, formatted = vals[k]
            if on:
                parts.append(f"{k} {formatted}" if st["h_head"] else formatted)
        return ",".join(parts)

    def _chromex(self, c: str) -> str:
        cx = self._state["chromex"]
        s = (c or "").strip()
        if not s:
            return ""
        parts = s.split(None, 1)
        head = parts[0].upper()
        arg = parts[1].strip() if len(parts) > 1 else ""
        if head == "QM":
            return "\n".join(
                [
                    f" Firmware Version               :{cx['firmware']}",
                    f" Model Name                     :{cx['model']}",
                    " Design Angle                   :26.8",
                    " Power Up Configuration         :User data",
                    " Turret ID                      :1",
                    " Grating 1 ID                   :600",
                    " Grating 1 Blaze Wavelength     :300",
                    " Grating 1 Default Wavelength   :0.00",
                    " Grating 1 Maximum Wavelength   :3220.00",
                    " Grating 1 Default Scan Speed   :10",
                    " Grating 1 Maximum Scan Speed   :2000",
                    " Grating 2 ID                   :1200",
                    " Grating 2 Blaze Wavelength     :500",
                    " Grating 2 Default Wavelength   :0.00",
                    " Grating 2 Maximum Wavelength   :1610.00",
                    " Grating 2 Default Scan Speed   :10",
                    " Grating 2 Maximum Scan Speed   :1000",
                    " Grating 3 ID                   :1200",
                    " Grating 3 Blaze Wavelength     :750",
                    " Grating 3 Default Wavelength   :0.00",
                    " Grating 3 Maximum Wavelength   :1610.00",
                    " Grating 3 Default Scan Speed   :10",
                    " Grating 3 Maximum Scan Speed   :1000",
                    f" Current Grating                :{cx['grating']}",
                    " Default Grating                :3",
                    f" Current Wavelength             :{cx['wavelength']:.2f}",
                    f" Current Scan Speed             :{cx['scan_speed']:g}",
                    f" Current Entrance Slit Width    :{cx['entrance_slit']}",
                    " Default Entrance Slit Width    :20",
                    f" Current Exit Slit Width        :{cx['exit_slit']}",
                    " Default Exit Slit Width        :20",
                    " Current Fliter                 :0",
                    " Default Filter                 :0",
                    " Exit Mirror                    :Enable",
                    f" Exit Mirror Position           :{cx['exit_mirror']}",
                    " Exit Mirror Default            :Front",
                    " Entrance Mirror                :Disable",
                    " Entrance Mirror Position       : -",
                    " Entrance Mirror Default        : -",
                ]
            )
        if head == "QW":
            return f"   {cx['wavelength']:.2f}nm"
        if head == "QS":
            return f" Current Scan Speed : {cx['scan_speed']:g} nm/min"
        if head == "QE":
            return str(cx["entrance_slit"])
        if head == "QX":
            return str(cx["exit_slit"])
        if head == "GW":
            m = _NUM_RE.search(arg)
            if not m:
                return "--ERROR-- Unknown COMMAND."
            wl = float(m.group())
            max_wl = float(cx["max_wl"].get(cx["grating"], 1610.0))
            if wl < 0.0 or wl > max_wl:
                return "--ERROR-- Out of range."
            cx["wavelength"] = wl
            self._shared["chromex_wavelength_nm"] = wl
            return ""
        if head == "GS":
            m = _NUM_RE.search(arg)
            if not m:
                return "--ERROR-- Unknown COMMAND."
            g = int(float(m.group()))
            if g not in (1, 2, 3):
                return "--ERROR-- Out of range."
            cx["grating"] = g
            return ""
        if head == "AE":
            m = _NUM_RE.search(arg)
            if not m:
                return "--ERROR-- Unknown COMMAND."
            val = int(float(m.group()))
            if val != 0 and not (10 <= val <= 2000):
                return "--ERROR-- Out of range."
            cx["entrance_slit"] = val
            return ""
        if head == "AX":
            m = _NUM_RE.search(arg)
            if not m:
                return "--ERROR-- Unknown COMMAND."
            val = int(float(m.group()))
            if val != 0 and not (10 <= val <= 2000):
                return "--ERROR-- Out of range."
            cx["exit_slit"] = val
            return ""
        if head == "MS":
            m = _NUM_RE.search(arg)
            if not m:
                return "--ERROR-- Unknown COMMAND."
            mode = int(float(m.group()))
            if mode not in (1, 2):
                return "--ERROR-- Out of range."
            cx["exit_mirror"] = "Side" if mode == 1 else "Front"
            return ""
        if head == "AS":
            m = _NUM_RE.search(arg)
            if not m:
                return "--ERROR-- Unknown COMMAND."
            spd = float(m.group())
            if spd <= 0.0:
                return "--ERROR-- Out of range."
            cx["scan_speed"] = spd
            return ""
        return "--ERROR-- Unknown COMMAND."
