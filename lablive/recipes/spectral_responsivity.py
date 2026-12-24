"""광 파장/광자 주파수 의존 응답도(Spectral Responsivity / EQE) 레시피."""
from __future__ import annotations

import math
from typing import Any

from ..core.modes import _chromex_build_wavelengths
from ..core.recipe import Param, Recipe, RunContext
from ..core.safety import SafetyCheck
from ..drivers.chromex250is import wavelength_to_photon_energy_ev, wavelength_to_photon_freq_thz


class SpectralResponsivityRecipe(Recipe):
    name = "spectral_responsivity"
    description = "NEO Chromex 250is 파장/광자 주파수 의존 광응답도 (Responsivity / EQE) 스윕"
    required_roles = {"mono": "monochromator"}
    optional_roles = {"detector": "optical_detector", "smu": "source_meter"}
    output_ports = [
        "wavelength_nm",
        "photon_freq_THz",
        "photon_energy_eV",
        "grating",
        "power_W",
        "meas_V",
        "meas_I_A",
        "photocurrent_A",
        "responsivity_A_W",
        "eqe_pct",
    ]
    params = [
        Param("wl_start_nm", type=float, default=400.0, help="시작 파장 (nm)", unit="nm"),
        Param("wl_stop_nm", type=float, default=800.0, help="끝 파장 (nm)", unit="nm"),
        Param("wl_step_nm", type=float, default=20.0, help="파장 간격 (nm)", unit="nm"),
        Param("grating", type=int, default=0, help="그레이팅 (0=현재 유지, 1~3)"),
        Param("entrance_slit_um", type=int, default=-1, help="입사 슬릿 (um, -1=유지, 0 또는 10~2000)", unit="um"),
        Param("exit_slit_um", type=int, default=-1, help="출사 슬릿 (um, -1=유지, 0 또는 10~2000)", unit="um"),
        Param("bias_v", type=float, default=0.0, help="SMU 고정 바이어스 전압 (V)", unit="V"),
        Param("ilim_a", type=float, default=0.01, help="SMU 전류 상한 (A)", unit="A"),
        Param("dark_i_a", type=float, default=0.0, help="암전류 오프셋 (A)", unit="A"),
        Param("settle_s", type=float, default=0.1, help="파장 이동 후 안정화 대기 (s)", unit="s"),
        Param("sync_detector_lambda", type=bool, default=True, help="1936-R 파장(PM:Lambda) 자동 동기화"),
    ]

    def safety_checks(self, params, devices):
        checks: list[SafetyCheck] = []
        if "smu" in devices:
            smu = devices["smu"]
            bias_v = abs(float(params.get("bias_v", 0.0)))
            ilim_a = abs(float(params.get("ilim_a", 0.01)))
            checks.extend(
                [
                    SafetyCheck(smu.spec.name, "voltage_V", bias_v, label="응답도 바이어스 전압"),
                    SafetyCheck(smu.spec.name, "current_A", ilim_a, label="응답도 전류 상한"),
                    SafetyCheck(smu.spec.name, "power_W", bias_v * ilim_a, label="응답도 최대 전력"),
                ]
            )
        return checks

    def run(self, ctx: RunContext) -> dict[str, Any]:
        mono = ctx.devices["mono"]
        detector = ctx.devices.get("detector")
        smu = ctx.devices.get("smu")
        p = ctx.params

        wl_start = float(p["wl_start_nm"])
        wl_stop = float(p["wl_stop_nm"])
        wl_step = float(p["wl_step_nm"])
        g_req = int(p.get("grating", 0))
        ent_req = int(p.get("entrance_slit_um", -1))
        ext_req = int(p.get("exit_slit_um", -1))
        bias_v = float(p.get("bias_v", 0.0))
        ilim_a = abs(float(p.get("ilim_a", 0.01)))
        dark_i_a = float(p.get("dark_i_a", 0.0))
        settle_s = max(0.0, float(p.get("settle_s", 0.1)))
        sync_lam = bool(p.get("sync_detector_lambda", True))

        cfg = mono.query_config()
        grating = mono.set_grating(g_req) if g_req in (1, 2, 3) else int(float(cfg.get("Current Grating", 3)))
        if ent_req >= 0:
            mono.set_entrance_slit(ent_req)
        if ext_req >= 0:
            mono.set_exit_slit(ext_req)

        wls = _chromex_build_wavelengths(wl_start, wl_stop, wl_step)
        cols = [
            "wavelength_nm",
            "photon_freq_THz",
            "photon_energy_eV",
            "grating",
            "power_W",
            "meas_V",
            "meas_I_A",
            "photocurrent_A",
            "responsivity_A_W",
            "eqe_pct",
        ]
        buf = ctx.series_buffer("spectral_responsivity", cols)
        rows: list[dict[str, Any]] = []

        if detector is not None:
            detector.configure(units="W", lambda_nm=max(1, int(round(wls[0]))))

        smu_active = False
        try:
            if smu is not None:
                vrange = 20.0 if abs(bias_v) <= 21.0 else 200.0
                failed, errs = smu.setup_voltage_source(ilim=ilim_a, vrange=vrange, nplc=1.0)
                if failed or errs:
                    raise RuntimeError(f"SMU 바이어스 설정 실패: {failed} {errs}")
                smu.set_voltage(bias_v)
                smu.output(True)
                smu_active = True

            for idx, target_wl in enumerate(wls, start=1):
                ctx.check_abort()
                wl = mono.set_wavelength(target_wl)
                if detector is not None and sync_lam:
                    detector.raw_write(f"PM:Lambda {max(1, int(round(wl)))}", pause=0.03)
                if settle_s > 0:
                    ctx.wait(min(0.005, settle_s) if ctx.sim else settle_s)

                power_w = detector.read_value() if detector is not None else math.nan
                if smu is not None:
                    meas_v, meas_i = smu.read()
                else:
                    meas_v, meas_i = math.nan, math.nan

                iph = (meas_i - dark_i_a) if math.isfinite(meas_i) else math.nan
                ev = wavelength_to_photon_energy_ev(wl)
                freq_thz = wavelength_to_photon_freq_thz(wl)
                if math.isfinite(iph) and math.isfinite(power_w) and power_w > 0.0:
                    resp_a_w = iph / power_w
                    eqe_pct = resp_a_w * ev * 100.0 if math.isfinite(ev) else math.nan
                else:
                    resp_a_w = math.nan
                    eqe_pct = math.nan

                rec: dict[str, Any] = {
                    "wavelength_nm": wl,
                    "photon_freq_THz": freq_thz,
                    "photon_energy_eV": ev,
                    "grating": grating,
                    "power_W": power_w,
                    "meas_V": meas_v,
                    "meas_I_A": meas_i,
                    "photocurrent_A": iph,
                    "responsivity_A_W": resp_a_w,
                    "eqe_pct": eqe_pct,
                }
                rows.append(rec)
                buf.append([rec[c] for c in cols])
                ctx.emit("spectral_responsivity", rec, stream="spectral_responsivity", already_saved=True)
                if idx == 1 or idx == len(wls) or idx % max(1, len(wls) // 5) == 0:
                    r_txt = f"{resp_a_w:.4g}" if math.isfinite(resp_a_w) else "-"
                    p_txt = f"{power_w:.3e}" if math.isfinite(power_w) else "-"
                    ctx.log(
                        f"  [{idx:3d}/{len(wls)}] λ={wl:6.1f} nm  f={freq_thz:6.1f} THz  P={p_txt} W  R={r_txt} A/W"
                    )
        finally:
            if smu_active and smu is not None:
                smu.safe_off(reason="spectral_responsivity_done")

        buf.save()

        return {
            "points": len(rows),
            "wl_start_nm": wls[0],
            "wl_stop_nm": wls[-1],
            "grating": grating,
            "bias_v": bias_v,
            "items": cols,
        }
