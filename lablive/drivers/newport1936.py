"""Newport 1936-R 광전류 검출기 드라이버 훅."""
from __future__ import annotations

import math
import re
import statistics
import time

from typing import Any

from ..core.bus import Priority
from ..core.driver import BaseDriver

UNIT_CODES: dict[str, int] = {
    "A": 0,
    "V": 1,
    "W": 2,
    "W/cm2": 3,
    "J": 4,
    "J/cm2": 5,
    "dBm": 6,
}
_UNIT_LOOKUP = {k.lower(): (k, v) for k, v in UNIT_CODES.items()}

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

    def idn(self, priority: Priority = Priority.CONTROL) -> str:
        """전원 ON 기본값(ECHO 1)에서 '*IDN?'이 에코로 돌아오면 ECHO 0 후 재조회한다."""
        reply = super().idn(priority=priority)
        if reply.strip().upper().startswith("*IDN?") and "NEWPORT" not in reply.upper():
            self.echo_off()
            reply = super().idn(priority=priority)
        return reply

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

    def configure(
        self,
        units: str = "W",
        lambda_nm: int = 275,
        meas_mode: int = 0,
        range_mode: str = "auto_hw",
        range_idx: int = 5,
        filter_mode: int = 2,
        analog_filter: int = 0,
        digital_filter: int = 500,
    ) -> dict[str, Any]:
        """단위(W/A/W/cm2/dBm 등)·파장·측정모드·레인지·아날로그/디지털 필터 통합 설정.

        1936-R 주의: PM:FILTer가 PM:DIGITALFILTER를 100으로 되돌리므로
        반드시 FILTer → ANALOGFILTER → DIGITALFILTER 순서로 기록한다.
        """
        key = str(units or "W").strip().lower()
        if key not in _UNIT_LOOKUP:
            raise ValueError(f"지원하지 않는 1936-R 단위: {units!r} (지원: {list(UNIT_CODES)})")
        norm_unit, code = _UNIT_LOOKUP[key]
        lam = max(1, int(lambda_nm))
        df = max(1, min(10000, int(digital_filter)))
        cmds = [
            "PM:DS:ENable 0",
            f"PM:MODE {int(meas_mode)}",
            f"PM:UNITs {code}",
            f"PM:Lambda {lam}",
            f"PM:FILTer {int(filter_mode)}",
            f"PM:ANALOGFILTER {int(analog_filter)}",
            f"PM:DIGITALFILTER {df}",
        ]
        for c in cmds:
            self.raw_write(c, pause=0.03)
        if str(range_mode) == "auto_hw":
            self.raw_write("PM:AUTO 1", pause=0.05)
            self.range = None
        else:
            r = max(0, min(7, int(range_idx)))
            self.raw_write("PM:AUTO 0", pause=0.03)
            self.raw_write(f"PM:RANge {r}", pause=0.15)
            self.range = r
        return {
            "units": norm_unit,
            "lambda_nm": lam,
            "digital_filter": self.raw_query("PM:DIGITALFILTER?"),
            "range": self.raw_query("PM:RANge?"),
        }

    def read_value(self, priority: Priority = Priority.CONTROL) -> float:
        """현재 설정된 단위(W, A, W/cm2, dBm 등) 기준 측정값 반환. 과범위는 NaN."""
        return self.read_A(priority=priority)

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
        with self.transport.worker.emergency_stop(self.device_id, keep_latched=(reason == "estop")):
            self.last_safe_off_status = "passive"
            return True
