"""ITO 2단자 연결부 지연·저항 측정 레시피 (81110A + DSO6104A).

extras/bench/ito_link_test.py의 플랫폼 이식판.
- mode="cal" : 두 케이블 끝을 직결해 보정값(ito_cal.json) 저장
- mode="meas": ITO 경로를 연결해 보정값을 차감한 지연·저항 R 계산
"""
from __future__ import annotations

import json
import math
import statistics
import time
from pathlib import Path
from typing import Any

from ..core.recipe import Param, Recipe, RunContext
from ..core.safety import SafetyCheck

PER = 10e-6
WID = 2e-6
TRAN = 2e-9


def _t_of(i: float, xinc: float, xorg: float, xref: float) -> float:
    return xorg + (i - xref) * xinc


def _crossings(v: list[float], thr: float, rising: bool, xinc: float, xorg: float, xref: float) -> list[float]:
    ts: list[float] = []
    for i in range(len(v) - 1):
        a, b = v[i], v[i + 1]
        if (rising and a < thr <= b) or (not rising and a > thr >= b):
            denom = b - a
            if denom != 0:
                ts.append(_t_of(i + (thr - a) / denom, xinc, xorg, xref))
    return ts


def _levels(wf: tuple[float, float, float, list[float]], t_edge: float) -> tuple[float, float, float]:
    xinc, xorg, xref, v = wf
    base: list[float] = []
    top: list[float] = []
    for i, x in enumerate(v):
        t = _t_of(i, xinc, xorg, xref)
        if t_edge - 0.4 * WID <= t <= t_edge - 0.05 * WID:
            base.append(x)
        elif t_edge + 0.5 * WID <= t <= t_edge + 0.9 * WID:
            top.append(x)
    if len(base) < 3 or len(top) < 3:
        raise RuntimeError(f"레벨 구간 점이 부족함 (기저 {len(base)}, 상단 {len(top)})")
    sd_top = statistics.stdev(top) if len(top) > 1 else 0.0
    return statistics.mean(base), statistics.mean(top), sd_top


def _rise_time(
    wf: tuple[float, float, float, list[float]], b: float, t: float, t_edge: float
) -> float:
    xinc, xorg, xref, v = wf
    lo, hi = b + 0.1 * (t - b), b + 0.9 * (t - b)
    t10 = [x for x in _crossings(v, lo, True, xinc, xorg, xref) if x > t_edge]
    t90 = [x for x in _crossings(v, hi, True, xinc, xorg, xref) if x > t_edge]
    return (t90[0] - t10[0]) if t10 and t90 else math.nan


class ItoLinkRecipe(Recipe):
    name = "ito_link"
    description = "ITO 2단자 연결부 지연·저항 측정 (cal 보정 / meas 측정)"
    required_roles = {"pulser": "pulse_generator", "scope": "oscilloscope"}
    params = [
        Param("mode", type=str, default="meas", choices=["cal", "meas"], help="실행 모드 (cal/meas)"),
        Param("high_v", type=float, default=0.5, help="펄스 HIGH 전압 (V, 0.05~2.0)", unit="V"),
        Param("reps", type=int, default=10, help="지연 평균 반복 횟수"),
        Param("ch2_imp", type=str, default="FIFT", choices=["FIFT", "ONEM"], help="CH2 입력 임피던스"),
    ]

    def safety_checks(self, params, devices):
        pulser = devices["pulser"]
        scope = devices["scope"]
        high_v = float(params["high_v"])
        checks = [
            SafetyCheck(pulser.spec.name, "high_V", high_v, label="81110A 펄스 HIGH"),
        ]
        if str(params["ch2_imp"]).upper() == "FIFT":
            checks.append(SafetyCheck(scope.spec.name, "input_50ohm_V", high_v, label="스코프 CH2 50Ω 입력"))
        return checks

    def run(self, ctx: RunContext) -> dict[str, Any]:
        pg = ctx.devices["pulser"]
        sc = ctx.devices["scope"]
        p = ctx.params
        mode = str(p["mode"]).lower()
        high_v = float(p["high_v"])
        reps = max(3, int(p["reps"]))
        ch2_imp = str(p["ch2_imp"]).upper()
        if not (0.05 <= high_v <= 2.0):
            raise ValueError(f"high_v는 0.05 ~ 2.0 V 범위여야 함 (입력: {high_v})")

        cal_path = Path(ctx.store.db_path).parent / "ito_cal.json"
        cal: dict[str, Any] | None = None
        if mode == "meas" and cal_path.is_file():
            loaded = json.loads(cal_path.read_text(encoding="utf-8"))
            if loaded.get("ch2_imp") == ch2_imp:
                cal = loaded
            else:
                ctx.log(f"  [경고] 보정 파일 CH2 임피던스({loaded.get('ch2_imp')}) 불일치 — 미보정 진행")
        elif mode == "meas":
            ctx.log("  [참고] 보정 파일(ito_cal.json) 없음 — 먼저 mode=cal 실행 권장")

        # 81110A 설정
        rb = pg.configure_base(high_v=high_v, low_v=0.0, ext_imp="50OHM")
        if not (-0.05 <= rb["low"] <= rb["high"] <= 2.0):
            raise RuntimeError(f"81110A 레벨 되읽기 범위 초과: {rb}")
        errs = pg.set_timing(period_s=PER, width_s=WID, tran_s=TRAN, source="INT2")
        if errs:
            raise RuntimeError("81110A 타이밍 설정 오류: " + "; ".join(errs))

        # 스코프 설정
        s1, o1 = high_v / 2.0, high_v
        s2, o2 = (high_v / 4.0, high_v / 2.0) if ch2_imp == "FIFT" else (high_v / 2.0, high_v)
        for cmd in (
            "*CLS",
            ":TIM:MODE MAIN",
            ":ACQ:TYPE NORM",
            ":CHAN1:DISP ON",
            ":CHAN1:PROB 1",
            ":CHAN1:COUP DC",
            ":CHAN1:IMP ONEM",
            f":CHAN1:SCAL {s1}",
            f":CHAN1:OFFS {o1}",
            ":CHAN2:DISP ON",
            ":CHAN2:PROB 1",
            ":CHAN2:COUP DC",
            f":CHAN2:IMP {ch2_imp}",
            f":CHAN2:SCAL {s2}",
            f":CHAN2:OFFS {o2}",
            ":TRIG:MODE EDGE",
            ":TRIG:EDGE:SOUR CHAN1",
            f":TRIG:EDGE:LEV {high_v * 0.25}",
            ":TRIG:EDGE:SLOP POS",
            ":TRIG:SWE NORM",
            ":TIM:REF CENT",
        ):
            sc.raw_write(cmd)
        sc.raw_query("*OPC?")

        pg.output(1, True)
        ctx.wait(0.05 if ctx.sim else 0.5, label="출력 안정화")
        errs = pg.errors()
        if errs:
            raise RuntimeError("81110A 출력 ON 오류: " + "; ".join(errs))

        # 1) 레벨 측정 (넓은 시간축)
        sc.raw_write(f":TIM:SCAL {WID / 4:.6g}")

        def _covers(wf: tuple[float, float, float, list[float]]) -> bool:
            xinc, xorg, xref, v = wf
            t0, t1 = _t_of(0, xinc, xorg, xref), _t_of(len(v) - 1, xinc, xorg, xref)
            return t0 <= -0.1 * WID and t1 >= 0.9 * WID

        for pos in (WID, -WID):
            sc.raw_write(f":TIM:POS {pos:.6g}")
            sc.raw_query("*OPC?")
            ctx.wait(0.02 if ctx.sim else 0.3)
            wf = sc.acquire_dual_channel(mode="RAW")
            if _covers(wf[1]):
                break
        else:
            raise RuntimeError("레벨 측정 구간을 화면에 담지 못함")

        lvl: dict[int, list[tuple[float, float, float]]] = {1: [], 2: []}
        for _ in range(5):
            ctx.check_abort()
            wf = sc.acquire_dual_channel(mode="RAW")
            for ch in (1, 2):
                lvl[ch].append(_levels(wf[ch], 0.0))
                base_v, top_v, sd_top = lvl[ch][-1]
                ctx.checkpoint("ito_levels", {"channel": ch, "base_V": base_v, "top_V": top_v, "sd_top_V": sd_top})

        b1 = statistics.mean(x[0] for x in lvl[1])
        t1 = statistics.mean(x[1] for x in lvl[1])
        b2 = statistics.mean(x[0] for x in lvl[2])
        t2 = statistics.mean(x[1] for x in lvl[2])
        a1, a2 = t1 - b1, t2 - b2
        if a1 < 0.2 * high_v:
            raise RuntimeError(f"CH1 진폭이 너무 작음 ({a1 * 1e3:.1f} mV)")
        k = a2 / a1
        ctx.log(
            f"  레벨: CH1 {a1 * 1e3:.1f} mV, CH2 {a2 * 1e3:.1f} mV, k = CH2/CH1 = {k:.5f}"
        )

        # 2) 지연 측정 (5 ns/div 확대, 상승·하강)
        thr1, thr2 = (b1 + t1) / 2.0, (b2 + t2) / 2.0
        sc.raw_write(f":TRIG:EDGE:LEV {thr1:.4f}")
        delays: dict[str, tuple[float, float, int]] = {}
        tr2 = math.nan
        for slope, rising in (("POS", True), ("NEG", False)):
            sc.raw_write(f":TRIG:EDGE:SLOP {slope}")
            sc.raw_write(":TIM:SCAL 5E-9")
            sc.raw_write(":TIM:REF CENT")
            sc.raw_write(":TIM:POS 10E-9")
            sc.raw_query("*OPC?")
            ctx.wait(0.02 if ctx.sim else 0.2)
            ds: list[float] = []
            tr_vals: dict[int, list[float]] = {1: [], 2: []}
            for _ in range(reps):
                ctx.check_abort()
                wf = sc.acquire_dual_channel(mode="NORM")
                x1 = _crossings(wf[1][3], thr1, rising, *wf[1][:3])
                x2 = _crossings(wf[2][3], thr2, rising, *wf[2][:3])
                if not x1:
                    continue
                c1 = min(x1, key=abs)
                later = [x for x in x2 if x > c1 - 5e-9]
                if later:
                    ds.append(later[0] - c1)
                    ctx.checkpoint("ito_delays", {"slope": slope, "delay_s": ds[-1]})
                if rising:
                    for ch, (b, t) in ((1, (b1, t1)), (2, (b2, t2))):
                        rt = _rise_time(wf[ch], b, t, c1 - 20e-9)
                        if math.isfinite(rt):
                            tr_vals[ch].append(rt)
            if rising and tr_vals[2]:
                tr2 = statistics.median(tr_vals[2])
            if len(ds) >= 2:
                sd = statistics.stdev(ds) if len(ds) > 1 else 0.0
                delays[slope] = (statistics.mean(ds), sd / math.sqrt(len(ds)), len(ds))
                m, se, n = delays[slope]
                tag = "상승" if rising else "하강"
                ctx.log(f"  {tag} 지연 CH2-CH1 (원값): {m * 1e12:+.1f} ± {se * 1e12:.1f} ps (n={n})")

        # 결과 정리
        rows: list[list[Any]] = []
        summary: dict[str, Any] = {
            "mode": mode,
            "ch2_imp": ch2_imp,
            "high_v": high_v,
            "k": k,
            "a1_V": a1,
            "a2_V": a2,
        }
        if mode == "cal":
            cal_obj = {
                "ch2_imp": ch2_imp,
                "high": high_v,
                "k": k,
                "d_rise": delays.get("POS", (math.nan,))[0],
                "d_fall": delays.get("NEG", (math.nan,))[0],
                "tr2": tr2,
                "date": time.strftime("%Y-%m-%d %H:%M"),
            }
            cal_path.parent.mkdir(parents=True, exist_ok=True)
            cal_path.write_text(json.dumps(cal_obj, ensure_ascii=False, indent=2), encoding="utf-8")
            ctx.log(f"  보정 저장: {cal_path}")
            rows.append(["k_cal", k, "", "ratio"])
            rows.append(["d_rise_cal", cal_obj["d_rise"], "", "s"])
            rows.append(["d_fall_cal", cal_obj["d_fall"], "", "s"])
            rows.append(["tr2_cal", tr2, "", "s"])
            summary["cal_file"] = str(cal_path)
            summary["d_rise_ps"] = (
                cal_obj["d_rise"] * 1e12 if math.isfinite(cal_obj["d_rise"]) else None
            )
        else:
            kc = float(cal["k"]) if cal else 1.0
            summary["calibrated"] = cal is not None
            summary["k_cal"] = kc
            if ch2_imp == "FIFT":
                r_ohm = 50.0 * (kc / k - 1.0)
                n1 = statistics.mean(x[2] for x in lvl[1])
                n2 = statistics.mean(x[2] for x in lvl[2])
                dk = k * math.hypot(n1 / a1, n2 / a2) / math.sqrt(5.0)
                dr = 50.0 * kc / (k * k) * dk
                ctx.log(f"  ITO 경로 저항 R = {r_ohm:.2f} ± {dr:.2f} Ω")
                rows.append(["R", r_ohm, dr, "ohm"])
                summary["R_ohm"] = r_ohm
                summary["dR_ohm"] = dr
            for slope, label in (("POS", "delay_rise"), ("NEG", "delay_fall")):
                if slope in delays:
                    m, se, _ = delays[slope]
                    ref = float(cal["d_rise" if slope == "POS" else "d_fall"]) if cal else 0.0
                    if not math.isfinite(ref):
                        ref = 0.0
                    val = m - ref
                    rows.append([label, val, se, "s"])
                    summary[f"{label}_ps"] = val * 1e12
            if math.isfinite(tr2):
                rows.append(["tr2", tr2, "", "s"])
                summary["tr2_ns"] = tr2 * 1e9
            rows.append(["k", k, "", "ratio"])
            rows.append(["k_cal", kc, "", "ratio"])
            rows.append(["CH1_amp", a1, "", "V"])
            rows.append(["CH2_amp", a2, "", "V"])

        ctx.add_series("ito_summary", ["item", "value", "uncertainty", "unit"], rows)
        return summary
