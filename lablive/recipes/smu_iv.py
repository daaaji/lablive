"""SMU 정전류 I-V (선택적으로 광검출기 연동 I-V-L) 스윕 레시피."""
from __future__ import annotations

import math
import time

from ..core.recipe import Param, Recipe, RunContext
from ..core.safety import SafetyCheck


def _log_levels(start: float, stop: float, points: int) -> list[float]:
    if points <= 1 or start == stop:
        return [start]
    a, b = math.log10(start), math.log10(stop)
    return [10 ** (a + (b - a) * i / (points - 1)) for i in range(points)]


class SmuIvRecipe(Recipe):
    name = "smu_iv"
    description = "Keithley 2400 등 SMU 정전류 I-V (검출기 연결 시 I-V-L) 스윕"
    required_roles = {"smu": "source_meter"}
    optional_roles = {"detector": "optical_detector"}
    output_ports = ["set_I_A", "meas_V", "meas_I_A", "trip", "I_pd_A"]
    params = [
        Param("i_start", type=float, default=1e-4, help="시작 전류 (A)", unit="A"),
        Param("i_stop", type=float, default=1e-2, help="끝 전류 (A)", unit="A"),
        Param("points", type=int, default=10, help="로그 간격 점 수"),
        Param("compliance_v", type=float, default=12.0, help="전압 상한 (V)", unit="V"),
        Param("dwell_s", type=float, default=0.1, help="점당 대기 시간 (s)", unit="s"),
        Param("rsense", type=bool, default=False, help="4-wire (remote sense)"),
    ]

    def safety_checks(self, params, devices):
        smu = devices["smu"]
        i_max = max(abs(float(params["i_start"])), abs(float(params["i_stop"])))
        v_comp = abs(float(params["compliance_v"]))
        return [
            SafetyCheck(smu.spec.name, "current_A", i_max, label="스윕 최대 전류"),
            SafetyCheck(smu.spec.name, "voltage_V", v_comp, label="전압 상한(compliance)"),
            SafetyCheck(smu.spec.name, "power_W", i_max * v_comp, label="최대 예상 전력"),
        ]

    def run(self, ctx: RunContext):
        smu = ctx.devices["smu"]
        det = ctx.devices.get("detector")
        p = ctx.params

        i_start = float(p["i_start"])
        i_stop = float(p["i_stop"])
        points = max(1, int(p["points"]))
        comp_v = float(p["compliance_v"])
        dwell_s = max(0.0, float(p["dwell_s"]))
        rsense = bool(p["rsense"])

        if i_start <= 0 or i_stop <= 0:
            raise ValueError("i_start와 i_stop은 양수여야 함 (로그 스윕)")

        failed, errs = smu.setup_current_source(comp_v, rsense=rsense, nplc=1.0)
        if failed or errs:
            raise RuntimeError(f"SMU 설정 실패: 미확인={failed}, 오류={errs}")

        pm_state = None
        if det is not None:
            try:
                det.echo_off()
                pm_state = det.save_state()
                det.configure_current(digital_filter=0)
            except Exception as e:  # noqa: BLE001
                ctx.log(f"  [경고] 검출기 초기화 실패 (I-V만 진행): {e}")
                det = None

        levels = _log_levels(i_start, i_stop, points)
        cols = ["set_I_A", "meas_V", "meas_I_A", "trip"] + (["I_pd_A"] if det is not None else [])
        rows = []
        tripped_any = False

        try:
            smu.set_current(levels[0])
            smu.output(True)
            for idx, target_i in enumerate(levels, start=1):
                ctx.check_abort()
                smu.set_current(target_i)
                if dwell_s > 0:
                    ctx.wait(dwell_s)
                v, i_meas = smu.read()
                trip = smu.tripped()
                row = [target_i, v, i_meas, int(trip)]
                rec = {"set_I_A": target_i, "meas_V": v, "meas_I_A": i_meas, "trip": int(trip)}
                extra = ""
                if det is not None:
                    i_pd = det.read_A()
                    row.append(i_pd)
                    rec["I_pd_A"] = i_pd
                    extra = f"  I_pd={i_pd:.3e} A"
                rows.append(row)
                ctx.emit("iv", rec)
                ctx.log(
                    f"  [{idx:2d}/{len(levels)}] I_set={target_i*1e3:8.3f} mA  "
                    f"V={v:7.3f} V  I={i_meas*1e3:8.3f} mA{extra}" + ("  [TRIP]" if trip else "")
                )
                if trip:
                    tripped_any = True
                    ctx.log("  !! compliance 도달 — 스윕 중단")
                    break
        finally:
            smu.safe_off()
            if det is not None and pm_state is not None:
                try:
                    det.restore_state(pm_state)
                except Exception:  # noqa: BLE001
                    pass

        ctx.add_series("iv", cols, rows)
        return {
            "points": len(rows),
            "with_detector": det is not None,
            "tripped": tripped_any,
            "v_max": max((r[1] for r in rows if math.isfinite(r[1])), default=None),
        }
