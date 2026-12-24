"""Hioki 3532-50 LCR HiTESTER 드라이버 훅 (9518-01 GP-IB Interface 매뉴얼 기준)."""
from __future__ import annotations

import math
import re
from typing import Any

from ..core.bus import Priority
from ..core.driver import BaseDriver

_NUM_RE = re.compile(r"[-+]?\d+(?:\.\d*)?(?:[Ee][-+]?\d+)?")

# 9518-01 매뉴얼 p.79: :MEASure:ITEM <MR0>,<MR1> 비트맵
MR0_BITS: dict[str, int] = {
    "Z": 1,
    "Y": 2,
    "PHASE": 4,
    "CS": 8,
    "CP": 16,
    "D": 32,
    "LS": 64,
    "LP": 128,
}
MR1_BITS: dict[str, int] = {
    "Q": 1,
    "RS": 2,
    "G": 4,
    "RP": 8,
    "X": 16,
    "B": 32,
}

# 9518-01 매뉴얼 p.77: :MEAS? 응답의 고정 출력 순서
RESPONSE_ORDER: tuple[str, ...] = (
    "Z",
    "Y",
    "PHASE",
    "CS",
    "CP",
    "D",
    "LS",
    "LP",
    "Q",
    "RS",
    "G",
    "RP",
    "X",
    "B",
)

# 사용자/플랫폼 표준 필드 이름 매핑
ITEM_FIELD: dict[str, str] = {
    "Z": "Z",
    "Y": "Y",
    "PHASE": "phase_deg",
    "CS": "Cs",
    "CP": "Cp",
    "D": "D",
    "LS": "Ls",
    "LP": "Lp",
    "Q": "Q",
    "RS": "Rs",
    "G": "G",
    "RP": "Rp",
    "X": "X",
    "B": "B",
}

_FIELD_TO_ITEM = {v.upper(): k for k, v in ITEM_FIELD.items()}
_FIELD_TO_ITEM.update({k: k for k in ITEM_FIELD})

_ESR_BITS = (
    (5, "CME(Command error)"),
    (4, "EXE(Execution error)"),
    (3, "DDE(Device dependent error)"),
    (2, "QYE(Query error)"),
)

DEFAULT_ITEMS = ("Z", "PHASE", "CP", "D")


def encode_items(items: list[str] | tuple[str, ...]) -> tuple[int, int, list[str]]:
    """항목 이름 목록을 (MR0, MR1, 정규화된 항목 목록)으로 변환."""
    mr0 = 0
    mr1 = 0
    selected: set[str] = set()
    for raw in items:
        key = _FIELD_TO_ITEM.get(str(raw).strip().upper())
        if key is None:
            raise ValueError(f"Hioki 3532-50에서 지원하지 않는 측정 항목: {raw!r}")
        if key in MR0_BITS:
            mr0 |= MR0_BITS[key]
        else:
            mr1 |= MR1_BITS[key]
        selected.add(key)
    ordered = [k for k in RESPONSE_ORDER if k in selected]
    return mr0, mr1, ordered


def decode_items(mr0: int, mr1: int) -> list[str]:
    """(MR0, MR1) 정수 비트맵을 응답 순서대로 항목 목록으로 복원."""
    out: list[str] = []
    for k in RESPONSE_ORDER:
        if k in MR0_BITS and (mr0 & MR0_BITS[k]):
            out.append(k)
        elif k in MR1_BITS and (mr1 & MR1_BITS[k]):
            out.append(k)
    return out


def _sanitize_value(item: str, val: float) -> float:
    """9518-01 매뉴얼 p.94: 오버플로우/언더플로우 센티넬을 NaN으로 변환."""
    av = abs(val)
    if item == "PHASE":
        return math.nan if av >= 999.0 else val
    if item == "D":
        return math.nan if av >= 999990.0 else val
    if item == "Q":
        return math.nan if av >= 9990.0 else val
    return math.nan if av >= 9e99 else val


def parse_measure_response(resp: str, items: list[str]) -> dict[str, float]:
    """`:MEAS?` 응답 문자열(헤더 ON/OFF 모두 허용)을 {필드명: 값}으로 파싱."""
    tokens = [t.strip() for t in resp.replace(";", ",").split(",") if t.strip()]
    vals: list[float] = []
    for tok in tokens:
        # 헤더가 켜진 경우("Z 31.981E+03") 숫자만 추출
        m = _NUM_RE.search(tok)
        vals.append(float(m.group()) if m else math.nan)
    out: dict[str, float] = {}
    for item, val in zip(items, vals):
        out[ITEM_FIELD[item]] = _sanitize_value(item, val)
    return out


class Driver(BaseDriver):
    def __init__(self, spec, address, transport, device_id=None):
        super().__init__(spec, address, transport, device_id=device_id)
        self._items: list[str] = ["Z", "PHASE"]
        self._trig_mode: str = "INT"

    def errors(self, limit: int = 1, priority: Priority = Priority.CONTROL) -> list[str]:
        """9518-01은 :SYST:ERR? 대신 *ESR? 비트 레지스터를 사용 (매뉴얼 p.23, 36)."""
        resp = self.raw_query("*ESR?", priority=priority)
        m = _NUM_RE.search(resp or "")
        if not m:
            return []
        esr = int(float(m.group()))
        errs = [f"ESR bit{b}: {msg}" for b, msg in _ESR_BITS if esr & (1 << b)]
        return errs

    def _strip_val(self, resp: str) -> str:
        s = (resp or "").strip()
        if " " in s:
            return s.split(None, 1)[1].strip()
        return s

    def status_summary(self, priority: Priority = Priority.CONTROL) -> dict[str, Any]:
        """장비 설정을 변경(*RST 등)하지 않는 읽기 전용 상태 점검."""
        idn = self.idn(priority=priority)
        freq = self._strip_val(self.raw_query(":FREQ?", priority=priority))
        lev_mode = self._strip_val(self.raw_query(":LEV?", priority=priority))
        lev_v = self._strip_val(self.raw_query(":LEV:VOLT?", priority=priority))
        rng_auto = self._strip_val(self.raw_query(":RANG:AUTO?", priority=priority))
        speed = self._strip_val(self.raw_query(":SPEE?", priority=priority))
        avg = self._strip_val(self.raw_query(":AVER?", priority=priority))
        item_raw = self._strip_val(self.raw_query(":MEAS:ITEM?", priority=priority))
        trig = self._strip_val(self.raw_query(":TRIG?", priority=priority))
        errs = self.errors(priority=priority)

        nums = [int(float(x)) for x in _NUM_RE.findall(item_raw)]
        items = decode_items(nums[0], nums[1]) if len(nums) >= 2 else list(self._items)
        self._items = items
        self._trig_mode = "EXT" if trig.upper().startswith("EXT") else "INT"
        return {
            "idn": idn,
            "freq_Hz": float(freq) if _NUM_RE.search(freq) else math.nan,
            "level_mode": lev_mode,
            "level_V": float(lev_v) if _NUM_RE.search(lev_v) else math.nan,
            "range_auto": rng_auto,
            "speed": speed,
            "averaging": avg,
            "items": [ITEM_FIELD[k] for k in items],
            "trigger": trig,
            "errors": errs,
        }

    def configure(
        self,
        level_mode: str = "V",
        level_v: float = 0.5,
        level_i: float = 0.01,
        speed: str = "NORMAL",
        averaging: int | str = "OFF",
        range_auto: bool = True,
        trigger: str = "EXT",
        trig_delay_s: float = 0.0,
        items: list[str] | tuple[str, ...] = DEFAULT_ITEMS,
    ) -> list[str]:
        """매뉴얼 기준 초기 설정 (:HEAD OFF → *CLS → 레벨/속도/평균/트리거/항목)."""
        mode_u = level_mode.strip().upper()
        if mode_u not in ("V", "CV", "CC"):
            raise ValueError(f"level_mode는 V/CV/CC 중 하나여야 함: {level_mode!r}")
        speed_u = speed.strip().upper()
        if speed_u not in ("FAST", "NORMAL", "SLOW", "SLOW2"):
            raise ValueError(f"speed는 FAST/NORMAL/SLOW/SLOW2 중 하나여야 함: {speed!r}")
        trig_u = "EXT" if trigger.strip().upper().startswith("EXT") else "INT"

        mr0, mr1, ordered = encode_items(items)
        if not ordered:
            raise ValueError("최소 1개 이상의 측정 항목(items)이 필요함")

        avg_str = "OFF" if str(averaging).strip().upper() in ("OFF", "0", "1", "NONE") else str(int(averaging))

        self.clear()
        cmds = [
            ":HEAD OFF",
            "*CLS",
            f":LEV {mode_u}",
        ]
        if mode_u == "V":
            cmds.append(f":LEV:VOLT {float(level_v):.3f}")
        elif mode_u == "CV":
            cmds.append(f":LEV:CVOLT {float(level_v):.3f}")
        else:
            cmds.append(f":LEV:CCURR {float(level_i):.6E}")
        cmds.extend(
            [
                f":SPEE {speed_u}",
                f":AVER {avg_str}",
                f":RANG:AUTO {'ON' if range_auto else 'OFF'}",
                f":TRIG {trig_u}",
                f":TRIG:DELA {max(0.0, min(9.99, float(trig_delay_s))):.2f}",
                f":MEAS:ITEM {mr0},{mr1}",
            ]
        )
        for c in cmds:
            self.raw_write(c)
        self.raw_query("*OPC?")
        self._items = ordered
        self._trig_mode = trig_u
        return ordered

    def set_frequency(self, freq_hz: float) -> None:
        f = float(freq_hz)
        if not (42.0 <= f <= 5.0e6):
            raise ValueError(f"Hioki 3532-50 주파수 범위는 42 Hz ~ 5 MHz (입력: {f})")
        # 매뉴얼 p.41/78: :MEAS?만 비순차(overlap) 명령이므로 *WAI로 동기화
        self.raw_write(f":FREQ {f:.6g};*WAI")

    def measure_once(
        self,
        items: list[str] | None = None,
        read_monitor: bool = False,
        priority: Priority = Priority.CONTROL,
    ) -> dict[str, float]:
        """단발 측정 1회. EXT 모드면 *TRG;:MEAS?, INT 모드면 :MEAS? 사용."""
        if items is not None:
            mr0, mr1, ordered = encode_items(items)
            self.raw_write(f":MEAS:ITEM {mr0},{mr1}", priority=priority)
            self._items = ordered
        cmd = "*TRG;:MEAS?" if self._trig_mode == "EXT" else ":MEAS?"
        resp = self.raw_query(cmd, priority=priority)
        row = parse_measure_response(resp, self._items)
        if read_monitor:
            mon = self.raw_query(":DISP:MONI?", priority=priority)
            mvals = [float(x) for x in _NUM_RE.findall(mon or "")]
            if len(mvals) >= 2:
                row["V_moni"] = mvals[0]
                row["I_moni"] = mvals[1]
        return row

    def safe_off(self, reason: str = "finish") -> bool:
        """최소 테스트 신호(0.010 V 개방전압 모드) 및 내부 트리거로 안전 복귀."""
        with self.transport.worker.emergency_stop(self.device_id, keep_latched=(reason == "estop")):
            try:
                self.raw_write(":LEV V", priority=Priority.EMERGENCY)
                self.raw_write(":LEV:VOLT 0.010", priority=Priority.EMERGENCY)
                self.raw_write(":TRIG INT", priority=Priority.EMERGENCY)
                self._trig_mode = "INT"
                self.last_safe_off_status = "unverified"
                return True
            except Exception:  # noqa: BLE001
                self.last_safe_off_status = "failed"
                return False
