"""Hioki 3532-50 주파수 스윕(C-f / Impedance) 레시피 — 실시간 스트림 emit 지원."""
from __future__ import annotations

import math
from typing import Any

from ..core.recipe import Param, Recipe, RunContext
from ..core.safety import SafetyCheck


def _freq_points(f_start: float, f_stop: float, points: int, log_scale: bool) -> list[float]:
    n = max(1, int(points))
    if n == 1 or f_start == f_stop:
        return [float(f_start)]
    if log_scale:
        a, b = math.log10(f_start), math.log10(f_stop)
        return [10.0 ** (a + (b - a) * i / (n - 1)) for i in range(n)]
    return [f_start + (f_stop - f_start) * i / (n - 1) for i in range(n)]


class CfSweepRecipe(Recipe):
    name = "cf_sweep"
    description = "Hioki 3532-50 C-f / 임피던스 주파수 스윕 (42 Hz ~ 5 MHz)"
    required_roles = {"lcr": "impedance_analyzer"}
    output_ports = ["freq_Hz", "Z", "phase_deg", "Cp", "Cs", "D", "Q", "Rs", "Rp", "X", "B", "G", "Y", "V_moni", "I_moni"]
    params = [
        Param("f_start", type=float, default=100.0, help="시작 주파수 (Hz, ≥42)", unit="Hz"),
        Param("f_stop", type=float, default=1e6, help="끝 주파수 (Hz, ≤5e6)", unit="Hz"),
        Param("points", type=int, default=25, help="주파수 포인트 수"),
        Param("log_scale", type=bool, default=True, help="로그 간격 스윕"),
        Param("level_v", type=float, default=0.5, help="테스트 신호 전압 (V)", unit="V"),
        Param("speed", type=str, default="NORMAL", choices=["FAST", "NORMAL", "SLOW", "SLOW2"], help="측정 속도"),
        Param("averaging", type=int, default=0, help="평균 횟수 (0/OFF, 2, 4, 8, 16, 32, 64)"),
        Param("settle_s", type=float, default=0.05, help="주파수 변경 후 안정화 대기 (s)", unit="s"),
        Param("items", type=str, default="Z,PHASE,CP,D,RS,X", help="측정 항목(쉼표 구분)"),
        Param("read_monitor", type=bool, default=False, help="전압/전류 모니터(:DISP:MONI?) 함께 읽기"),
    ]

    def safety_checks(self, params, devices):
        lcr = devices["lcr"]
        f_max = max(abs(float(params["f_start"])), abs(float(params["f_stop"])))
        lev_v = abs(float(params["level_v"]))
        checks = [
            SafetyCheck(lcr.spec.name, "voltage_V", lev_v, label="3532-50 테스트 신호 전압"),
        ]
        if f_max > 1.0e6 and lev_v > 1.0:
            raise ValueError(f"Hioki 3532-50은 1 MHz 초과 대역에서 최대 1.0 V까지만 허용 (요청 {lev_v} V @ {f_max:g} Hz)")
        return checks

    def run(self, ctx: RunContext) -> dict[str, Any]:
        lcr = ctx.devices["lcr"]
        p = ctx.params
        f_start = float(p["f_start"])
        f_stop = float(p["f_stop"])
        points = max(1, int(p["points"]))
        log_scale = bool(p["log_scale"])
        level_v = float(p["level_v"])
        speed = str(p["speed"]).upper()
        averaging = int(p["averaging"])
        settle_s = max(0.0, float(p["settle_s"]))
        read_monitor = bool(p["read_monitor"])
        item_list = [x.strip() for x in str(p["items"]).split(",") if x.strip()]

        if not (42.0 <= f_start <= 5.0e6 and 42.0 <= f_stop <= 5.0e6):
            raise ValueError(f"Hioki 3532-50 주파수 범위는 42 Hz ~ 5 MHz (입력: {f_start} ~ {f_stop})")

        ordered_items = lcr.configure(
            level_mode="V",
            level_v=level_v,
            speed=speed,
            averaging="OFF" if averaging <= 1 else averaging,
            range_auto=True,
            trigger="EXT",
            items=item_list,
        )
        errs = lcr.errors()
        if errs:
            raise RuntimeError("Hioki 3532-50 설정 오류: " + "; ".join(errs))

        freqs = _freq_points(f_start, f_stop, points, log_scale)
        rows: list[dict[str, Any]] = []
        col_order: list[str] = ["freq_Hz"]
        for k in ordered_items:
            from ..drivers.hioki3532 import ITEM_FIELD

            col_order.append(ITEM_FIELD[k])
        if read_monitor:
            col_order.extend(["V_moni", "I_moni"])

        for idx, freq in enumerate(freqs, start=1):
            ctx.check_abort()
            lcr.set_frequency(freq)
            if settle_s > 0:
                ctx.wait(min(0.005, settle_s) if ctx.sim else settle_s)
            meas = lcr.measure_once(read_monitor=read_monitor)
            rec: dict[str, Any] = {"freq_Hz": freq, **meas}
            rows.append(rec)
            ctx.emit("cf", rec)
            if idx == 1 or idx == len(freqs) or idx % max(1, len(freqs) // 5) == 0:
                z_txt = f"{rec.get('Z', float('nan')):.4g}" if "Z" in rec else "-"
                cp_txt = f"{rec.get('Cp', float('nan')):.4g}" if "Cp" in rec else "-"
                ctx.log(f"  [{idx:3d}/{len(freqs)}] f={freq:10.1f} Hz  Z={z_txt} Ω  Cp={cp_txt} F")

        table_rows = [[r.get(c, "") for c in col_order] for r in rows]
        ctx.add_series("cf_sweep", col_order, table_rows)
        return {
            "points": len(rows),
            "f_start": f_start,
            "f_stop": f_stop,
            "level_v": level_v,
            "items": col_order,
        }
