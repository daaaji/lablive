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

    def run_free(self) -> None:
        self.raw_write(":RUN", priority=Priority.CONTROL)

    def safe_off(self) -> bool:
        self.transport.worker.emergency_cancel(self.device_id)
        try:
            self.raw_write(":RUN", priority=Priority.EMERGENCY)
            return True
        except Exception:  # noqa: BLE001
            return False
