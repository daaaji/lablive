"""Newport 1936-R 광전류 검출기 드라이버 훅."""
from __future__ import annotations

import math
import re
import statistics
import time

from ..core.bus import Priority
from ..core.driver import BaseDriver

FS = [2.5e-9 * 10**k for k in range(8)]
OVER = 1e30
_NUM = re.compile(r"[-+]?\d+(?:\.\d*)?(?:[Ee][-+]?\d+)?")
STATE_QUERIES = (
    "PM:MODE?",
    "PM:UNITs?",
    "PM:Lambda?",
    "PM:AUTO?",
    "PM:RANge?",
    "PM:FILTer?",
    "PM:ANALOGFILTER?",
    "PM:DIGITALFILTER?",
    "PM:DS:INTerval?",
)


class Driver(BaseDriver):
    def __init__(self, spec, address, transport, device_id=None):
        super().__init__(spec, address, transport, device_id=device_id)
        self.range: int | None = None

    def echo_off(self) -> None:
        self.clear()
        self.raw_write("ECHO 0", pause=0.1)

    def save_state(self) -> dict[str, str]:
        return {q: self.raw_query(q) for q in STATE_QUERIES}

    def restore_state(self, st: dict[str, str]) -> None:
        def _i(k: str) -> int:
            return int(float(st[k]))

        self.raw_write("PM:DS:ENable 0")
        self.raw_write(f"PM:MODE {_i('PM:MODE?')}")
        self.raw_write(f"PM:UNITs {_i('PM:UNITs?')}")
        self.raw_write(f"PM:Lambda {_i('PM:Lambda?')}")
        # 반드시 FILTer 다음에 DIGITALFILTER (FILTer가 100으로 되돌림)
        self.raw_write(f"PM:FILTer {_i('PM:FILTer?')}")
        self.raw_write(f"PM:ANALOGFILTER {_i('PM:ANALOGFILTER?')}")
        self.raw_write(f"PM:DIGITALFILTER {_i('PM:DIGITALFILTER?')}")
        if _i("PM:AUTO?") == 0:
            self.raw_write("PM:AUTO 0")
            self.raw_write(f"PM:RANge {_i('PM:RANge?')}")
        else:
            self.raw_write("PM:AUTO 1")
        self.raw_write(f"PM:DS:INTerval {max(1, _i('PM:DS:INTerval?'))}")

    def configure_current(self, lambda_nm: int | None = None, digital_filter: int = 500) -> str:
        lam = [f"PM:Lambda {int(lambda_nm)}"] if lambda_nm else []
        filt = (
            ["PM:FILTer 2", "PM:ANALOGFILTER 0", f"PM:DIGITALFILTER {digital_filter}"]
            if digital_filter
            else ["PM:FILTer 0", "PM:ANALOGFILTER 0"]
        )
        for c in ["PM:DS:ENable 0", "PM:MODE 0", "PM:UNITs 0"] + lam + filt:
            self.raw_write(c, pause=0.03)
        return self.raw_query("PM:DIGITALFILTER?")

    def set_range(self, r: int) -> str:
        r = max(0, min(7, int(r)))
        self.raw_write("PM:AUTO 0")
        self.raw_write(f"PM:RANge {r}", pause=0.2)
        self.range = r
        return self.raw_query("PM:RANge?")

    @staticmethod
    def range_for(i_abs: float, headroom: float = 1.15, fill: float = 0.9) -> int:
        return next((r for r, fs in enumerate(FS) if i_abs * headroom <= fill * fs), 7)

    def read_A(self, priority: Priority = Priority.CONTROL) -> float:
        resp = self.raw_query("PM:P?", priority=priority)
        if not resp:
            return math.nan
        m = _NUM.search(resp)
        if not m:
            return math.nan
        v = float(m.group())
        return math.nan if abs(v) >= OVER else v

    def read_stats(self, n: int = 5, period: float = 0.04, autorange: bool = True, low: float = 0.03):
        for _ in range(9):
            r = self.range if self.range is not None else 7
            vals = []
            for _ in range(n):
                vals.append(self.read_A())
                if period > 0:
                    time.sleep(period)
            good = [v for v in vals if math.isfinite(v) and abs(v) <= 0.95 * FS[r]]
            if autorange and len(good) < len(vals) and r < 7:
                self.set_range(r + 1)
                continue
            if autorange and good and r > 0 and max(abs(v) for v in good) < low * FS[r]:
                nr = self.range_for(max(abs(v) for v in good))
                if nr < r:
                    self.set_range(nr)
                    continue
            if not good:
                return math.nan, math.nan, r, 0
            sd = statistics.stdev(good) if len(good) > 1 else 0.0
            return statistics.fmean(good), sd, r, len(good)
        return math.nan, math.nan, self.range, 0

    def safe_off(self, reason: str = "finish") -> bool:
        # 수동 검출기(출력 없음)
        self.transport.worker.emergency_cancel(self.device_id)
        return True
