"""Hioki 3532-50 주파수 스윕(C-f / Impedance) 레시피 — 실시간 스트림 emit 지원."""
from __future__ import annotations

from typing import Any

from ..core.modes import build_freq_sweep, validate_3532_level
from ..core.recipe import Param, Recipe, RunContext
from ..core.safety import SafetyCheck


def _parse_optional_dc_bias(raw: Any) -> float | None:
    if raw is None:
        return None
    s = str(raw).strip()
    if s == "":
        return None
    return float(s)


class CfSweepRecipe(Recipe):
    name = "cf_sweep"
    description = "Hioki 3532-50 C-f / 임피던스 주파수 스윕 (42 Hz ~ 5 MHz)"
    required_roles = {"lcr": "impedance_analyzer"}
    optional_roles = {"smu": "source_meter"}
    output_ports = [
        "freq_Hz",
        "Z",
        "phase_deg",
        "Cp",
        "Cs",
        "D",
        "Q",
        "Rs",
        "Rp",
        "X",
        "B",
        "G",
        "Y",
        "V_moni",
        "I_moni",
        "dc_bias_V",
    ]
    params = [
        Param("f_start", type=float, default=100.0, help="시작 주파수 (Hz, ≥42)", unit="Hz"),
        Param("f_stop", type=float, default=1e6, help="끝 주파수 (Hz, ≤5e6)", unit="Hz"),
        Param("points", type=int, default=25, help="주파수 포인트 수"),
        Param("log_scale", type=bool, default=True, help="로그 간격 스윕"),
        Param("step_hz", type=float, default=0.0, help="선형 주파수 간격 (Hz, >0이면 points 대신 사용)", unit="Hz"),
        Param("freq_segments", type=str, default="", help="구간별 주파수 step (예: 50->100:10, 100->1000:100)"),
        Param("level_mode", type=str, default="V", choices=["V", "CV", "CC"], help="AC 신호 모드 (V/CV/CC)"),
        Param("level_v", type=float, default=0.5, help="테스트 신호 전압 (V)", unit="V"),
        Param("level_i", type=float, default=0.01, help="CC 모드 테스트 전류 (A)", unit="A"),
        Param("dc_bias_v", type=str, default="", help="고정 DC 바이어스 전압 (V, 빈 값이면 미인가, 9268+2400용)", unit="V"),
        Param("dc_ilim_a", type=float, default=0.005, help="DC 바이어스 전류 상한 (A)", unit="A"),
        Param("dc_settle_s", type=float, default=0.5, help="DC 바이어스 안정화 대기 (s)", unit="s"),
        Param("speed", type=str, default="NORMAL", choices=["FAST", "NORMAL", "SLOW", "SLOW2"], help="측정 속도"),
        Param("averaging", type=int, default=0, help="평균 횟수 (0/OFF, 2, 4, 8, 16, 32, 64)"),
        Param("settle_s", type=float, default=0.05, help="주파수 변경 후 안정화 대기 (s)", unit="s"),
        Param("items", type=str, default="Z,PHASE,CP,D,RS,X", help="측정 항목(쉼표 구분)"),
        Param("read_monitor", type=bool, default=False, help="전압/전류 모니터(:DISP:MONI?) 함께 읽기"),
    ]

    def preflight_roles(self, params):
        if _parse_optional_dc_bias(params.get("dc_bias_v")) is not None:
            return {**self.required_roles, "smu": self.optional_roles["smu"]}
        return self.required_roles

    def safety_checks(self, params, devices):
        lcr = devices["lcr"]
        freqs = build_freq_sweep(
            params["f_start"],
            params["f_stop"],
            params.get("points", 25),
            params.get("log_scale", True),
            params.get("step_hz", 0.0),
            params.get("freq_segments", ""),
        )
        checks = validate_3532_level(
            freqs,
            params.get("level_mode", "V"),
            float(params["level_v"]),
            float(params.get("level_i", 0.01)),
            lcr.spec.name,
        )
        dc_v = _parse_optional_dc_bias(params.get("dc_bias_v", ""))
        if dc_v is not None:
            if "smu" not in devices:
                raise ValueError("dc_bias_v를 사용하려면 source_meter(smu) 장비가 필요합니다")
            smu = devices["smu"]
            dc_ilim = abs(float(params.get("dc_ilim_a", 0.005)))
            checks.extend(
                [
                    SafetyCheck(smu.spec.name, "voltage_V", abs(dc_v), label="C-f 고정 DC 바이어스 전압"),
                    SafetyCheck(smu.spec.name, "current_A", dc_ilim, label="C-f DC 바이어스 전류 상한"),
                    SafetyCheck(smu.spec.name, "power_W", abs(dc_v) * dc_ilim, label="C-f DC 바이어스 최대 전력"),
                ]
            )
        return checks

    def run(self, ctx: RunContext) -> dict[str, Any]:
        from ..drivers.hioki3532 import ITEM_FIELD

        lcr = ctx.devices["lcr"]
        p = ctx.params
        f_start = float(p["f_start"])
        f_stop = float(p["f_stop"])
        points = max(1, int(p["points"]))
        log_scale = bool(p["log_scale"])
        step_hz = float(p.get("step_hz", 0.0))
        freq_segments = str(p.get("freq_segments", ""))
        level_mode = str(p.get("level_mode", "V")).strip().upper()
        level_v = float(p["level_v"])
        level_i = float(p.get("level_i", 0.01))
        dc_v = _parse_optional_dc_bias(p.get("dc_bias_v", ""))
        dc_ilim = float(p.get("dc_ilim_a", 0.005))
        dc_settle_s = max(0.0, float(p.get("dc_settle_s", 0.5)))
        speed = str(p["speed"]).upper()
        averaging = int(p["averaging"])
        settle_s = max(0.0, float(p["settle_s"]))
        read_monitor = bool(p["read_monitor"])
        item_list = [x.strip() for x in str(p["items"]).split(",") if x.strip()]

        freqs = build_freq_sweep(f_start, f_stop, points, log_scale, step_hz, freq_segments)
        validate_3532_level(freqs, level_mode, level_v, level_i, lcr.spec.name)

        ordered_items = lcr.configure(
            level_mode=level_mode,
            level_v=level_v,
            level_i=level_i,
            speed=speed,
            averaging="OFF" if averaging <= 1 else averaging,
            range_auto=True,
            trigger="EXT",
            items=item_list,
        )
        errs = lcr.errors()
        if errs:
            raise RuntimeError("Hioki 3532-50 설정 오류: " + "; ".join(errs))

        col_order: list[str] = ["freq_Hz"]
        for k in ordered_items:
            col_order.append(ITEM_FIELD[k])
        if read_monitor:
            col_order.extend(["V_moni", "I_moni"])
        if dc_v is not None:
            col_order.append("dc_bias_V")

        rows: list[dict[str, Any]] = []

        def _sweep() -> None:
            for idx, freq in enumerate(freqs, start=1):
                ctx.check_abort()
                lcr.set_frequency(freq)
                if settle_s > 0:
                    ctx.wait(min(0.005, settle_s) if ctx.sim else settle_s)
                meas = lcr.measure_once(read_monitor=read_monitor)
                rec: dict[str, Any] = {"freq_Hz": freq, **meas}
                if dc_v is not None:
                    rec["dc_bias_V"] = dc_v
                rows.append(rec)
                ctx.emit("cf", rec, stream="cf_sweep")
                if idx == 1 or idx == len(freqs) or idx % max(1, len(freqs) // 5) == 0:
                    z_txt = f"{rec.get('Z', float('nan')):.4g}" if "Z" in rec else "-"
                    cp_txt = f"{rec.get('Cp', float('nan')):.4g}" if "Cp" in rec else "-"
                    ctx.log(f"  [{idx:3d}/{len(freqs)}] f={freq:10.1f} Hz  Z={z_txt} Ω  Cp={cp_txt} F")

        if dc_v is not None:
            smu = ctx.devices.get("smu")
            if smu is None:
                raise ValueError("dc_bias_v를 사용하려면 source_meter(smu) 장비가 필요합니다")
            vrange = 20.0 if abs(dc_v) <= 21.0 else 200.0
            failed, smu_errs = smu.setup_voltage_source(ilim=dc_ilim, vrange=vrange, nplc=1.0)
            if failed or smu_errs:
                raise RuntimeError(f"SMU DC 바이어스 설정 실패: {failed} {smu_errs}")
            try:
                smu.set_voltage(dc_v)
                smu.output(True)
                ctx.log(f"  [DC Bias ON] {dc_v:g} V (I_lim={dc_ilim:g} A)")
                if dc_settle_s > 0:
                    ctx.wait(min(0.01, dc_settle_s) if ctx.sim else dc_settle_s, label="DC 바이어스 안정화")
                _sweep()
            finally:
                smu.safe_off(reason="cf_sweep_done")
        else:
            _sweep()

        table_rows = [[r.get(c, "") for c in col_order] for r in rows]
        ctx.add_series("cf_sweep", col_order, table_rows)
        summary: dict[str, Any] = {
            "points": len(rows),
            "f_start": freqs[0],
            "f_stop": freqs[-1],
            "level_mode": level_mode,
            "level_v": level_v,
            "level_i": level_i,
            "items": col_order,
        }
        if dc_v is not None:
            summary["dc_bias_v"] = dc_v
        return summary
