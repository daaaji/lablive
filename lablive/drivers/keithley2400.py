"""Keithley 2400 SMU 드라이버 훅 (버스 스케줄러 기반, RS-232 / GPIB 공통)."""
from __future__ import annotations

import math
import re
import time

from ..core.bus import Priority
from ..core.driver import BaseDriver
from ..output_state import output_is_on, output_state

_NUM = re.compile(r"[-+]?\d+(?:\.\d*)?(?:[Ee][-+]?\d+)?")


class Driver(BaseDriver):
    def __init__(self, spec, address, transport, device_id=None):
        super().__init__(spec, address, transport, device_id=device_id)
        self.mode: str | None = None
        self._rng: float | None = None

    def clear_and_cls(self) -> None:
        self.clear()
        self.raw_write("*CLS", pause=0.05)

    def setup_current_source(self, compliance_v: float, rsense: bool = False, nplc: float = 1.0):
        vr = 20 if compliance_v <= 21 else 200
        self.clear()
        cmds = [
            "*CLS",
            ":OUTP OFF",
            f":SYST:RSEN {'ON' if rsense else 'OFF'}",
            ":SOUR:FUNC CURR",
            ":SOUR:CURR:MODE FIX",
            ":SOUR:CURR:RANG:AUTO OFF",
            ":SOUR:CURR:LEV 0",
            ":SOUR:CURR:RANG 1e-3",
            ":SENS:FUNC:CONC OFF",
            ':SENS:FUNC "VOLT"',
            f":SENS:VOLT:PROT {compliance_v:g}",
            f":SENS:VOLT:RANG {vr}",
            f":SENS:VOLT:NPLC {nplc:g}",
            ":FORM:ELEM VOLT,CURR",
        ]
        failed = [c for c in cmds if not self.raw_ws(c)]
        self.mode, self._rng = "I", 1e-3
        return failed, self.errors()

    def set_current(self, amps: float, auto_range: bool = True) -> bool:
        """range 상승 시 range→level, 하강 시 level→range 순서 보장."""
        if not auto_range:
            return self.raw_ws(f":SOUR:CURR:LEV {amps:.6g}")
        rng = next((r for r in (1e-6, 1e-5, 1e-4, 1e-3, 1e-2, 1e-1, 1.0) if abs(amps) <= 1.05 * r), 1.0)
        if self._rng is None or rng >= self._rng:
            ok = self.raw_ws(f":SOUR:CURR:RANG {rng:g}") and self.raw_ws(f":SOUR:CURR:LEV {amps:.6g}")
        else:
            ok = self.raw_ws(f":SOUR:CURR:LEV {amps:.6g}") and self.raw_ws(f":SOUR:CURR:RANG {rng:g}")
        self._rng = rng
        return ok

    def setup_voltage_source(self, ilim: float, rsense: bool = False, nplc: float = 1.0, vrange: float = 20.0):
        self.clear()
        cmds = [
            "*CLS",
            ":OUTP OFF",
            f":SYST:RSEN {'ON' if rsense else 'OFF'}",
            ":SOUR:FUNC VOLT",
            ":SOUR:VOLT:MODE FIX",
            f":SOUR:VOLT:RANG {vrange:g}",
            ":SOUR:VOLT:LEV 0",
            ":SENS:FUNC:CONC ON",
            ':SENS:FUNC "VOLT","CURR"',
            f":SENS:CURR:PROT {ilim:g}",
            ":SENS:CURR:RANG:AUTO ON",
            f":SENS:CURR:NPLC {nplc:g}",
            ":FORM:ELEM VOLT,CURR",
        ]
        failed = [c for c in cmds if not self.raw_ws(c)]
        self.mode = "V"
        return failed, self.errors()

    def set_voltage(self, volts: float) -> bool:
        return self.raw_ws(f":SOUR:VOLT:LEV {volts:.6g}")

    def output(self, on: bool) -> bool:
        return self.raw_ws(":OUTP ON" if on else ":OUTP OFF", priority=Priority.CONTROL if on else Priority.EMERGENCY)

    def output_is_on(self, priority: Priority = Priority.CONTROL) -> bool:
        return output_is_on("keithley2400", self.raw_query(":OUTP?", priority=priority))

    def verify_current(self, amps: float):
        func = self.raw_query(":SOUR:FUNC?").strip('"')
        lev = self.raw_query(":SOUR:CURR:LEV?")
        try:
            ok = func.startswith("CURR") and abs(float(lev) - amps) <= 1e-6 + 1e-4 * abs(amps)
        except ValueError:
            ok = False
        return ok, func, lev

    def read(self, priority: Priority = Priority.CONTROL) -> tuple[float, float]:
        resp = self.raw_query(":READ?", priority=priority)
        if resp is None:
            return math.nan, math.nan
        v = [float(x) for x in _NUM.findall(resp)]
        return (v[0], v[1]) if len(v) >= 2 else (math.nan, math.nan)

    def tripped(self, priority: Priority = Priority.CONTROL) -> bool:
        mode = self.mode
        if mode is None:
            # An externally configured source can change between standalone reads.
            func = (self.raw_query(":SOUR:FUNC?", priority=priority) or "").strip().strip('"').upper()
            mode = {"VOLT": "V", "VOLTAGE": "V", "CURR": "I", "CURRENT": "I"}.get(func)
        if mode not in ("V", "I"):
            raise RuntimeError("2400 소스 모드를 확인할 수 없어 Trip 판독 불가")
        q = ":SENS:CURR:PROT:TRIP?" if mode == "V" else ":SENS:VOLT:PROT:TRIP?"
        resp = self.raw_query(q, priority=priority)
        return bool(resp and resp.strip().endswith("1"))

    def safe_off(self, tries: int = 10, reason: str = "finish") -> bool:
        """EMERGENCY 우선순위로 대기 명령을 취소하고 OUTPUT OFF 및 레벨 0을 확인."""
        self.last_safe_off_status = "unverified"
        with self.transport.worker.emergency_stop(self.device_id, keep_latched=(reason == "estop")):
            for attempt in range(tries):
                try:
                    self.raw_write(":OUTP OFF", pause=0.02, priority=Priority.EMERGENCY)
                    lvl_cmd = ":SOUR:VOLT:LEV 0" if self.mode == "V" else ":SOUR:CURR:LEV 0"
                    self.raw_write(lvl_cmd, pause=0.02, priority=Priority.EMERGENCY)
                    reply = self.raw_query(":OUTP?", priority=Priority.EMERGENCY)
                    if output_state("keithley2400", reply) == "OFF":
                        self.last_safe_off_status = "verified_off"
                        return True
                except NotImplementedError:
                    break
                except Exception:  # noqa: BLE001
                    pass
                if attempt + 1 == tries:
                    break
                try:
                    self.transport.reopen(priority=Priority.EMERGENCY)
                except Exception:  # noqa: BLE001
                    time.sleep(0.5)
        self.last_safe_off_status = "failed"
        return False
