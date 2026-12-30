"""장비별 동작 모드(Instrument Mode) 레지스트리 및 실행기.

노드 = 장비 자체(`Keithley 2400`, `Hioki 3532-50`, `Newport 1936-R`, ...),
각 장비가 여러 동작 모드(예: DC Bias Hold, Voltage Segment Sweep, C-f Sweep 등)를 가진다.
- 내장 모드 + `<home>/modes/*.yaml` (SCPI 시퀀스 또는 base_mode 파라미터 오버라이드) +
  `<home>/modes/*.py` (InstrumentMode 서브클래스) 자동 로드.
- Hold 모드(hold=True)는 다음 단계(예: Wait -> 3532-50 C-f) 동안 출력을 유지하고,
  전체 워크플로우 종료/오류/중단/ESTOP 시 일괄 safe_off() 된다.
"""
from __future__ import annotations

import importlib.util
import math
import os
import re
import sys
import threading
import time
from contextlib import nullcontext
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Callable

import yaml

from .recipe import coerce_param
from .parameters import MAX_POINTS
from .safety import SafetyCheck
from .stability import WAIT_UNTIL_OUTPUTS

DRIVER_LABELS: dict[str, str] = {
    "keithley2400": "Keithley 2400",
    "hioki3532": "Hioki 3532-50",
    "newport1936": "Newport 1936-R",
    "agilent81110a": "Agilent 81110A",
    "agilent_dso6104a": "DSO6104A",
    "chromex250is": "NEO Chromex 250is",
    "sim_temperature": "모의 온도 제어기 (SIM)",
    "control": "제어 / 대기",
}

_SEG_STEP_RE = re.compile(
    r"^\s*([-+]?\d+(?:\.\d*)?(?:[Ee][-+]?\d+)?)\s*(?:->|~|:to:)\s*([-+]?\d+(?:\.\d*)?(?:[Ee][-+]?\d+)?)\s*(?::\s*([-+]?\d+(?:\.\d*)?(?:[Ee][-+]?\d+)?)|/\s*(\d+))?\s*$"
)


def parse_voltage_segments(spec: str) -> list[tuple[int, float]]:
    """다중 전압 구간 문자열을 [(seg_idx, voltage_V), ...] 리스트로 파싱.

    지원 형식:
      - "0->2:0.2, 2->-2:0.2, -2->0:0.2"  (시작->끝:간격)
      - "0->2/10, 2->0/10"               (시작->끝/점수)
      - "0, 1, 2, 1, 0"                  (직접 나열)
    """
    out: list[tuple[int, float]] = []
    parts = [p.strip() for p in (spec or "").split(",") if p.strip()]
    if not parts:
        raise ValueError("세그먼트 문자열이 비어 있습니다 (예: 0->2:0.5, 2->-2:0.5, -2->0:0.5)")

    for seg_idx, part in enumerate(parts, start=1):
        m = _SEG_STEP_RE.match(part)
        if m:
            start = float(m.group(1))
            end = float(m.group(2))
            step_s = m.group(3)
            count_s = m.group(4)
            if count_s is not None:
                n = max(2, int(count_s))
                pts = [start + (end - start) * i / (n - 1) for i in range(n)]
            else:
                step = abs(float(step_s)) if step_s is not None else max(0.1, abs(end - start) / 5.0)
                if step <= 0:
                    raise ValueError(f"세그먼트 간격(step)은 양수여야 함: {part!r}")
                diff = end - start
                if diff == 0:
                    pts = [start]
                else:
                    n_steps = max(1, int(math.ceil(abs(diff) / step - 1e-9)))
                    pts = [start + diff * i / n_steps for i in range(n_steps + 1)]
            # 이전 세그먼트 끝점과 동일 시작점이면 중복 제거
            for idx_p, v in enumerate(pts):
                if idx_p == 0 and out and abs(out[-1][1] - v) <= 1e-9:
                    continue
                out.append((seg_idx, round(v, 9)))
        else:
            val = float(part)
            out.append((seg_idx, val))
    return out


def build_freq_sweep(
    f_start: float,
    f_stop: float,
    points: int = 25,
    log_scale: bool = True,
    step_hz: float = 0.0,
    freq_segments: str = "",
) -> list[float]:
    """Hioki 3532-50 주파수 스윕 리스트 생성 (42 Hz ~ 5 MHz).

    우선순위:
      1) freq_segments 비어있지 않으면 구간별 파싱 (예: "50->100:10, 100->1000:100, 1e3->1e5:5e3")
      2) step_hz > 0이면 선형 간격으로 생성 (상승/하강 모두 지원, 끝점 포함)
      3) 그 외에는 points + log_scale 기반 생성
    """
    seg_str = str(freq_segments or "").strip()
    step = float(step_hz or 0.0)
    f0 = float(f_start)
    f1 = float(f_stop)

    if seg_str:
        freqs = [float(f) for _, f in parse_voltage_segments(seg_str)]
    elif step > 0.0:
        if f0 == f1:
            freqs = [f0]
        else:
            sign = 1.0 if f1 > f0 else -1.0
            tol = 1e-9 * max(1.0, abs(f1))
            freqs = []
            k = 0
            while True:
                f = f0 + k * sign * step
                if sign > 0 and f > f1 + tol:
                    break
                if sign < 0 and f < f1 - tol:
                    break
                freqs.append(round(f, 9))
                k += 1
            if not freqs or abs(freqs[-1] - f1) > tol:
                freqs.append(f1)
    else:
        n = max(1, int(points))
        if n == 1 or f0 == f1:
            freqs = [f0]
        elif log_scale:
            if f0 <= 0.0 or f1 <= 0.0:
                raise ValueError(f"로그 스윕 주파수는 양수여야 함 (입력: {f0} ~ {f1})")
            a, b = math.log10(f0), math.log10(f1)
            freqs = [10.0 ** (a + (b - a) * i / (n - 1)) for i in range(n)]
        else:
            freqs = [f0 + (f1 - f0) * i / (n - 1) for i in range(n)]

    _validate_3532_frequencies(freqs)
    return freqs


def _validate_3532_frequencies(freqs):
    if not freqs:
        raise ValueError("생성된 주파수 스윕 포인트가 없습니다")
    for f in freqs:
        if not (42.0 <= f <= 5.0e6):
            raise ValueError(f"Hioki 3532-50 주파수 범위는 42 Hz ~ 5 MHz (입력: {f:g} Hz)")


def validate_3532_level(
    freqs: list[float],
    level_mode: str,
    level_v: float,
    level_i: float,
    driver_name: str,
) -> list[SafetyCheck]:
    """Hioki 3532-50 매뉴얼(p.70–72) 기준 AC 신호 레벨 범위 검증 및 SafetyCheck 생성."""
    _validate_3532_frequencies(freqs)
    mode_u = str(level_mode or "V").strip().upper()
    if mode_u not in ("V", "CV", "CC"):
        raise ValueError(f"level_mode는 V/CV/CC 중 하나여야 함: {level_mode!r}")
    f_max = max(freqs)
    if mode_u in ("V", "CV"):
        lv = float(level_v)
        vmax = 1.0 if f_max > 1.0e6 else 5.0
        if not (0.010 <= lv <= vmax):
            raise ValueError(
                f"3532-50 {mode_u} 모드 신호 전압은 0.010~{vmax:.3f} V 범위여야 함 "
                f"(요청 {lv:g} V @ max {f_max:g} Hz)"
            )
        return [SafetyCheck(driver_name, "voltage_V", abs(lv), label=f"3532-50 AC {mode_u} 레벨")]

    li = float(level_i)
    imax = 0.020 if f_max > 1.0e6 else 0.09999
    if not (1e-5 <= li <= imax):
        raise ValueError(
            f"3532-50 CC 모드 신호 전류는 0.01~{imax * 1e3:.2f} mA 범위여야 함 "
            f"(요청 {li * 1e3:g} mA @ max {f_max:g} Hz)"
        )
    return [SafetyCheck(driver_name, "current_A", abs(li), label="3532-50 AC CC 레벨")]


@dataclass
class ModeParam:
    name: str
    type: type = str
    default: Any = None
    help: str = ""
    choices: list[Any] | None = None
    unit: str | None = None
    label: str = ""
    advanced: bool = False


@dataclass
class ModeContext:
    node_id: str
    driver: Any  # BaseDriver | None (control 노드)
    params: dict[str, Any]
    emit: Callable[[dict[str, Any]], None]
    set_status: Callable[[str], None]
    abort_event: threading.Event = field(default_factory=threading.Event)
    log: Callable[[str], None] = print
    sim: bool = False
    wait_for_stability: Callable | None = None
    hold_output_guard: Callable = nullcontext

    def check_abort(self) -> None:
        if self.abort_event.is_set():
            raise RuntimeError("실행 중단 요청됨")

    def wait(self, seconds: float, label: str = "") -> None:
        dur = max(0.0, float(seconds))
        if label:
            self.set_status(f"대기: {label} ({dur:g}s)")
        end = time.monotonic() + dur
        while True:
            self.check_abort()
            rem = end - time.monotonic()
            if rem <= 0:
                return
            self.abort_event.wait(timeout=min(0.05, rem))


class InstrumentMode:
    stability_fields: tuple[str, ...] = ()
    unresolved_setpoints: dict[str, Any] = {}
    output_units: dict[str, str] = {}
    output_types: dict[str, str] = {}
    output_metadata: dict[str, dict[str, str]] = {}

    def port_metadata(self, key):
        meta = self.output_metadata.get(key, {})
        if not isinstance(meta, dict) or set(meta) - {"quantity", "value_kind", "shape"}:
            raise ValueError(f"{key}: 출력 메타데이터 오류")
        return meta

    def update_live(self, dev, params, meta) -> bool:
        return False

    def restore_output(self, dev, params, meta) -> str:
        return ""

    read_only: bool = False
    driver: str = ""
    name: str = ""
    label: str = ""
    description: str = ""
    hold: bool = False
    params: list[ModeParam] = []
    outputs: list[str] = []
    is_custom: bool = False

    def resolve_params(self, raw: dict[str, Any] | None = None) -> dict[str, Any]:
        raw = raw or {}
        out: dict[str, Any] = {}
        for p in self.params:
            if p.name in raw:
                out[p.name] = coerce_param(p, raw[p.name])
            else:
                out[p.name] = p.default
        return out

    def safety_checks(self, params: dict[str, Any], driver_name: str) -> list[SafetyCheck]:
        return []

    def summary_text(self, params: dict[str, Any]) -> str:
        parts = []
        for p in self.params[:3]:
            val = params.get(p.name, p.default)
            u = f" {p.unit}" if p.unit else ""
            parts.append(f"{p.label or p.name}={val}{u}")
        return ", ".join(parts)

    def run(self, ctx: ModeContext) -> dict[str, Any]:
        raise NotImplementedError

    @property
    def supports_poll(self) -> bool:
        return type(self).poll_once is not InstrumentMode.poll_once

    def poll_once(self, ctx: ModeContext, meta: dict[str, Any], is_on: bool = True) -> dict[str, Any] | None:
        """수동 유지(keep_alive_poll_s) 모드에서 주기적으로 1회 폴링하여 스트림에 내보낸다."""
        return None


# ---- Keithley 2400 내장 모드 ----
_SMU_MEASUREMENTS = {
    "meas_V": {"quantity": "voltage", "value_kind": "measurement"},
    "meas_I_A": {"quantity": "current", "value_kind": "measurement"},
}
_V_SOURCE = {**_SMU_MEASUREMENTS, "set_V": {"quantity": "voltage", "value_kind": "setpoint"}}
_I_SOURCE = {**_SMU_MEASUREMENTS, "set_I_A": {"quantity": "current", "value_kind": "setpoint"}}


class K2400DcBiasHoldMode(InstrumentMode):
    output_metadata = _V_SOURCE
    unresolved_setpoints = {"voltage_v": 0.0, "ilim_a": 0.0}
    output_units = {"set_V": "V", "meas_V": "V", "meas_I_A": "A"}

    def update_live(self, dev, params, meta):
        dev.set_voltage(float(params["voltage_v"]))
        meta["set_V"] = float(params["voltage_v"])
        return True

    def restore_output(self, dev, params, meta):
        target = float(meta.get("set_V", params.get("voltage_v", 0.0)))
        dev.set_voltage(target)
        return f" (복원 {target:g} V)"

    driver = "keithley2400"
    name = "dc_bias_hold"
    label = "DC Bias (Hold)"
    description = "정전압 바이어스를 인가하고 다음 단계(예: 3532-50 C-f) 동안 출력 유지"
    hold = True
    params = [
        ModeParam("voltage_v", float, 2.0, "DC 바이어스 전압 (V)", unit="V", label="V"),
        ModeParam("ilim_a", float, 0.005, "전류 상한 (A)", unit="A", label="I_lim"),
        ModeParam("settle_s", float, 0.5, "인가 후 안정화 대기 (s)", unit="s", label="대기"),
    ]
    outputs = ["set_V", "meas_V", "meas_I_A", "trip"]

    def safety_checks(self, params, driver_name):
        v = abs(float(params["voltage_v"]))
        i = abs(float(params["ilim_a"]))
        return [
            SafetyCheck(driver_name, "voltage_V", v, label="2400 DC Bias 전압"),
            SafetyCheck(driver_name, "current_A", i, label="2400 전류 상한"),
            SafetyCheck(driver_name, "power_W", v * i, label="2400 최대 예상 전력"),
        ]

    def run(self, ctx: ModeContext) -> dict[str, Any]:
        smu = ctx.driver
        v = float(ctx.params["voltage_v"])
        ilim = float(ctx.params["ilim_a"])
        settle = max(0.0, float(ctx.params["settle_s"]))
        vrange = 20.0 if abs(v) <= 21.0 else 200.0
        ctx.set_status(f"설정 중 ({v:g} V)")
        failed, errs = smu.setup_voltage_source(ilim=ilim, vrange=vrange, nplc=1.0)
        if failed or errs:
            raise RuntimeError(f"2400 V-source 설정 실패: {failed} {errs}")
        smu.set_voltage(v)
        with ctx.hold_output_guard():
            smu.output(True)
        if settle > 0:
            ctx.wait(min(0.02, settle) if ctx.sim else settle, label=f"{v:g} V 안정화")
        mv, mi = smu.read()
        trip = smu.tripped()
        rec = {"set_V": v, "meas_V": mv, "meas_I_A": mi, "trip": int(trip)}
        ctx.emit(rec)
        ctx.set_status(f"HOLD ON {mv:.3f} V ({mi*1e3:.2f} mA)" + (" [TRIP]" if trip else ""))
        ctx.log(f"  [2400 DC Bias Hold] V_set={v:g} V, V_meas={mv:.3f} V, I={mi:.3e} A, trip={trip}")
        return {"mode": self.name, "hold": True, **rec}

    def poll_once(self, ctx: ModeContext, meta: dict[str, Any], is_on: bool = True) -> dict[str, Any] | None:
        smu = ctx.driver
        if smu is None:
            return None
        base_set = {"set_V": meta["set_V"]} if "set_V" in meta else {}
        if is_on:
            mv, mi = smu.read()
            trip = smu.tripped()
            rec = {**base_set, "meas_V": mv, "meas_I_A": mi, "trip": int(trip), "out_on": 1}
            ctx.emit(rec)
            ctx.set_status(f"ON {mv:.3f} V / {mi*1e3:.2f} mA" + (" [TRIP]" if trip else ""))
            return rec
        rec = {**base_set, "meas_V": 0.0, "meas_I_A": 0.0, "trip": 0, "out_on": 0}
        ctx.emit(rec)
        ctx.set_status("OFF (수동 토글)")
        return rec


class K2400CcHoldMode(InstrumentMode):
    output_metadata = _I_SOURCE
    unresolved_setpoints = {"current_a": 0.0, "compliance_v": 0.0}
    output_units = {"set_I_A": "A", "meas_V": "V", "meas_I_A": "A"}

    def update_live(self, dev, params, meta):
        dev.set_current(float(params["current_a"]))
        meta["set_I_A"] = float(params["current_a"])
        return True

    def restore_output(self, dev, params, meta):
        target = float(meta.get("set_I_A", params.get("current_a", 0.0)))
        dev.set_current(target)
        return f" (복원 {target:g} A)"

    driver = "keithley2400"
    name = "cc_hold"
    label = "Constant Current (Hold)"
    description = "정전류 인가 후 다음 단계 동안 출력 유지"
    hold = True
    params = [
        ModeParam("current_a", float, 0.01, "인가 전류 (A)", unit="A", label="I"),
        ModeParam("compliance_v", float, 12.0, "전압 상한 (V)", unit="V", label="V_lim"),
        ModeParam("settle_s", float, 0.3, "안정화 대기 (s)", unit="s", label="대기"),
    ]
    outputs = ["set_I_A", "meas_V", "meas_I_A", "trip"]

    def safety_checks(self, params, driver_name):
        i = abs(float(params["current_a"]))
        v = abs(float(params["compliance_v"]))
        return [
            SafetyCheck(driver_name, "current_A", i, label="2400 정전류"),
            SafetyCheck(driver_name, "voltage_V", v, label="2400 전압 상한"),
            SafetyCheck(driver_name, "power_W", v * i, label="2400 최대 예상 전력"),
        ]

    def run(self, ctx: ModeContext) -> dict[str, Any]:
        smu = ctx.driver
        i_set = float(ctx.params["current_a"])
        vcomp = float(ctx.params["compliance_v"])
        settle = max(0.0, float(ctx.params["settle_s"]))
        failed, errs = smu.setup_current_source(vcomp, nplc=1.0)
        if failed or errs:
            raise RuntimeError(f"2400 I-source 설정 실패: {failed} {errs}")
        smu.set_current(i_set)
        with ctx.hold_output_guard():
            smu.output(True)
        if settle > 0:
            ctx.wait(min(0.02, settle) if ctx.sim else settle, label=f"{i_set*1e3:g} mA 안정화")
        mv, mi = smu.read()
        trip = smu.tripped()
        rec = {"set_I_A": i_set, "meas_V": mv, "meas_I_A": mi, "trip": int(trip)}
        ctx.emit(rec)
        ctx.set_status(f"HOLD ON {mi*1e3:.2f} mA ({mv:.3f} V)" + (" [TRIP]" if trip else ""))
        return {"mode": self.name, "hold": True, **rec}

    def poll_once(self, ctx: ModeContext, meta: dict[str, Any], is_on: bool = True) -> dict[str, Any] | None:
        smu = ctx.driver
        if smu is None:
            return None
        base_set = {"set_I_A": meta["set_I_A"]} if "set_I_A" in meta else {}
        if is_on:
            mv, mi = smu.read()
            trip = smu.tripped()
            rec = {**base_set, "meas_V": mv, "meas_I_A": mi, "trip": int(trip), "out_on": 1}
            ctx.emit(rec)
            ctx.set_status(f"ON {mv:.3f} V / {mi*1e3:.2f} mA" + (" [TRIP]" if trip else ""))
            return rec
        rec = {**base_set, "meas_V": 0.0, "meas_I_A": 0.0, "trip": 0, "out_on": 0}
        ctx.emit(rec)
        ctx.set_status("OFF (수동 토글)")
        return rec


# Strictly positive inputs use a lower bound for offline checks only.
# These placeholders never enter the parameters passed to a driver.
_PENDING_POSITIVE = sys.float_info.min


class K2400VoltageSegmentSweepMode(InstrumentMode):
    output_metadata = _V_SOURCE
    unresolved_setpoints = {"segments": "0", "ilim_a": _PENDING_POSITIVE}
    output_units = {"set_V": "V", "meas_V": "V", "meas_I_A": "A"}
    driver = "keithley2400"
    name = "voltage_segment_sweep"
    label = "Voltage Segment Sweep"
    description = "다중 구간 전압 스윕 (예: 0→+2→-2→0 V 히스테리시스)"
    hold = False
    params = [
        ModeParam("segments", str, "0->2:0.5, 2->-2:0.5, -2->0:0.5", "시작->끝:간격 또는 시작->끝/점수 (쉼표 구분)", label="구간"),
        ModeParam("ilim_a", float, 0.01, "전류 상한 (A)", unit="A", label="I_lim"),
        ModeParam("dwell_s", float, 0.05, "점당 대기 시간 (s)", unit="s", label="대기"),
        ModeParam("nplc", float, 1.0, "적분 시간 (NPLC)", label="NPLC"),
        ModeParam("stop_on_trip", bool, False, "compliance 도달 시 중단", label="Trip중단"),
    ]
    outputs = ["step", "seg_idx", "set_V", "meas_V", "meas_I_A", "trip"]

    def safety_checks(self, params, driver_name):
        pts = parse_voltage_segments(str(params["segments"]))
        if not all(math.isfinite(v) for _, v in pts) or params["ilim_a"] <= 0:
            raise ValueError("유한한 전압과 양수 전류 상한이 필요합니다.")
        vmax = max((abs(v) for _, v in pts), default=0.0)
        ilim = abs(float(params["ilim_a"]))
        return [
            SafetyCheck(driver_name, "voltage_V", vmax, label="Segment 최대 전압"),
            SafetyCheck(driver_name, "current_A", ilim, label="Segment 전류 상한"),
            SafetyCheck(driver_name, "power_W", vmax * ilim, label="Segment 최대 예상 전력"),
        ]

    def run(self, ctx: ModeContext) -> dict[str, Any]:
        smu = ctx.driver
        pts = parse_voltage_segments(str(ctx.params["segments"]))
        ilim = float(ctx.params["ilim_a"])
        dwell = max(0.0, float(ctx.params["dwell_s"]))
        nplc = max(0.01, float(ctx.params["nplc"]))
        stop_trip = bool(ctx.params["stop_on_trip"])
        vmax = max((abs(v) for _, v in pts), default=1.0)
        vrange = 20.0 if vmax <= 21.0 else 200.0

        failed, errs = smu.setup_voltage_source(ilim=ilim, vrange=vrange, nplc=nplc)
        if failed or errs:
            raise RuntimeError(f"2400 V-segment 설정 실패: {failed} {errs}")
        rows = []
        tripped_any = False
        try:
            smu.set_voltage(pts[0][1])
            smu.output(True)
            for idx, (seg_idx, target_v) in enumerate(pts, start=1):
                ctx.check_abort()
                smu.set_voltage(target_v)
                if dwell > 0:
                    ctx.wait(min(0.005, dwell) if ctx.sim else dwell)
                mv, mi = smu.read()
                trip = smu.tripped()
                rec = {
                    "step": idx,
                    "seg_idx": seg_idx,
                    "set_V": target_v,
                    "meas_V": mv,
                    "meas_I_A": mi,
                    "trip": int(trip),
                }
                rows.append(rec)
                ctx.emit(rec)
                ctx.set_status(f"측정 중 {idx}/{len(pts)} (seg {seg_idx}, {target_v:+.2f} V)")
                if trip:
                    tripped_any = True
                    if stop_trip:
                        ctx.log(f"  !! compliance 도달 (step {idx}, {target_v:g} V) — 중단")
                        break
        finally:
            smu.safe_off(reason="mode_done")
        ctx.set_status(f"완료 ({len(rows)}점)" + (" [TRIP]" if tripped_any else ""))
        return {"mode": self.name, "points": len(rows), "tripped": tripped_any, "rows": rows}


class K2400IvSweepMode(InstrumentMode):
    output_metadata = _I_SOURCE
    unresolved_setpoints = dict.fromkeys(("i_start", "i_stop", "compliance_v"), _PENDING_POSITIVE)
    output_units = {"set_I_A": "A", "meas_V": "V", "meas_I_A": "A"}
    driver = "keithley2400"
    name = "iv_sweep"
    label = "I-V Sweep (CC)"
    description = "정전류 로그 스윕 I-V 측정"
    hold = False
    params = [
        ModeParam("i_start", float, 1e-4, "시작 전류 (A)", unit="A", label="I_start"),
        ModeParam("i_stop", float, 0.01, "끝 전류 (A)", unit="A", label="I_stop"),
        ModeParam("points", int, 10, "스윕 점 수", label="점수"),
        ModeParam("compliance_v", float, 12.0, "전압 상한 (V)", unit="V", label="V_lim"),
        ModeParam("dwell_s", float, 0.05, "점당 대기 (s)", unit="s", label="대기"),
    ]
    outputs = ["set_I_A", "meas_V", "meas_I_A", "trip"]

    def safety_checks(self, params, driver_name):
        if min(params["i_start"], params["i_stop"], params["compliance_v"]) <= 0 or params["points"] < 1:
            raise ValueError("I-V 전류·전압 상한·점 수는 양수여야 합니다.")
        imax = max(abs(float(params["i_start"])), abs(float(params["i_stop"])))
        vcomp = abs(float(params["compliance_v"]))
        return [
            SafetyCheck(driver_name, "current_A", imax, label="I-V 최대 전류"),
            SafetyCheck(driver_name, "voltage_V", vcomp, label="I-V 전압 상한"),
            SafetyCheck(driver_name, "power_W", imax * vcomp, label="I-V 최대 예상 전력"),
        ]

    def run(self, ctx: ModeContext) -> dict[str, Any]:
        smu = ctx.driver
        i0 = float(ctx.params["i_start"])
        i1 = float(ctx.params["i_stop"])
        n = max(1, int(ctx.params["points"]))
        vcomp = float(ctx.params["compliance_v"])
        dwell = max(0.0, float(ctx.params["dwell_s"]))
        if i0 <= 0 or i1 <= 0:
            raise ValueError("i_start, i_stop은 양수여야 함")
        if n == 1 or i0 == i1:
            levels = [i0]
        else:
            a, b = math.log10(i0), math.log10(i1)
            levels = [10.0 ** (a + (b - a) * k / (n - 1)) for k in range(n)]
        failed, errs = smu.setup_current_source(vcomp, nplc=1.0)
        if failed or errs:
            raise RuntimeError(f"2400 I-V 설정 실패: {failed} {errs}")
        rows = []
        tripped_any = False
        try:
            smu.set_current(levels[0])
            smu.output(True)
            for idx, target_i in enumerate(levels, start=1):
                ctx.check_abort()
                smu.set_current(target_i)
                if dwell > 0:
                    ctx.wait(min(0.005, dwell) if ctx.sim else dwell)
                mv, mi = smu.read()
                trip = smu.tripped()
                rec = {"set_I_A": target_i, "meas_V": mv, "meas_I_A": mi, "trip": int(trip)}
                rows.append(rec)
                ctx.emit(rec)
                ctx.set_status(f"측정 중 {idx}/{len(levels)} ({target_i*1e3:.2f} mA)")
                if trip:
                    tripped_any = True
                    break
        finally:
            smu.safe_off(reason="mode_done")
        ctx.set_status(f"완료 ({len(rows)}점)" + (" [TRIP]" if tripped_any else ""))
        return {"mode": self.name, "points": len(rows), "tripped": tripped_any, "rows": rows}


class K2400ReadBiasMode(InstrumentMode):
    output_metadata = _SMU_MEASUREMENTS
    read_only = True
    driver = "keithley2400"
    name = "read_bias"
    label = "Read Bias (판독 전용)"
    description = "기존 출력 설정을 유지하고 전압·전류와 Trip 상태를 한 번 판독"
    hold = False
    params = []
    outputs = ["meas_V", "meas_I_A", "trip"]
    output_units = {"meas_V": "V", "meas_I_A": "A"}

    def run(self, ctx: ModeContext) -> dict[str, Any]:
        smu = ctx.driver
        if not smu.output_is_on():
            raise RuntimeError("2400 출력 OFF 상태에서 바이어스 판독 불가")
        v, i = smu.read()
        rec = {"meas_V": v, "meas_I_A": i, "trip": int(smu.tripped())}
        ctx.emit(rec)
        ctx.set_status(f"{v:g} V · {i:g} A")
        return {"mode": self.name, **rec}


class K2400StatusCheckMode(InstrumentMode):
    read_only = True
    driver = "keithley2400"
    name = "status_check"
    label = "Status Check (읽기 전용)"
    description = "출력 변경 없이 IDN/출력 상태/오류 큐 점검"
    hold = False
    params = []
    outputs = ["out_on"]

    def run(self, ctx: ModeContext) -> dict[str, Any]:
        smu = ctx.driver
        idn = smu.idn()
        out_on = smu.output_is_on()
        errs = smu.errors()
        ctx.log(f"  [2400 상태] IDN={idn}, OUT={'ON' if out_on else 'OFF'}, errs={errs or '없음'}")
        ctx.set_status(f"OUT={'ON' if out_on else 'OFF'} / 오류 {len(errs)}")
        rec = {"out_on": int(out_on)}
        ctx.emit(rec)
        return {"mode": self.name, "idn": idn, "out_on": out_on, "errors": errs}


# ---- Hioki 3532-50 내장 모드 ----
_SPOT_UNITS = {"freq_Hz": "Hz", "Z": "Ω", "phase_deg": "deg", "Cp": "F"}
_PENDING_LCR_LEVELS = {"level_v": 0.010, "level_i": 1e-5}


class Hioki3532CfSweepMode(InstrumentMode):
    output_metadata = {
        "freq_Hz": {"quantity": "frequency", "value_kind": "setpoint"},
        **{key: {"quantity": quantity, "value_kind": "measurement"} for key, quantity in {
            "Z": "impedance", "phase_deg": "phase", "Cp": "parallel_capacitance",
            "Cs": "series_capacitance", "D": "dissipation_factor", "Q": "quality_factor",
            "Rs": "series_resistance", "Rp": "parallel_resistance", "X": "reactance",
            "B": "susceptance", "G": "conductance", "Y": "admittance",
        }.items()},
    }
    unresolved_setpoints = _PENDING_LCR_LEVELS
    output_units = {**_SPOT_UNITS, "Cs": "F", "Rs": "Ω", "Rp": "Ω", "X": "Ω", "B": "S", "G": "S", "Y": "S"}
    driver = "hioki3532"
    name = "cf_sweep"
    label = "C-f Sweep (42 Hz ~ 5 MHz)"
    description = "주파수 스윕 임피던스/커패시턴스 측정"
    hold = False
    params = [
        ModeParam("f_start", float, 100.0, "시작 주파수 (Hz)", unit="Hz", label="f_start"),
        ModeParam("f_stop", float, 1e6, "끝 주파수 (Hz)", unit="Hz", label="f_stop"),
        ModeParam("points", int, 25, "포인트 수", label="점수"),
        ModeParam("log_scale", bool, True, "로그 간격", label="Log"),
        ModeParam("step_hz", float, 0.0, "선형 주파수 간격 (Hz, >0이면 points 대신 사용)", unit="Hz", label="step"),
        ModeParam("freq_segments", str, "", "구간별 주파수 step (예: 50->100:10, 100->1000:100)", label="구간"),
        ModeParam("level_mode", str, "V", "신호 모드 (V=개방전압, CV=정전압, CC=정전류)", choices=["V", "CV", "CC"], label="신호모드"),
        ModeParam("level_v", float, 0.5, "신호 전압 (V)", unit="V", label="V_ac"),
        ModeParam("level_i", float, 0.01, "CC 모드 테스트 전류 (A)", unit="A", label="I_ac"),
        ModeParam("speed", str, "NORMAL", "속도", choices=["FAST", "NORMAL", "SLOW", "SLOW2"], label="속도"),
        ModeParam("items", str, "Z,PHASE,CP,D,RS,X", "측정 항목", label="항목"),
        ModeParam("settle_s", float, 0.05, "안정화 대기 (s)", unit="s", label="대기"),
    ]
    outputs = ["freq_Hz", "Z", "phase_deg", "Cp", "Cs", "D", "Q", "Rs", "Rp", "X", "B", "G", "Y"]

    def safety_checks(self, params, driver_name):
        freqs = build_freq_sweep(
            params["f_start"],
            params["f_stop"],
            params.get("points", 25),
            params.get("log_scale", True),
            params.get("step_hz", 0.0),
            params.get("freq_segments", ""),
        )
        return validate_3532_level(
            freqs,
            params.get("level_mode", "V"),
            float(params.get("level_v", 0.5)),
            float(params.get("level_i", 0.01)),
            driver_name,
        )

    def run(self, ctx: ModeContext) -> dict[str, Any]:
        from ..drivers.hioki3532 import ITEM_FIELD

        lcr = ctx.driver
        f0 = float(ctx.params["f_start"])
        f1 = float(ctx.params["f_stop"])
        n = max(1, int(ctx.params["points"]))
        log_s = bool(ctx.params["log_scale"])
        step_hz = float(ctx.params.get("step_hz", 0.0))
        freq_segments = str(ctx.params.get("freq_segments", ""))
        level_mode = str(ctx.params.get("level_mode", "V")).strip().upper()
        lv = float(ctx.params["level_v"])
        li = float(ctx.params.get("level_i", 0.01))
        speed = str(ctx.params["speed"]).upper()
        settle = max(0.0, float(ctx.params["settle_s"]))
        item_list = [x.strip() for x in str(ctx.params["items"]).split(",") if x.strip()]

        freqs = build_freq_sweep(f0, f1, n, log_s, step_hz, freq_segments)
        validate_3532_level(freqs, level_mode, lv, li, self.driver)

        ordered = lcr.configure(
            level_mode=level_mode,
            level_v=lv,
            level_i=li,
            speed=speed,
            trigger="EXT",
            items=item_list,
        )
        errs = lcr.errors()
        if errs:
            raise RuntimeError("3532-50 설정 오류: " + "; ".join(errs))
        rows = []
        for idx, freq in enumerate(freqs, start=1):
            ctx.check_abort()
            lcr.set_frequency(freq)
            if settle > 0:
                ctx.wait(min(0.005, settle) if ctx.sim else settle)
            meas = lcr.measure_once()
            rec = {"freq_Hz": freq, **meas}
            rows.append(rec)
            ctx.emit(rec)
            ctx.set_status(f"측정 중 {idx}/{len(freqs)} ({freq:g} Hz)")
        ctx.set_status(f"완료 ({len(rows)}점)")
        return {"mode": self.name, "points": len(rows), "items": ["freq_Hz"] + [ITEM_FIELD[k] for k in ordered], "rows": rows}


class Hioki3532SpotMode(InstrumentMode):
    output_metadata = Hioki3532CfSweepMode.output_metadata
    unresolved_setpoints = {"level_v": 0.010}
    output_units = _SPOT_UNITS
    driver = "hioki3532"
    name = "spot_measure"
    label = "Spot Measure (단일 주파수)"
    description = "고정 주파수에서 지정 횟수만큼 반복 측정"
    hold = False
    params = [
        ModeParam("freq_hz", float, 1000.0, "측정 주파수 (Hz)", unit="Hz", label="f"),
        ModeParam("level_v", float, 0.5, "신호 전압 (V)", unit="V", label="V_ac"),
        ModeParam("count", int, 5, "측정 횟수", label="횟수"),
        ModeParam("interval_s", float, 0.2, "측정 간격 (s)", unit="s", label="간격"),
        ModeParam("items", str, "Z,PHASE,CP,D", "측정 항목", label="항목"),
    ]
    outputs = ["freq_Hz", "Z", "phase_deg", "Cp", "D"]

    def safety_checks(self, params, driver_name):
        if type(params["count"]) is not int or not 1 <= params["count"] <= MAX_POINTS:
            raise ValueError(f"count: 측정 횟수는 1~{MAX_POINTS} 정수여야 합니다.")
        return validate_3532_level([float(params["freq_hz"])], "V", float(params["level_v"]), 0.01, driver_name)

    def run(self, ctx: ModeContext) -> dict[str, Any]:
        self.safety_checks(ctx.params, self.driver)
        lcr = ctx.driver
        f = float(ctx.params["freq_hz"])
        lv = float(ctx.params["level_v"])
        cnt = ctx.params["count"]
        dt = max(0.0, float(ctx.params["interval_s"]))
        items = [x.strip() for x in str(ctx.params["items"]).split(",") if x.strip()]
        lcr.configure(level_mode="V", level_v=lv, trigger="EXT", items=items)
        lcr.set_frequency(f)
        rows = []
        for idx in range(1, cnt + 1):
            ctx.check_abort()
            meas = lcr.measure_once()
            rec = {"freq_Hz": f, "step": idx, **meas}
            rows.append(rec)
            ctx.emit(rec)
            ctx.set_status(f"측정 중 {idx}/{cnt} ({f:g} Hz)")
            if idx < cnt and dt > 0:
                ctx.wait(min(0.01, dt) if ctx.sim else dt)
        ctx.set_status(f"완료 ({len(rows)}회)")
        return {"mode": self.name, "points": len(rows), "rows": rows}


class Hioki3532SpotHoldMode(InstrumentMode):
    output_metadata = Hioki3532CfSweepMode.output_metadata
    unresolved_setpoints = _PENDING_LCR_LEVELS
    output_units = _SPOT_UNITS

    def update_live(self, dev, params, meta):
        dev.set_frequency(float(params["freq_hz"]))
        meta["freq_Hz"] = float(params["freq_hz"])
        return True

    driver = "hioki3532"
    name = "spot_monitor_hold"
    label = "Spot Monitor (Hold)"
    description = "고정 주파수 임피던스 설정 후 수동 유지(실시간 연속 감시)"
    hold = True
    params = [
        ModeParam("freq_hz", float, 1000.0, "측정 주파수 (Hz)", unit="Hz", label="f"),
        ModeParam("level_mode", str, "V", "신호 모드 (V/CV/CC)", choices=["V", "CV", "CC"], label="신호모드"),
        ModeParam("level_v", float, 0.5, "신호 전압 (V)", unit="V", label="V_ac"),
        ModeParam("items", str, "Z,PHASE,CP,D", "측정 항목", label="항목"),
        ModeParam("level_i", float, 0.01, "CC 모드 전류 (A)", unit="A", label="I_ac", advanced=True),
        ModeParam("speed", str, "NORMAL", "속도", choices=["FAST", "NORMAL", "SLOW", "SLOW2"], label="속도", advanced=True),
    ]
    outputs = ["freq_Hz", "Z", "phase_deg", "Cp", "D"]

    def safety_checks(self, params, driver_name):
        f = float(params.get("freq_hz", 1000.0))
        return validate_3532_level(
            [f],
            params.get("level_mode", "V"),
            float(params.get("level_v", 0.5)),
            float(params.get("level_i", 0.01)),
            driver_name,
        )

    def run(self, ctx: ModeContext) -> dict[str, Any]:
        lcr = ctx.driver
        f = float(ctx.params["freq_hz"])
        mode_u = str(ctx.params.get("level_mode", "V")).strip().upper()
        lv = float(ctx.params["level_v"])
        li = float(ctx.params.get("level_i", 0.01))
        speed = str(ctx.params.get("speed", "NORMAL")).upper()
        items = [x.strip() for x in str(ctx.params["items"]).split(",") if x.strip()]
        validate_3532_level([f], mode_u, lv, li, self.driver)
        lcr.configure(level_mode=mode_u, level_v=lv, level_i=li, speed=speed, trigger="EXT", items=items)
        lcr.set_frequency(f)
        meas = lcr.measure_once()
        rec = {"freq_Hz": f, **meas}
        ctx.emit(rec)
        ctx.set_status(f"HOLD {f:g} Hz | Z={rec.get('Z', float('nan')):.3g}")
        return {"mode": self.name, "hold": True, **rec}

    def poll_once(self, ctx: ModeContext, meta: dict[str, Any], is_on: bool = True) -> dict[str, Any] | None:
        lcr = ctx.driver
        if lcr is None:
            return None
        f = float(meta.get("freq_Hz", ctx.params.get("freq_hz", 1000.0)))
        meas = lcr.measure_once()
        rec = {"freq_Hz": f, **meas}
        ctx.emit(rec)
        ctx.set_status(f"ON {f:g} Hz | Z={rec.get('Z', float('nan')):.3g}")
        return rec


class Hioki3532CheckMode(InstrumentMode):
    output_metadata = Hioki3532CfSweepMode.output_metadata
    output_units = _SPOT_UNITS
    read_only = True
    driver = "hioki3532"
    name = "lcr_check"
    label = "Status Check (읽기 전용)"
    description = "*RST 없이 3532-50 연결 및 현재 설정 확인"
    hold = False
    params = [ModeParam("measure_once", bool, True, "1회 측정 포함", label="1회측정")]
    outputs = ["freq_Hz", "Z", "phase_deg", "Cp", "D"]

    def run(self, ctx: ModeContext) -> dict[str, Any]:
        lcr = ctx.driver
        st = lcr.status_summary()
        ctx.log(f"  [3532-50 상태] {st['idn']} | {st['freq_Hz']:g} Hz | ESR={st['errors'] or '없음'}")
        sample: dict[str, float] = {}
        if ctx.params.get("measure_once"):
            sample = lcr.measure_once(read_monitor=True)
            sample["freq_Hz"] = st["freq_Hz"]
            ctx.emit(sample)
        ctx.set_status(f"OK ({st['freq_Hz']:g} Hz)")
        return {"mode": self.name, **st, "sample": sample}


# ---- 기타 장비 내장 모드 ----
def _n1936_params(include_samples: bool) -> list[ModeParam]:
    basic = [
        ModeParam("units", str, "W", "측정 단위 (W=광파워, A=광전류)", choices=["W", "A", "W/cm2", "dBm"], label="단위"),
        ModeParam("lambda_nm", int, 275, "검출기 교정 파장 (nm)", unit="nm", label="파장"),
    ]
    if include_samples:
        basic.extend(
            [
                ModeParam("samples", int, 10, "측정 횟수", label="횟수"),
                ModeParam("interval_s", float, 0.05, "측정 간격 (s)", unit="s", label="간격"),
            ]
        )
    adv = [
        ModeParam("meas_mode", int, 0, "0=DC연속, 1=P-P, 2=DC단발, 3=펄스연속, 6=RMS", choices=[0, 1, 2, 3, 4, 6], label="측정모드", advanced=True),
        ModeParam("range_mode", str, "auto_hw", "레인지 모드", choices=["auto_hw", "auto_sw", "manual"], label="레인지모드", advanced=True),
        ModeParam("range_idx", int, 5, "수동/초기 레인지 (0~7)", choices=[0, 1, 2, 3, 4, 5, 6, 7], label="레인지(0~7)", advanced=True),
        ModeParam("filter_mode", int, 2, "0=없음, 1=아날로그, 2=디지털, 3=둘다", choices=[0, 1, 2, 3], label="필터모드", advanced=True),
        ModeParam("analog_filter", int, 0, "아날로그 필터 단계 (0~5)", choices=[0, 1, 2, 3, 4, 5], label="아날로그필터", advanced=True),
        ModeParam("digital_filter", int, 500, "디지털 이동평균 (1~10000점, 500=50ms)", label="디지털필터", advanced=True),
        ModeParam("restore_state", bool, False, "완료 시 이전 1936-R 설정 복원", label="종료시원복", advanced=True),
    ]
    return basic + adv


def _n1936_build_rec(val: float, units: str, lambda_nm: int, range_idx: int) -> dict[str, Any]:
    u = str(units or "W").strip()
    power_w = val if u == "W" else math.nan
    i_pd_a = val if u == "A" else math.nan
    return {
        "reading": val,
        "power_W": power_w,
        "I_pd_A": i_pd_a,
        "lambda_nm": int(lambda_nm),
        "range_idx": int(range_idx),
    }


def _n1936_parse_range(raw: Any, fallback: int) -> int:
    m = re.search(r"\d+", str(raw or ""))
    return int(m.group()) if m else int(fallback)


class Newport1936ReadMode(InstrumentMode):
    output_metadata = {
        "power_W": {"quantity": "optical_power", "value_kind": "measurement"},
        "I_pd_A": {"quantity": "current", "value_kind": "measurement"},
        "lambda_nm": {"quantity": "wavelength", "value_kind": "setpoint"},
    }
    output_units = {"t_s": "s", "power_W": "W", "I_pd_A": "A", "lambda_nm": "nm"}
    driver = "newport1936"
    name = "continuous_read"
    label = "Optical Power / Current Read"
    description = "1936-R 광파워(W)/광전류(A) 지정 횟수 판독 (기존 lablive 전체 설정 지원)"
    hold = False
    params = _n1936_params(include_samples=True)
    outputs = ["t_s", "reading", "power_W", "I_pd_A", "lambda_nm", "range_idx"]

    def run(self, ctx: ModeContext) -> dict[str, Any]:
        pm = ctx.driver
        units = str(ctx.params.get("units", "W"))
        lam = int(ctx.params.get("lambda_nm", 275))
        n = max(1, int(ctx.params["samples"]))
        dt = max(0.0, float(ctx.params["interval_s"]))
        meas_mode = int(ctx.params.get("meas_mode", 0))
        range_mode = str(ctx.params.get("range_mode", "auto_hw"))
        range_idx = int(ctx.params.get("range_idx", 5))
        filter_mode = int(ctx.params.get("filter_mode", 2))
        analog_filter = int(ctx.params.get("analog_filter", 0))
        digital_filter = int(ctx.params.get("digital_filter", 500))
        restore = bool(ctx.params.get("restore_state", False))

        saved = pm.save_state() if restore else None
        try:
            cfg = pm.configure(
                units=units,
                lambda_nm=lam,
                meas_mode=meas_mode,
                range_mode=range_mode,
                range_idx=range_idx,
                filter_mode=filter_mode,
                analog_filter=analog_filter,
                digital_filter=digital_filter,
            )
            r_cur = _n1936_parse_range(cfg.get("range"), range_idx)
            t0 = time.monotonic()
            rows = []
            for idx in range(1, n + 1):
                ctx.check_abort()
                val = pm.read_value()
                rec = {"t_s": time.monotonic() - t0, **_n1936_build_rec(val, units, lam, r_cur)}
                rows.append(rec)
                ctx.emit(rec)
                ctx.set_status(f"읽는 중 {idx}/{n} ({val:.3e} {units}, {lam} nm)")
                if idx < n and dt > 0:
                    ctx.wait(min(0.01, dt) if ctx.sim else dt)
            ctx.set_status(f"완료 ({len(rows)}점, {units})")
            return {"mode": self.name, "points": len(rows), "units": units, "lambda_nm": lam, "rows": rows}
        finally:
            if saved is not None:
                try:
                    pm.restore_state(saved)
                except Exception:  # noqa: BLE001
                    pass


class Newport1936LiveMonitorMode(InstrumentMode):
    output_metadata = Newport1936ReadMode.output_metadata
    output_units = {"power_W": "W", "I_pd_A": "A", "lambda_nm": "nm"}
    def update_live(self, dev, params, meta):
        cfg = dev.configure(**{k: params[k] for k in (
            "units", "lambda_nm", "meas_mode", "range_mode", "range_idx",
            "filter_mode", "analog_filter", "digital_filter",
        )})
        meta["units"] = cfg.get("units", params["units"])
        meta["lambda_nm"] = int(params["lambda_nm"])
        return True

    driver = "newport1936"
    name = "live_monitor"
    label = "Live Monitor (Hold)"
    description = "1936-R 광파워/광전류 설정 후 수동 유지(실시간 연속 감시)"
    hold = True
    params = _n1936_params(include_samples=False)
    outputs = ["reading", "power_W", "I_pd_A", "lambda_nm", "range_idx"]

    def run(self, ctx: ModeContext) -> dict[str, Any]:
        pm = ctx.driver
        units = str(ctx.params.get("units", "W"))
        lam = int(ctx.params.get("lambda_nm", 275))
        meas_mode = int(ctx.params.get("meas_mode", 0))
        range_mode = str(ctx.params.get("range_mode", "auto_hw"))
        range_idx = int(ctx.params.get("range_idx", 5))
        filter_mode = int(ctx.params.get("filter_mode", 2))
        analog_filter = int(ctx.params.get("analog_filter", 0))
        digital_filter = int(ctx.params.get("digital_filter", 500))

        cfg = pm.configure(
            units=units,
            lambda_nm=lam,
            meas_mode=meas_mode,
            range_mode=range_mode,
            range_idx=range_idx,
            filter_mode=filter_mode,
            analog_filter=analog_filter,
            digital_filter=digital_filter,
        )
        r_cur = _n1936_parse_range(cfg.get("range"), range_idx)
        val = pm.read_value()
        rec = _n1936_build_rec(val, units, lam, r_cur)
        ctx.emit(rec)
        ctx.set_status(f"HOLD {val:.3e} {units} ({lam} nm)")
        return {"mode": self.name, "hold": True, "units": units, **rec}

    def poll_once(self, ctx: ModeContext, meta: dict[str, Any], is_on: bool = True) -> dict[str, Any] | None:
        pm = ctx.driver
        if pm is None:
            return None
        units = str(meta.get("units", ctx.params.get("units", "W")))
        lam = int(meta.get("lambda_nm", ctx.params.get("lambda_nm", 275)))
        r_cur = int(meta.get("range_idx", ctx.params.get("range_idx", 5)))
        val = pm.read_value()
        rec = _n1936_build_rec(val, units, lam, r_cur)
        ctx.emit(rec)
        ctx.set_status(f"ON {val:.3e} {units} ({lam} nm)")
        return rec


class Agilent81110PulseHoldMode(InstrumentMode):
    output_metadata = {
        "high_v": {"quantity": "voltage", "value_kind": "setpoint"},
        "period_us": {"quantity": "period", "value_kind": "setpoint"},
        "width_ns": {"quantity": "pulse_width", "value_kind": "setpoint"},
    }
    unresolved_setpoints = {"high_v": 0.0}
    output_units = {"high_v": "V", "period_us": "us", "width_ns": "ns"}
    driver = "agilent81110a"
    name = "pulse_hold"
    label = "Pulse Output (Hold)"
    description = "81110A 펄스 설정 후 출력 유지"
    hold = True
    params = [
        ModeParam("high_v", float, 1.0, "HIGH 전압 (V)", unit="V", label="HIGH"),
        ModeParam("period_us", float, 1.0, "주기 (us)", unit="us", label="주기"),
        ModeParam("width_ns", float, 100.0, "폭 (ns)", unit="ns", label="폭"),
    ]
    outputs = ["high_v", "period_us", "width_ns"]

    def safety_checks(self, params, driver_name):
        return [SafetyCheck(driver_name, "high_V", abs(float(params["high_v"])), label="81110A HIGH")]

    def run(self, ctx: ModeContext) -> dict[str, Any]:
        pg = ctx.driver
        hv = float(ctx.params["high_v"])
        per_us = float(ctx.params["period_us"])
        wid_ns = float(ctx.params["width_ns"])
        pg.setup_pulse(period_s=per_us * 1e-6, width_s=wid_ns * 1e-9, high_v=hv, low_v=0.0)
        rec = {"high_v": hv, "period_us": per_us, "width_ns": wid_ns}
        ctx.emit(rec)
        ctx.set_status(f"HOLD ON {hv:g} V / {per_us:g} us")
        return {"mode": self.name, "hold": True, **rec}


class Dso6104CaptureMode(InstrumentMode):
    output_units = {"t_ns": "ns", "V": "V"}
    output_metadata = {
        "t_ns": {"quantity": "time", "value_kind": "measurement", "shape": "array"},
        "V": {"quantity": "voltage", "value_kind": "measurement", "shape": "array"},
    }
    driver = "agilent_dso6104a"
    name = "scope_capture"
    label = "Waveform Capture"
    description = "DSO6104A 단발 파형 캡처 (Frame)"
    hold = False
    params = [
        ModeParam("channel", int, 1, "채널 번호", choices=[1, 2, 3, 4], label="CH"),
        ModeParam("points", int, 1000, "포인트 수", label="점수"),
    ]
    outputs = ["t_ns", "V"]

    def run(self, ctx: ModeContext) -> dict[str, Any]:
        sc = ctx.driver
        ch = int(ctx.params["channel"])
        pts = max(100, int(ctx.params["points"]))
        t, v = sc.acquire_waveform(channel=ch, points=pts, fmt="WORD")
        t_ns = [x * 1e9 for x in t]
        ctx.emit({"t_ns": t_ns, "V": v})
        ctx.set_status(f"캡처 완료 (CH{ch}, {len(v)}점)")
        return {"mode": self.name, "points": len(v)}


class Dso6104MonitorHoldMode(InstrumentMode):
    output_units = Dso6104CaptureMode.output_units
    output_metadata = Dso6104CaptureMode.output_metadata
    driver = "agilent_dso6104a"
    name = "scope_monitor_hold"
    label = "Live Scope Monitor (Hold)"
    description = "DSO6104A 파형 연속 캡처 (수동 유지)"
    hold = True
    params = [
        ModeParam("channel", int, 1, "채널 번호", choices=[1, 2, 3, 4], label="CH"),
        ModeParam("points", int, 1000, "포인트 수", label="점수", advanced=True),
    ]
    outputs = ["t_ns", "V"]

    def run(self, ctx: ModeContext) -> dict[str, Any]:
        sc = ctx.driver
        ch = int(ctx.params["channel"])
        pts = max(100, int(ctx.params.get("points", 1000)))
        t, v = sc.acquire_waveform(channel=ch, points=pts, fmt="WORD")
        t_ns = [x * 1e9 for x in t]
        rec = {"t_ns": t_ns, "V": v}
        ctx.emit(rec)
        ctx.set_status(f"HOLD CH{ch} ({len(v)}점)")
        return {"mode": self.name, "hold": True, "channel": ch, "points": len(v)}

    def poll_once(self, ctx: ModeContext, meta: dict[str, Any], is_on: bool = True) -> dict[str, Any] | None:
        sc = ctx.driver
        if sc is None:
            return None
        ch = int(meta.get("channel", ctx.params.get("channel", 1)))
        pts = max(100, int(meta.get("points", ctx.params.get("points", 1000))))
        t, v = sc.acquire_waveform(channel=ch, points=pts, fmt="WORD")
        t_ns = [x * 1e9 for x in t]
        rec = {"t_ns": t_ns, "V": v}
        ctx.emit(rec)
        ctx.set_status(f"ON CH{ch} ({len(v)}점)")
        return rec


def _chromex_record(cx: Any, wl: float, grating: int, ent: int, ext: int) -> dict[str, Any]:
    from ..drivers.chromex250is import wavelength_to_photon_energy_ev, wavelength_to_photon_freq_thz

    return {
        "wavelength_nm": wl,
        "photon_freq_THz": wavelength_to_photon_freq_thz(wl),
        "photon_energy_eV": wavelength_to_photon_energy_ev(wl),
        "grating": grating,
        "entrance_slit_um": ent,
        "exit_slit_um": ext,
    }


def _chromex_build_wavelengths(wl_start: float, wl_stop: float, wl_step: float) -> list[float]:
    step = abs(float(wl_step))
    if step <= 0.0:
        return [float(wl_start)]
    if math.isclose(wl_start, wl_stop, abs_tol=1e-9):
        return [float(wl_start)]
    direction = 1.0 if wl_stop >= wl_start else -1.0
    pts: list[float] = []
    idx = 0
    while True:
        val = wl_start + direction * step * idx
        if (direction > 0 and val > wl_stop + 1e-9) or (direction < 0 and val < wl_stop - 1e-9):
            break
        pts.append(round(val, 6))
        idx += 1
        if idx > 10000:
            raise ValueError("파장 스윕 포인트 수가 10000개를 초과합니다")
    if not pts or not math.isclose(pts[-1], wl_stop, abs_tol=1e-6):
        pts.append(round(float(wl_stop), 6))
    return pts


class ChromexHoldMode(InstrumentMode):
    output_metadata = {"wavelength_nm": {"quantity": "wavelength", "value_kind": "setpoint"}}
    output_units = {"wavelength_nm": "nm", "photon_freq_THz": "THz", "photon_energy_eV": "eV",
                    "entrance_slit_um": "um", "exit_slit_um": "um"}
    driver = "chromex250is"
    name = "monochromator_hold"
    label = "Wavelength Hold"
    description = "고정 파장/그레이팅/슬릿 유지 (광 변조 f 의존 응답도 · 고정 파장 I-V/C-f 조합용)"
    hold = True
    params = [
        ModeParam("wavelength_nm", float, 550.0, "목표 파장 (nm)", unit="nm", label="파장"),
        ModeParam("grating", int, 0, "그레이팅 (0=유지, 1~3)", label="그레이팅"),
        ModeParam("entrance_slit_um", int, -1, "입사 슬릿 (um, -1=유지, 0 또는 10~2000)", unit="um", label="입사 슬릿", advanced=True),
        ModeParam("exit_slit_um", int, -1, "출사 슬릿 (um, -1=유지, 0 또는 10~2000)", unit="um", label="출사 슬릿", advanced=True),
    ]
    outputs = ["wavelength_nm", "photon_freq_THz", "photon_energy_eV", "grating", "entrance_slit_um", "exit_slit_um"]

    def run(self, ctx: ModeContext) -> dict[str, Any]:
        cx = ctx.driver
        cfg = cx.query_config()
        g_req = int(ctx.params.get("grating", 0))
        grating = cx.set_grating(g_req) if g_req in (1, 2, 3) else int(float(cfg.get("Current Grating", 3)))
        ent_req = int(ctx.params.get("entrance_slit_um", -1))
        ext_req = int(ctx.params.get("exit_slit_um", -1))
        ent = cx.set_entrance_slit(ent_req) if ent_req >= 0 else cx.entrance_slit()
        ext = cx.set_exit_slit(ext_req) if ext_req >= 0 else cx.exit_slit()
        wl = cx.set_wavelength(float(ctx.params.get("wavelength_nm", 550.0)))
        rec = _chromex_record(cx, wl, grating, ent, ext)
        ctx.emit(rec)
        ctx.set_status(f"HOLD {wl:.2f} nm (G{grating}, {rec['photon_freq_THz']:.1f} THz)")
        return {"mode": self.name, "hold": True, **rec}

    def poll_once(self, ctx: ModeContext, meta: dict[str, Any], is_on: bool = True) -> dict[str, Any] | None:
        cx = ctx.driver
        if cx is None:
            return None
        wl = cx.wavelength()
        grating = int(meta.get("grating", 0))
        ent = int(meta.get("entrance_slit_um", 0))
        ext = int(meta.get("exit_slit_um", 0))
        rec = _chromex_record(cx, wl, grating, ent, ext)
        ctx.emit(rec)
        ctx.set_status(f"HOLD {wl:.2f} nm (G{grating})")
        return rec


class ChromexWavelengthSweepMode(InstrumentMode):
    output_metadata = ChromexHoldMode.output_metadata
    output_units = ChromexHoldMode.output_units
    driver = "chromex250is"
    name = "wavelength_sweep"
    label = "Wavelength Sweep"
    description = "파장 스윕 (광자 주파수 THz · 에너지 eV 자동 계산)"
    hold = False
    params = [
        ModeParam("wl_start_nm", float, 400.0, "시작 파장 (nm)", unit="nm", label="시작"),
        ModeParam("wl_stop_nm", float, 800.0, "끝 파장 (nm)", unit="nm", label="끝"),
        ModeParam("wl_step_nm", float, 20.0, "파장 간격 (nm)", unit="nm", label="간격"),
        ModeParam("grating", int, 0, "그레이팅 (0=유지, 1~3)", label="그레이팅"),
        ModeParam("entrance_slit_um", int, -1, "입사 슬릿 (um, -1=유지, 0 또는 10~2000)", unit="um", label="입사 슬릿", advanced=True),
        ModeParam("exit_slit_um", int, -1, "출사 슬릿 (um, -1=유지, 0 또는 10~2000)", unit="um", label="출사 슬릿", advanced=True),
        ModeParam("settle_s", float, 0.1, "파장 이동 후 안정화 대기 (s)", unit="s", label="안정화"),
    ]
    outputs = ["wavelength_nm", "photon_freq_THz", "photon_energy_eV", "grating", "entrance_slit_um", "exit_slit_um"]

    def run(self, ctx: ModeContext) -> dict[str, Any]:
        cx = ctx.driver
        cfg = cx.query_config()
        g_req = int(ctx.params.get("grating", 0))
        grating = cx.set_grating(g_req) if g_req in (1, 2, 3) else int(float(cfg.get("Current Grating", 3)))
        ent_req = int(ctx.params.get("entrance_slit_um", -1))
        ext_req = int(ctx.params.get("exit_slit_um", -1))
        ent = cx.set_entrance_slit(ent_req) if ent_req >= 0 else cx.entrance_slit()
        ext = cx.set_exit_slit(ext_req) if ext_req >= 0 else cx.exit_slit()
        settle_s = max(0.0, float(ctx.params.get("settle_s", 0.1)))
        wls = _chromex_build_wavelengths(
            float(ctx.params.get("wl_start_nm", 400.0)),
            float(ctx.params.get("wl_stop_nm", 800.0)),
            float(ctx.params.get("wl_step_nm", 20.0)),
        )
        for idx, target_wl in enumerate(wls, start=1):
            ctx.check_abort()
            wl = cx.set_wavelength(target_wl)
            if settle_s > 0:
                ctx.wait(min(0.005, settle_s) if ctx.sim else settle_s)
            rec = _chromex_record(cx, wl, grating, ent, ext)
            ctx.emit(rec)
            ctx.set_status(f"[{idx}/{len(wls)}] {wl:.2f} nm ({rec['photon_freq_THz']:.1f} THz)")
        return {"mode": self.name, "points": len(wls), "wl_start_nm": wls[0], "wl_stop_nm": wls[-1]}


class ChromexCheckMode(InstrumentMode):
    output_metadata = {"wavelength_nm": {"quantity": "wavelength", "value_kind": "measurement"}}
    output_units = ChromexHoldMode.output_units
    driver = "chromex250is"
    name = "mono_check"
    label = "Status Check (RO)"
    description = "Chromex 250is 읽기 전용 상태 점검 (QM/QW/QS/QE/QX)"
    hold = False
    params: list[ModeParam] = []
    outputs = [
        "wavelength_nm",
        "photon_freq_THz",
        "photon_energy_eV",
        "grating",
        "entrance_slit_um",
        "exit_slit_um",
        "scan_speed_nm_min",
    ]

    def run(self, ctx: ModeContext) -> dict[str, Any]:
        info = ctx.driver.status_summary()
        ctx.emit(info)
        ctx.set_status(f"{info['wavelength_nm']:.2f} nm (G{info['grating']})")
        return {"mode": self.name, **info}


class SimTemperatureReadMode(InstrumentMode):
    driver = "sim_temperature"
    name = "temperature_read"
    label = "온도 판독 (SIM)"
    description = "현재 모의 온도와 목표 온도를 한 번 읽습니다."
    read_only = True
    output_units = {"temp_c": "°C", "setpoint_c": "°C", "stage_elapsed_s": "s"}
    output_types = {"out_on": "number", "software_command_utc": "string"}
    output_metadata = {
        "temp_c": {"quantity": "temperature", "value_kind": "measurement"},
        "setpoint_c": {"quantity": "temperature", "value_kind": "setpoint"},
    }
    outputs = [*output_units, *output_types]

    def run(self, ctx):
        row = ctx.driver.read_temperature()
        ctx.emit(row)
        return row


class SimTemperatureHoldMode(SimTemperatureReadMode):
    name = "temperature_hold"
    label = "온도 제어 Hold (SIM)"
    description = "25°C에서 시작하고 목표 변경 시 직전 온도에서 가열·냉각합니다."
    read_only = False
    hold = True
    stability_fields = ("temp_c",)
    params = [
        ModeParam("target", float, 30.0, unit="°C", label="목표 온도"),
        ModeParam("tau_s", float, 0.25, "초기 온도 차의 약 63%가 해소되는 시간", unit="s", label="열 시정수"),
    ]

    def safety_checks(self, params, driver_name):
        from ..drivers.sim_temperature import validate_settings
        validate_settings(params["target"], params["tau_s"])
        return []

    def run(self, ctx):
        with ctx.hold_output_guard():
            row = ctx.driver.set_target(ctx.params["target"], ctx.params["tau_s"])
        ctx.emit(row)
        return {"hold": True, **row}

    def poll_once(self, ctx, meta, is_on=True):
        row = ctx.driver.read_temperature(poll=True)
        if row is not None:
            ctx.emit(row)
            ctx.set_status(f"{row['temp_c']:.2f} °C / 목표 {row['setpoint_c']:g} °C")
        return row


class SimAdmittanceSweepMode(InstrumentMode):
    driver = "sim_temperature"
    name = "admittance_sweep"
    label = "광어드미턴스 복합 Sweep (SIM)"
    description = "온도 Hold 중 조명·바이어스 조건별로 모의 주파수 응답과 품질 근거를 기록합니다."
    read_only = True
    params = [
        ModeParam("light", float, 0.0, label="상대 조명 (0~1)"),
        ModeParam("bias_v", float, 0.0, unit="V", label="바이어스"),
        ModeParam("f_start", float, 100.0, unit="Hz", label="시작 주파수"),
        ModeParam("f_stop", float, 1e5, unit="Hz", label="종료 주파수"),
        ModeParam("points", int, 5, label="로그 주파수 점수"),
        ModeParam("repeats", int, 2, label="반복 횟수"),
        ModeParam("range_s", float, 0.0005, unit="S", label="어드미턴스 범위"),
        ModeParam("limit_a", float, 0.000015, unit="A", label="컴플라이언스"),
        ModeParam("tolerance_c", float, 0.1, unit="°C", label="온도 허용 오차"),
    ]
    output_units = {**SimTemperatureReadMode.output_units, "bias_V": "V", "freq_Hz": "Hz",
                    "G": "S", "B": "S", "Y": "S", "raw_I_A": "A", "range_S": "S",
                    "limit_A": "A", "tolerance_c": "°C"}
    output_metadata = {**SimTemperatureReadMode.output_metadata,
                       **{k: Hioki3532CfSweepMode.output_metadata[k] for k in ("freq_Hz", "G", "B", "Y")},
                       "bias_V": {"quantity": "voltage", "value_kind": "setpoint"},
                       "raw_I_A": {"quantity": "current", "value_kind": "measurement"}}
    output_types = {**SimTemperatureReadMode.output_types, "light": "number", "repeat": "number",
                    "overload": "number", "trip": "number", "temp_deviation": "number",
                    "quality_flags": "string"}
    outputs = [*output_units, *output_types]

    def resolve_params(self, raw=None):
        for key in ("points", "repeats"):
            value = (raw or {}).get(key)
            if isinstance(value, bool) or isinstance(value, float) and not value.is_integer():
                raise ValueError("점수와 반복 횟수는 정수여야 합니다.")
        return super().resolve_params(raw)

    def safety_checks(self, params, driver_name):
        p = params
        if not 0 <= p["light"] <= 1:
            raise ValueError("상대 조명은 0~1 사이여야 합니다.")
        if p["range_s"] <= 0 or p["limit_a"] <= 0 or p["tolerance_c"] < 0:
            raise ValueError("범위와 컴플라이언스는 양수, 온도 허용 오차는 0 이상이어야 합니다.")
        if min(p["points"], p["repeats"]) < 1 or p["points"] * p["repeats"] > MAX_POINTS:
            raise ValueError(f"주파수 점수 × 반복 횟수는 1~{MAX_POINTS} 범위여야 합니다.")
        _validate_3532_frequencies([p["f_start"], p["f_stop"]])
        if p["points"] > 1 and p["f_start"] == p["f_stop"]:
            raise ValueError("같은 주파수에서는 점수를 1로 지정하세요.")
        return []

    def run(self, ctx):
        from .point_quality import simulate_point
        p = ctx.params
        freqs = build_freq_sweep(p["f_start"], p["f_stop"], p["points"])
        rows = []
        flagged = 0
        for repeat in range(1, p["repeats"] + 1):
            for frequency in freqs:
                ctx.check_abort()
                row = simulate_point(ctx.driver.read_temperature(), p, frequency, repeat)
                ctx.emit(row)
                rows.append(row)
                flagged += row["quality_flags"] != "OK"
        ctx.set_status(f"완료 {len(rows)}점 · 품질 플래그 {flagged}점")
        return {"mode": self.name, "points": len(rows), "flagged": flagged, "rows": rows}


class ControlWaitUntilMode(InstrumentMode):
    output_units = {"stable_s": "s", "waited_s": "s"}
    driver = "control"
    name = "wait_until"
    label = "Wait Until · 안정화 대기"
    description = "앞 단계 Hold 노드의 새 표본이 목표 범위 안에 연속으로 유지될 때까지 대기"
    params = [
        ModeParam("source_id", str, "", "선행 Hold 노드 ID", label="센서 노드"),
        ModeParam("field", str, "", "감시할 수치 출력 키", label="측정값"),
        ModeParam("target", float, 0.0, "측정값과 같은 단위", label="목표값"),
        ModeParam("tolerance", float, 0.1, "목표값 기준 ± 절대 오차", label="허용 오차"),
        ModeParam("stable_s", float, 1.0, unit="s", label="연속 유지"),
        ModeParam("timeout_s", float, 30.0, unit="s", label="전체 제한 시간"),
        ModeParam("max_gap_s", float, 1.0, "표본 간격 초과 시 유지 시간 초기화", unit="s", label="최대 표본 간격"),
    ]
    outputs = list(WAIT_UNTIL_OUTPUTS)

    def safety_checks(self, params, driver_name):
        if params["tolerance"] < 0 or params["stable_s"] < 0:
            raise ValueError("허용 오차와 유지 시간은 0 이상이어야 합니다.")
        if params["timeout_s"] <= params["stable_s"] or params["max_gap_s"] <= 0:
            raise ValueError("제한 시간은 유지 시간보다 길고 최대 표본 간격은 양수여야 합니다.")
        return []

    def run(self, ctx):
        if ctx.wait_for_stability is None:
            raise RuntimeError("Wait Until 센서 연결 없음")
        ctx.set_status(f"안정화 대기 · {ctx.params['source_id']}.{ctx.params['field']}")
        result = ctx.wait_for_stability(ctx)
        ctx.emit(result)
        ctx.set_status(f"안정화 완료 ({result['stable_s']:.2f}s)")
        return result


class ControlWaitMode(InstrumentMode):
    output_units = {"waited_s": "s"}
    driver = "control"
    name = "wait_delay"
    label = "Wait / Stabilize"
    description = "단계 간 중단 가능한 안정화 대기"
    hold = False
    params = [
        ModeParam("seconds", float, 1.0, "대기 시간 (s)", unit="s", label="시간"),
        ModeParam("label", str, "안정화 대기", "메시지", label="라벨"),
    ]
    outputs = ["waited_s"]

    def run(self, ctx: ModeContext) -> dict[str, Any]:
        sec = max(0.0, float(ctx.params["seconds"]))
        lbl = str(ctx.params["label"] or "대기")
        ctx.wait(min(0.05, sec) if ctx.sim else sec, label=lbl)
        ctx.set_status(f"대기 완료 ({sec:g}s)")
        ctx.emit({"waited_s": sec})
        return {"mode": self.name, "waited_s": sec}


class CustomYamlMode(InstrumentMode):
    """<home>/modes/*.yaml 로 정의된 커스텀 모드 (SCPI 시퀀스 또는 base_mode 오버라이드)."""

    def update_live(self, dev, params, meta):
        return self._base_mode.update_live(dev, params, meta) if self._base_mode else False

    def restore_output(self, dev, params, meta):
        return self._base_mode.restore_output(dev, params, meta) if self._base_mode else ""

    def __init__(self, spec: dict[str, Any], base_mode: InstrumentMode | None = None, source_path: str = ""):
        self.unresolved_setpoints = base_mode.unresolved_setpoints if base_mode else {}
        self.output_units = dict(spec.get("output_units") or (base_mode.output_units if base_mode else {}))
        self.output_types = dict(spec.get("output_types") or (base_mode.output_types if base_mode else {}))
        metadata = spec.get("output_metadata")
        if metadata is None:
            metadata = base_mode.output_metadata if base_mode else {}
        self.output_metadata = dict(metadata)
        self.driver = str(spec["driver"])
        self.name = str(spec["name"])
        self.label = str(spec.get("label") or self.name)
        self.description = str(spec.get("description") or "")
        self.hold = bool(spec.get("hold", base_mode.hold if base_mode else False))
        self.outputs = [str(o) for o in (spec.get("outputs") or (base_mode.outputs if base_mode else ["value"]))]
        self.is_custom = True
        self.source_path = source_path
        self._base_mode = base_mode
        self.stability_fields = base_mode.stability_fields if base_mode else ()
        self._param_overrides = dict(spec.get("param_overrides") or {})
        self._scpi_sequence = [str(c) for c in (spec.get("commands") or [])]

        if base_mode is not None:
            self.params = [
                ModeParam(
                    p.name,
                    p.type,
                    self._param_overrides.get(p.name, p.default),
                    p.help,
                    p.choices,
                    p.unit,
                    p.label,
                    p.advanced,
                )
                for p in base_mode.params
            ]
        else:
            raw_params = spec.get("params") or []
            type_map = {"float": float, "int": int, "bool": bool, "str": str}
            self.params = [
                ModeParam(
                    name=str(p["name"]),
                    type=type_map.get(str(p.get("type", "str")), str),
                    default=p.get("default"),
                    help=str(p.get("help") or ""),
                    choices=p.get("choices"),
                    unit=p.get("unit"),
                    label=str(p.get("label") or p["name"]),
                )
                for p in raw_params
            ]

    def safety_checks(self, params, driver_name):
        if self._base_mode is not None:
            merged = dict(self._param_overrides)
            merged.update(params)
            return self._base_mode.safety_checks(merged, driver_name)
        return []

    @property
    def supports_poll(self) -> bool:
        return self._base_mode is not None and self._base_mode.supports_poll

    def _base_context(self, ctx: ModeContext) -> ModeContext:
        return replace(ctx, params={**self._param_overrides, **ctx.params})

    def poll_once(self, ctx, meta, is_on=True):
        if self.supports_poll:
            return self._base_mode.poll_once(self._base_context(ctx), meta, is_on=is_on)
        return None

    def run(self, ctx: ModeContext) -> dict[str, Any]:
        if self._base_mode is not None:
            return self._base_mode.run(self._base_context(ctx))
        # 직접 SCPI 시퀀스 실행
        last: dict[str, Any] = {}
        for cmd_tpl in self._scpi_sequence:
            ctx.check_abort()
            cmd = cmd_tpl.format(**ctx.params)
            if "?" in cmd:
                resp = ctx.driver.raw_query(cmd)
                last[cmd] = resp
                ctx.log(f"  [{self.driver}:{self.name}] {cmd} -> {resp}")
            else:
                ctx.driver.raw_write(cmd)
        if last:
            ctx.emit(last)
        ctx.set_status(f"커스텀 완료 ({len(self._scpi_sequence)}명령)")
        return {"mode": self.name, "responses": last}


_BUILTIN_MODES: tuple[type[InstrumentMode], ...] = (
    K2400DcBiasHoldMode,
    K2400ReadBiasMode,
    K2400CcHoldMode,
    K2400VoltageSegmentSweepMode,
    K2400IvSweepMode,
    K2400StatusCheckMode,
    Hioki3532CfSweepMode,
    Hioki3532SpotMode,
    Hioki3532SpotHoldMode,
    Hioki3532CheckMode,
    Newport1936ReadMode,
    Newport1936LiveMonitorMode,
    Agilent81110PulseHoldMode,
    Dso6104CaptureMode,
    Dso6104MonitorHoldMode,
    ChromexHoldMode,
    ChromexWavelengthSweepMode,
    ChromexCheckMode,
    SimTemperatureHoldMode,
    SimTemperatureReadMode,
    SimAdmittanceSweepMode,
    ControlWaitMode,
    ControlWaitUntilMode,
)


class ModeRegistry:
    def __init__(self):
        self._modes: dict[tuple[str, str], InstrumentMode] = {}

    def load_all(self, extra_dirs: tuple[str | os.PathLike[str], ...] = ()) -> ModeRegistry:
        self._modes.clear()
        for cls in _BUILTIN_MODES:
            inst = cls()
            self._modes[(inst.driver, inst.name)] = inst

        for folder in extra_dirs:
            if not folder:
                continue
            p = Path(folder)
            if not p.is_dir():
                continue
            for py_path in sorted(p.glob("*.py")):
                if py_path.name.startswith("_"):
                    continue
                self._load_py(py_path)
            for yaml_path in sorted(p.glob("*.yaml")):
                self._load_yaml(yaml_path)
        return self

    def _load_py(self, py_path: Path) -> None:
        mod_name = f"_lablive_mode_{py_path.stem}_{abs(hash(str(py_path))) & 0xFFFF:x}"
        spec = importlib.util.spec_from_file_location(mod_name, str(py_path))
        if spec is None or spec.loader is None:
            return
        mod = importlib.util.module_from_spec(spec)
        sys.modules[mod_name] = mod
        spec.loader.exec_module(mod)
        for obj in vars(mod).values():
            if (
                isinstance(obj, type)
                and issubclass(obj, InstrumentMode)
                and obj not in (InstrumentMode, CustomYamlMode)
                and getattr(obj, "driver", "")
                and getattr(obj, "name", "")
            ):
                inst = obj()
                inst.is_custom = True
                self._modes[(inst.driver, inst.name)] = inst

    def _load_yaml(self, yaml_path: Path) -> None:
        raw = yaml.safe_load(yaml_path.read_text(encoding="utf-8"))
        if not raw:
            return
        entries = raw if isinstance(raw, list) else [raw]
        for entry in entries:
            if not isinstance(entry, dict) or not entry.get("driver") or not entry.get("name"):
                continue
            base_name = entry.get("base_mode")
            base = self._modes.get((str(entry["driver"]), str(base_name))) if base_name else None
            mode = CustomYamlMode(entry, base_mode=base, source_path=str(yaml_path))
            self._modes[(mode.driver, mode.name)] = mode

    def list_drivers(self) -> list[str]:
        seen: list[str] = []
        for drv in DRIVER_LABELS:
            if any(d == drv for d, _ in self._modes):
                seen.append(drv)
        for d, _ in self._modes:
            if d not in seen:
                seen.append(d)
        return seen

    def modes_for(self, driver: str) -> list[InstrumentMode]:
        return [m for (d, _), m in self._modes.items() if d == driver]

    def get(self, driver: str, name: str) -> InstrumentMode:
        key = (driver, name)
        if key not in self._modes:
            raise KeyError(f"알 수 없는 모드: {driver}.{name}")
        return self._modes[key]


def save_custom_yaml_mode(
    modes_dir: str | os.PathLike[str],
    driver: str,
    name: str,
    label: str,
    description: str = "",
    base_mode: str | None = None,
    param_overrides: dict[str, Any] | None = None,
    commands: list[str] | None = None,
    hold: bool = False,
) -> Path:
    """커스텀 동작 모드를 `<modes_dir>/<driver>_<name>.yaml`로 저장."""
    safe_name = re.sub(r"[^a-zA-Z0-9_-]", "_", name.strip())
    if not safe_name:
        raise ValueError("유효한 모드 영문 ID가 필요합니다.")
    folder = Path(modes_dir)
    folder.mkdir(parents=True, exist_ok=True)
    out_path = folder / f"{driver}_{safe_name}.yaml"
    data: dict[str, Any] = {
        "driver": driver,
        "name": safe_name,
        "label": label.strip() or safe_name,
        "description": description.strip(),
        "hold": bool(hold),
    }
    if base_mode:
        data["base_mode"] = base_mode
    if param_overrides:
        data["param_overrides"] = dict(param_overrides)
    if commands:
        data["commands"] = list(commands)
    out_path.write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8")
    return out_path
