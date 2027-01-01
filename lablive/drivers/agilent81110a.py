"""Agilent/HP 81110A 펄스 발생기 드라이버 훅."""
from __future__ import annotations

import time

from ..core.bus import Priority
from ..core.driver import BaseDriver
from ..output_state import OUTPUTS, output_state


class Driver(BaseDriver):
    def setup_pulse(
        self,
        period_s: float = 1e-6,
        width_s: float = 100e-9,
        high_v: float = 1.0,
        low_v: float = 0.0,
        tran_s: float = 2e-9,
        source: str = "INT2",
    ) -> dict[str, float]:
        """TDR/펄스 출력 설정 후 레벨 되읽기 검증 및 출력 ON."""
        cmds = [
            "*RST",
            "*CLS",
            ":ARM:SOUR IMM",
            f":TRIG:SOUR {source}",
            ":DIG:PATT OFF",
            f":PULS:PER {period_s:.6g}",
            f":PULS:WIDT1 {width_s:.6g}",
            f":PULS:TRAN1 {tran_s:.6g}",
            ":OUTP1:IMP:EXT 50OHM",
            ":HOLD VOLT",
            f":VOLT1:HIGH {high_v:.6g}V",
            f":VOLT1:LOW {low_v:.6g}V",
        ]
        for c in cmds:
            self.raw_write(c)
        hi = float(self.raw_query(":VOLT1:HIGH?"))
        lo = float(self.raw_query(":VOLT1:LOW?"))
        if abs(hi - high_v) > max(0.1, 0.1 * abs(high_v)) or abs(lo - low_v) > max(0.1, 0.1 * abs(low_v)):
            raise RuntimeError(f"81110A 레벨 되읽기 이상: HIGH={hi}, LOW={lo} (기대 {high_v}, {low_v})")
        self.raw_write(":OUTP1 ON")
        time.sleep(0.15)
        errs = self.errors()
        if errs:
            self.safe_off()
            raise RuntimeError("81110A 설정 오류: " + "; ".join(errs))
        return {"high_v": hi, "low_v": lo, "period_s": period_s, "width_s": width_s, "tran_s": tran_s}

    def output(self, ch: int, on: bool) -> None:
        pri = Priority.CONTROL if on else Priority.EMERGENCY
        self.raw_write(f":OUTP{int(ch)} {'ON' if on else 'OFF'}", priority=pri)

    def configure_base(self, high_v: float = 1.0, low_v: float = 0.0, ext_imp: str = "50OHM") -> dict[str, float]:
        """출력 OFF → *RST/*CLS → 50 Ω 기준 전압·트리거 기본 설정 후 레벨 되읽기."""
        self.safe_off(reason="init")
        cmds = [
            "*RST",
            "*CLS",
            ":HOLD VOLT",
            ":VOLT1:LIM:STAT OFF",
            ":OUTP1:IMP 50OHM",
            f":OUTP1:IMP:EXT {ext_imp}",
            f":VOLT1:HIGH {high_v:.6g}",
            f":VOLT1:LOW {low_v:.6g}",
            ":ARM:SOUR IMM",
            ":TRIG:COUN 1",
            ":DIG:PATT OFF",
            ":PULS:TRAN1:TRA:AUTO ON",
        ]
        for c in cmds:
            self.raw_write(c)
        self.raw_query("*OPC?")
        errs = self.errors()
        if errs:
            raise RuntimeError("81110A 초기화 오류: " + "; ".join(errs))
        return self.readback_levels()

    def set_timing(
        self,
        period_s: float,
        width_s: float,
        tran_s: float | None = 2e-9,
        source: str | None = None,
    ) -> list[str]:
        """주기·폭 충돌을 피하기 위해 순서(폭→주기 또는 주기→폭)를 맞춰 설정한다."""
        if source:
            self.raw_write(f":TRIG:SOUR {source}")
        cur_per = float(self.raw_query(":PULS:PER?"))
        if period_s < cur_per:
            self.raw_write(f":PULS:WIDT1 {width_s:.6g}")
            self.raw_write(f":PULS:PER {period_s:.6g}")
        else:
            self.raw_write(f":PULS:PER {period_s:.6g}")
            self.raw_write(f":PULS:WIDT1 {width_s:.6g}")
        self.raw_write(":PULS:TRAN1:TRA:AUTO ON")
        if tran_s is not None:
            self.raw_write(f":PULS:TRAN1 {tran_s:.6g}")
        else:
            self.raw_write(":PULS:TRAN1 2NS")
        self.raw_query("*OPC?")
        return self.errors()

    def readback_levels(self) -> dict[str, float]:
        return {
            "high": float(self.raw_query(":VOLT1:HIGH?")),
            "low": float(self.raw_query(":VOLT1:LOW?")),
            "lim": float(self.raw_query(":VOLT1:LIM?")),
            "lim_low": float(self.raw_query(":VOLT1:LIM:LOW?")),
        }

    def safe_off(self, reason: str = "finish") -> bool:
        """EMERGENCY 우선순위로 OUT1/OUT2를 모두 끄고 확인."""
        self.last_safe_off_status = "unverified"
        channels = OUTPUTS["agilent81110a"]
        ok = True
        with self.transport.worker.emergency_stop(self.device_id, keep_latched=(reason == "estop")):
            # Send both OFF commands before waiting for either readback.
            for channel in channels:
                try:
                    self.raw_write(channel + " OFF", priority=Priority.EMERGENCY)
                except Exception:
                    ok = False
            for channel in channels:
                try:
                    reply = self.raw_query(channel + "?", priority=Priority.EMERGENCY)
                    if output_state("agilent81110a", reply) != "OFF":
                        ok = False
                except Exception:  # noqa: BLE001
                    ok = False
        self.last_safe_off_status = "verified_off" if ok else "failed"
        return ok
