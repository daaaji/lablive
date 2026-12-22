"""81110A 주기·폭 정밀 검증 레시피 (DSO6104A RAW 파형 + 50% 교차 보간).

extras/bench/precise_timing.py의 플랫폼 이식판.
"""
from __future__ import annotations

import math
import statistics
from typing import Any

from ..core.recipe import Param, Recipe, RunContext
from ..core.safety import SafetyCheck

CASES = [
    ("1us/100ns", 1e-6, 100e-9, 10e-6),
    ("100ns/20ns", 100e-9, 20e-9, 1e-6),
    ("10us/1us", 10e-6, 1e-6, 100e-6),
]


def _find_edges(codes: bytes, pre: list[float]) -> tuple[list[float], list[float], float]:
    xinc, xorg, xref = pre[4], pre[5], pre[6]
    step = max(1, len(codes) // 200000)
    srt = sorted(codes[::step])
    mean = sum(srt) / len(srt)
    lo_vals = [v for v in srt if v < mean]
    hi_vals = [v for v in srt if v >= mean]
    if not lo_vals or not hi_vals:
        return [], [], 0.0
    base, top = statistics.median(lo_vals), statistics.median(hi_vals)
    amp = top - base
    if amp <= 0:
        return [], [], 0.0
    mid = (top + base) / 2.0
    lo_th, hi_th = base + 0.2 * amp, top - 0.2 * amp
    rises: list[float] = []
    falls: list[float] = []
    state: str | None = None
    cand_r: int | None = None
    cand_f: int | None = None
    prev = codes[0]
    for i in range(1, len(codes)):
        v = codes[i]
        if prev <= mid < v:
            cand_r = i - 1
        elif prev > mid >= v:
            cand_f = i - 1
        if v > hi_th:
            if state == "low" and cand_r is not None:
                k = cand_r
                dv = codes[k + 1] - codes[k]
                if dv != 0:
                    t = xorg + ((k - xref) + (mid - codes[k]) / dv) * xinc
                    rises.append(t)
            state = "high"
        elif v < lo_th:
            if state == "high" and cand_f is not None:
                k = cand_f
                dv = codes[k] - codes[k + 1]
                if dv != 0:
                    t = xorg + ((k - xref) + (codes[k] - mid) / dv) * xinc
                    falls.append(t)
            state = "low"
        prev = v
    return rises, falls, amp


def _fit_period(ts: list[float]) -> tuple[float, float, float]:
    d = [b - a for a, b in zip(ts, ts[1:])]
    p0 = statistics.median(d)
    ks = [round((t - ts[0]) / p0) for t in ts]
    n = len(ts)
    kbar, tbar = sum(ks) / n, sum(ts) / n
    sxx = sum((k - kbar) ** 2 for k in ks)
    if sxx == 0:
        return p0, math.nan, math.nan
    P = sum((k - kbar) * (t - tbar) for k, t in zip(ks, ts)) / sxx
    res = [t - (tbar + P * (k - kbar)) for k, t in zip(ks, ts)]
    s = math.sqrt(sum(r * r for r in res) / max(1, n - 2))
    jit = statistics.stdev(d) if len(d) > 2 else math.nan
    return P, s / math.sqrt(sxx), jit


def _pulse_widths(rises: list[float], falls: list[float]) -> list[float]:
    ws: list[float] = []
    j = 0
    for r in rises:
        while j < len(falls) and falls[j] <= r:
            j += 1
        if j < len(falls):
            ws.append(falls[j] - r)
    return ws


class PreciseTimingRecipe(Recipe):
    name = "precise_timing"
    description = "81110A 주기·폭 정밀 검증 (RAW 파형 50% 교차 보간 및 VFO/PLL 비)"
    required_roles = {"pulser": "pulse_generator", "scope": "oscilloscope"}
    params = [
        Param("acquisitions", type=int, default=3, help="경우당 RAW 획득 반복 수"),
        Param("case_filter", type=str, default="", help="경우 이름 필터 (예: 1us/100ns)"),
        Param("settle_s", type=float, default=1.0, help="설정 후 안정화 대기 (s)", unit="s"),
        Param("high_v", type=float, default=1.0, help="펄스 HIGH 전압 (V)", unit="V"),
    ]

    def safety_checks(self, params, devices):
        pulser = devices["pulser"]
        scope = devices["scope"]
        high_v = float(params["high_v"])
        return [
            SafetyCheck(pulser.spec.name, "high_V", high_v, label="81110A 펄스 HIGH"),
            SafetyCheck(scope.spec.name, "input_50ohm_V", high_v, label="스코프 CH1 50Ω 입력"),
        ]

    def run(self, ctx: RunContext) -> dict[str, Any]:
        pg = ctx.devices["pulser"]
        sc = ctx.devices["scope"]
        n_acq = max(1, int(ctx.params["acquisitions"]))
        case_filter = str(ctx.params["case_filter"]).strip()
        settle_s = max(0.0, float(ctx.params["settle_s"]))
        high_v = float(ctx.params["high_v"])

        rb = pg.configure_base(high_v=high_v, low_v=0.0, ext_imp="50OHM")
        if not (-0.2 <= rb["low"] <= rb["high"] <= max(1.2, high_v * 1.2)):
            raise RuntimeError(f"81110A 레벨 되읽기 범위 초과: {rb}")

        sc_vscale = max(0.05, high_v / 5.0)
        for cmd in (
            "*CLS",
            ":TIM:MODE MAIN",
            ":ACQ:TYPE NORM",
            ":CHAN1:DISP ON",
            ":CHAN1:PROB 1",
            ":CHAN1:COUP DC",
            ":CHAN1:IMP FIFT",
            f":CHAN1:SCAL {sc_vscale:.6g}",
            f":CHAN1:OFFS {high_v / 2.0:.6g}",
            ":TIM:REF CENT",
            ":TIM:POS 0",
            ":TRIG:MODE EDGE",
            ":TRIG:EDGE:SOUR CHAN1",
            f":TRIG:EDGE:LEV {high_v / 2.0:.6g}",
            ":TRIG:EDGE:SLOP POS",
            ":TRIG:SWE NORM",
            ":WAV:SOUR CHAN1",
            ":WAV:FORM BYTE",
            ":WAV:POIN:MODE RAW",
        ):
            sc.raw_write(cmd)
        sc.raw_query("*OPC?")

        pg.output(1, True)
        ctx.wait(0.05 if ctx.sim else 0.5, label="출력 안정화")
        errs = pg.errors()
        if errs:
            raise RuntimeError("81110A 출력 ON 오류: " + "; ".join(errs))

        rows: list[list[Any]] = []
        ratios: dict[str, float] = {}
        cases_run = 0
        ok_cases = 0

        for name, per, wid, tb in CASES:
            if case_filter and case_filter not in name:
                continue
            res: dict[str, float] = {}
            for src in ("INT", "INT2"):
                ctx.check_abort()
                label = f"{'VFO' if src == 'INT' else 'PLL'} {name}"
                ctx.log(f"== {label}")
                pg_errs = pg.set_timing(period_s=per, width_s=wid, tran_s=2e-9, source=src)
                if pg_errs:
                    rows.append([label, per, "", "", "", wid, "", "", "", "", "", "81110A 오류", ""])
                    continue
                sc.raw_write(f":TIM:SCAL {tb:.6g}")
                sc.raw_query("*OPC?")
                ctx.wait(min(0.02, settle_s) if ctx.sim else settle_s)

                pre, data = sc.acquire_raw_byte(channel=1)
                xinc = pre[4]
                if len(data) < 10000 or xinc > wid / 20.0:
                    ctx.log(f"  ! 원본 기록 부족 (점수 {len(data)}, xinc={xinc:.3e})")
                    rows.append([label, per, "", "", "", wid, "", "", "", "", "", "원본 아님", ""])
                    continue
                tran = 2e-9
                if tran < 4.0 * xinc:
                    tran = min(4.0 * xinc, wid / 5.0)
                    pg.raw_write(f":PULS:TRAN1 {tran:.6g}")
                    pg.raw_query("*OPC?")

                Ps: list[float] = []
                Ws: list[float] = []
                jits: list[float] = []
                for _ in range(n_acq):
                    ctx.check_abort()
                    pre, data = sc.acquire_raw_byte(channel=1)
                    if len(data) < 10000 or pre[4] > wid / 20.0:
                        continue
                    rises, falls, _ = _find_edges(data, pre)
                    if len(rises) < 10:
                        continue
                    P, _pse, jit = _fit_period(rises)
                    ws = _pulse_widths(rises, falls)
                    if not ws:
                        continue
                    wmed = statistics.median(ws)
                    good = [w for w in ws if abs(w - wmed) <= 0.05 * wid + 1e-9]
                    if not good:
                        continue
                    Ps.append(P)
                    Ws.append(statistics.mean(good))
                    jits.append(jit)

                if not Ps:
                    rows.append([label, per, "", "", "", wid, "", "", "", "", "", "에지 부족", ""])
                    continue
                P_mean = statistics.mean(Ps)
                W_mean = statistics.mean(Ws)
                jit_mean = statistics.mean(jits)
                res[src] = P_mean
                p_dev = (P_mean / per - 1.0) * 1e6
                w_dev = W_mean - wid
                p_spec = 5000.0 if src == "INT" else 100.0
                w_spec = 0.005 * wid + 250e-12
                j_spec = (1e-4 if src == "INT" else 1e-5) * per + 15e-12
                p_ok = abs(p_dev) <= p_spec
                w_ok = abs(w_dev) <= w_spec
                cases_run += 1
                if p_ok and w_ok:
                    ok_cases += 1
                ctx.log(
                    f"  주기={P_mean * 1e9:.4f} ns ({p_dev:+.1f} ppm, ±{p_spec:g}), "
                    f"폭={W_mean * 1e9:.3f} ns ({w_dev * 1e12:+.0f} ps), 지터={jit_mean * 1e12:.1f} ps"
                )
                rows.append(
                    [
                        label,
                        per,
                        P_mean,
                        p_dev,
                        p_spec,
                        wid,
                        W_mean,
                        w_dev,
                        w_spec,
                        jit_mean,
                        j_spec,
                        "OK" if p_ok else "주기 범위 밖",
                        "OK" if w_ok else "폭 범위 밖",
                    ]
                )

            if "INT" in res and "INT2" in res:
                rel_ppm = (res["INT"] / res["INT2"] - 1.0) * 1e6
                ratios[name] = rel_ppm
                verdict = "OK" if abs(rel_ppm) <= 5000.0 else "범위 밖"
                ctx.log(f"  ★ {name}: VFO/PLL 주기 비 = {rel_ppm:+.1f} ppm → {verdict}")
                rows.append(
                    [f"VFO/PLL {name}", per, "", rel_ppm, 5000.0, "", "", "", "", "", "", verdict, ""]
                )

        ctx.add_series(
            "precise_timing",
            [
                "case",
                "set_per_s",
                "meas_per_s",
                "per_dev_ppm",
                "per_spec_ppm",
                "set_wid_s",
                "meas_wid_s",
                "wid_dev_s",
                "wid_spec_s",
                "jitter_s",
                "jitter_spec_s",
                "per_verdict",
                "wid_verdict",
            ],
            rows,
        )
        return {
            "cases_run": cases_run,
            "ok_cases": ok_cases,
            "vfo_pll_ppm": ratios,
        }
