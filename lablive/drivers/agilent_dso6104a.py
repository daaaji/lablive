"""Agilent DSO6104A 오실로스코프 드라이버 훅 (USB-B USBTMC / GPIB 공통)."""
from __future__ import annotations

from ..core.bus import Priority
from ..core.driver import BaseDriver


class Driver(BaseDriver):
    def setup_tdr_channel(self, channel: int = 1, avg_count: int = 64) -> None:
        ch = int(channel)
        cmds = [
            "*CLS",
            ":TIM:MODE MAIN",
            f":CHAN{ch}:DISP ON",
            f":CHAN{ch}:IMP ONEM",
            f":CHAN{ch}:COUP DC",
            f":CHAN{ch}:PROB 1",
            f":CHAN{ch}:BWL OFF",
            f":CHAN{ch}:SCAL 0.5",
            f":CHAN{ch}:OFFS 1.0",
            ":TIM:SCAL 5E-9",
            ":TIM:REF LEFT",
            ":TIM:POS -5E-9",
            ":TRIG:MODE EDGE",
            f":TRIG:EDGE:SOUR CHAN{ch}",
            ":TRIG:EDGE:SLOP POS",
            ":TRIG:EDGE:LEV 0.25",
            ":ACQ:TYPE AVER",
            f":ACQ:COUN {int(avg_count)}",
            f":WAV:SOUR CHAN{ch}",
            ":WAV:FORM WORD",
            ":WAV:BYT LSBF",
            ":WAV:UNS ON",
            ":WAV:POIN:MODE NORM",
        ]
        for c in cmds:
            self.raw_write(c)

    def acquire_waveform(self, channel: int = 1, points: int = 1000, fmt: str = "WORD"):
        """대용량 파형 획득 (BULK 구간에서 동일 장비 POLL 자동 일시정지)."""
        ch = int(channel)
        fmt_u = fmt.upper()
        with self.transport.worker.bulk_context(self.device_id):
            self.raw_write(f":WAV:SOUR CHAN{ch}", priority=Priority.BULK)
            self.raw_write(f":WAV:FORM {fmt_u}", priority=Priority.BULK)
            self.raw_write(f":DIG CHAN{ch}", priority=Priority.BULK)
            self.raw_query("*OPC?", priority=Priority.BULK)
            self.raw_write(f":WAV:POIN {int(points)}", priority=Priority.BULK)
            pre = [float(x) for x in self.raw_query(":WAV:PRE?", priority=Priority.BULK).split(",")]
            xinc, xorg, xref, yinc, yorg, yref = pre[4], pre[5], pre[6], pre[7], pre[8], pre[9]
            if fmt_u == "WORD":
                raw = self.transport.query_binary_values(
                    ":WAV:DATA?", datatype="H", is_big_endian=False, priority=Priority.BULK
                )
            else:
                self.raw_write(":WAV:DATA?", priority=Priority.BULK)
                block = self.transport.read_raw(priority=Priority.BULK)
                nd = int(block[1:2])
                ln = int(block[2 : 2 + nd])
                raw = list(block[2 + nd : 2 + nd + ln])
            t = [(i - xref) * xinc + xorg for i in range(len(raw))]
            v = [(r - yref) * yinc + yorg for r in raw]
            return t, v

    def _read_byte_block(self) -> bytes:
        self.raw_write(":WAV:DATA?", priority=Priority.BULK)
        raw = self.transport.read_raw(priority=Priority.BULK)
        nd = int(raw[1:2])
        ln = int(raw[2 : 2 + nd])
        data = raw[2 + nd : 2 + nd + ln]
        if raw[:1] != b"#" or len(data) != ln:
            raise ValueError(f"스코프 바이너리 블록 오류 (기대 {ln}, 수신 {len(data)})")
        return data

    def acquire_raw_byte(self, channel: int = 1, max_points: int = 2000000) -> tuple[list[float], bytes]:
        """STOP(:DIG) 후 RAW 메모리 원본(BYTE)과 preamble을 획득한다."""
        ch = int(channel)
        with self.transport.worker.bulk_context(self.device_id):
            self.raw_write(f":DIG CHAN{ch}", priority=Priority.BULK)
            self.raw_query("*OPC?", priority=Priority.BULK)
            self.raw_write(f":WAV:SOUR CHAN{ch}", priority=Priority.BULK)
            self.raw_write(":WAV:FORM BYTE", priority=Priority.BULK)
            self.raw_write(":WAV:POIN:MODE RAW", priority=Priority.BULK)
            avail = int(float(self.raw_query(":ACQ:POIN?", priority=Priority.BULK)))
            self.raw_write(f":WAV:POIN {min(avail, int(max_points))}", priority=Priority.BULK)
            self.raw_query("*OPC?", priority=Priority.BULK)
            pre = [float(x) for x in self.raw_query(":WAV:PRE?", priority=Priority.BULK).split(",")]
            data = self._read_byte_block()
            return pre, data

    def acquire_dual_channel(
        self, mode: str = "RAW", max_points: int = 2000000
    ) -> dict[int, tuple[float, float, float, list[float]]]:
        """CH1, CH2 동시 단발 획득 → {ch: (xinc, xorg, xref, voltages)}."""
        mode_u = mode.upper()
        out: dict[int, tuple[float, float, float, list[float]]] = {}
        with self.transport.worker.bulk_context(self.device_id):
            self.raw_write(":DIG CHAN1,CHAN2", priority=Priority.BULK)
            self.raw_query("*OPC?", priority=Priority.BULK)
            for ch in (1, 2):
                self.raw_write(f":WAV:SOUR CHAN{ch}", priority=Priority.BULK)
                self.raw_write(":WAV:FORM BYTE", priority=Priority.BULK)
                self.raw_write(f":WAV:POIN:MODE {mode_u}", priority=Priority.BULK)
                if mode_u == "RAW":
                    avail = int(float(self.raw_query(":ACQ:POIN?", priority=Priority.BULK)))
                    self.raw_write(f":WAV:POIN {min(avail, int(max_points))}", priority=Priority.BULK)
                else:
                    self.raw_write(":WAV:POIN 1000", priority=Priority.BULK)
                self.raw_query("*OPC?", priority=Priority.BULK)
                pre = [float(x) for x in self.raw_query(":WAV:PRE?", priority=Priority.BULK).split(",")]
                data = self._read_byte_block()
                xinc, xorg, xref, yinc, yorg, yref = pre[4], pre[5], pre[6], pre[7], pre[8], pre[9]
                v = [(b - yref) * yinc + yorg for b in data]
                out[ch] = (xinc, xorg, xref, v)
        return out

    def measure_scalar(self, kind: str, channel: int = 1) -> float:
        """스칼라 자동 측정 (PER, PWID, VTOP, VBAS, RIS, FALL, COUN)."""
        cmd = f":MEAS:{kind.upper()}? CHAN{int(channel)}"
        return float(self.raw_query(cmd, priority=Priority.CONTROL))

    def run_free(self) -> None:
        self.raw_write(":RUN", priority=Priority.CONTROL)

    def safe_off(self, reason: str = "finish") -> bool:
        with self.transport.worker.emergency_stop(self.device_id, keep_latched=(reason == "estop")):
            try:
                self.raw_write(":RUN", priority=Priority.EMERGENCY)
                self.last_safe_off_status = "unverified"
                return True
            except Exception:  # noqa: BLE001
                self.last_safe_off_status = "failed"
                return False
