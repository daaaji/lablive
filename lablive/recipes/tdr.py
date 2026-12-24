"""케이블 TDR 측정 레시피 (81110A 펄스 발생기 + DSO6104A 오실로스코프)."""
from __future__ import annotations

import math
import statistics

from ..core.recipe import Param, Recipe, RunContext
from ..core.safety import SafetyCheck

SRC_R = 50.0


def _crossing(t: list[float], v: list[float], level: float, start: int = 0):
    for i in range(max(start, 1), len(v)):
        if v[i - 1] < level <= v[i]:
            dv = v[i] - v[i - 1]
            if dv == 0:
                continue
            f = (level - v[i - 1]) / dv
            return t[i - 1] + f * (t[i] - t[i - 1]), i
    return None, None


def analyze_tdr(t: list[float], v: list[float], src_r: float = SRC_R) -> dict[str, float | str]:
    n = len(v)
    if n < 10:
        return {"status": "NO_DATA", "v_final": math.nan}
    v_final = statistics.median(v[int(n * 0.8) :])
    if v_final < 0.5:
        return {"status": "SHORT?", "v_final": v_final}
    t1, i1 = _crossing(t, v, 0.25 * v_final)
    t2, i2 = _crossing(t, v, 0.75 * v_final, (i1 or 0) + 5)
    if t1 is None or t2 is None or i1 is None or i2 is None:
        return {"status": "NO_STEP", "v_final": v_final}
    a = i1 + (i2 - i1) // 3
    b = i1 + 2 * (i2 - i1) // 3
    v1 = statistics.median(v[a:b]) if b > a else math.nan
    r = v1 / v_final if v_final else math.nan
    z0 = src_r * r / (1.0 - r) if (0.0 < r < 1.0) else math.nan
    return {"status": "OK", "delay_ns": (t2 - t1) * 1e9, "v1": v1, "v_final": v_final, "z0": z0}


class TdrRecipe(Recipe):
    name = "tdr"
    description = "동축 케이블 TDR 점검 (왕복 지연 ns 및 특성 임피던스 Z0 추정)"
    required_roles = {"pulser": "pulse_generator", "scope": "oscilloscope"}
    output_ports = ["t_ns", "V", "delay_ns", "z0"]
    params = [
        Param("cable", type=str, default="cable", help="검사 케이블 이름"),
        Param("reps", type=int, default=1, help="반복 측정 횟수"),
        Param("high_v", type=float, default=1.0, help="펄스 HIGH 전압 (V)", unit="V"),
        Param("period_us", type=float, default=1.0, help="펄스 주기 (us)", unit="us"),
        Param("width_ns", type=float, default=100.0, help="펄스 폭 (ns)", unit="ns"),
    ]

    def safety_checks(self, params, devices):
        pulser = devices["pulser"]
        scope = devices["scope"]
        return [
            SafetyCheck(pulser.spec.name, "high_V", params["high_v"], label="81110A 펄스 HIGH"),
            SafetyCheck(scope.spec.name, "input_50ohm_V", params["high_v"], label="스코프 입력 전압"),
        ]

    def run(self, ctx: RunContext):
        pulser = ctx.devices["pulser"]
        scope = ctx.devices["scope"]
        p = ctx.params
        cable = str(p["cable"])
        reps = max(1, int(p["reps"]))

        pulser.setup_pulse(
            period_s=float(p["period_us"]) * 1e-6,
            width_s=float(p["width_ns"]) * 1e-9,
            high_v=float(p["high_v"]),
            low_v=0.0,
            tran_s=2e-9,
            source="INT2",
        )
        scope.setup_tdr_channel(channel=1, avg_count=64)

        rows = []
        ok_delays = []
        ok_z0s = []
        for k in range(1, reps + 1):
            ctx.check_abort()
            t, v = scope.acquire_waveform(channel=1, points=1000, fmt="WORD")
            res = analyze_tdr(t, v)
            t_ns = [x * 1e9 for x in t]
            wf_name = f"tdr_wave_{cable}_{k}"
            ctx.add_waveform(wf_name, t_ns, v, x_label="t_ns", y_label="V", meta={"cable": cable, "rep": k, **res})
            ctx.emit("tdr_wave", {"t_ns": t_ns, "V": v, "cable": cable, "rep": k}, already_saved=True)
            ctx.emit("tdr", {"cable": cable, "rep": k, **res}, stream="tdr_summary")
            rows.append(
                [
                    cable,
                    k,
                    res["status"],
                    res.get("delay_ns", ""),
                    res.get("v1", ""),
                    res.get("v_final", ""),
                    res.get("z0", ""),
                ]
            )
            if res["status"] == "OK":
                ok_delays.append(float(res["delay_ns"]))
                if math.isfinite(float(res["z0"])):
                    ok_z0s.append(float(res["z0"]))
                ctx.log(
                    f"  [{cable} #{k}] 왕복 {res['delay_ns']:.3f} ns  "
                    f"첫 계단 {res['v1']:.3f} V  최종 {res['v_final']:.3f} V  Z0≈{res['z0']:.1f} Ω"
                )
            else:
                ctx.log(f"  [{cable} #{k}] {res['status']}  최종 {res.get('v_final', float('nan')):.3f} V")

        ctx.add_series("tdr_summary", ["cable", "rep", "status", "delay_ns", "v1_V", "v_final_V", "z0_ohm"], rows)
        return {
            "cable": cable,
            "reps": reps,
            "ok_count": len(ok_delays),
            "delay_ns_mean": statistics.fmean(ok_delays) if ok_delays else None,
            "z0_ohm_mean": statistics.fmean(ok_z0s) if ok_z0s else None,
        }
