"""81110A 펄스 출력 → DSO6104A CH1 자동 스칼라 측정 검증 레시피.

extras/bench/pulse_scope_test.py의 플랫폼 이식판.
"""
from __future__ import annotations

import math
import statistics
from typing import Any

from ..core.recipe import Param, Recipe, RunContext
from ..core.safety import SafetyCheck

SCOPE_RISE = 0.35e-9


def _lvl_tol(ampl: float) -> float:
    return 0.01 * ampl + 0.050


def _build_cases(high_v: float) -> list[dict[str, Any]]:
    sc_vscale = max(0.05, high_v / 5.0)
    sc_vfs = 8.0 * sc_vscale
    sc_vtol = 0.02 * sc_vfs
    return [
        dict(
            name="VFO 1us/100ns",
            src="INT",
            per=1e-6,
            wid=100e-9,
            tran=None,
            tb=200e-9,
            slope="POS",
            meas=[
                ("PER", 1e-6, 0.005 * 1e-6, 0.001 * 1e-6 + 100e-12),
                ("PWID", 100e-9, 0.005 * 100e-9 + 250e-12, 100e-12),
                ("VTOP", high_v, _lvl_tol(high_v), sc_vtol),
                ("VBAS", 0.0, _lvl_tol(high_v), sc_vtol),
            ],
        ),
        dict(
            name="VFO 100ns/20ns",
            src="INT",
            per=100e-9,
            wid=20e-9,
            tran=None,
            tb=20e-9,
            slope="POS",
            meas=[
                ("PER", 100e-9, 0.005 * 100e-9, 100e-12),
                ("PWID", 20e-9, 0.005 * 20e-9 + 250e-12, 100e-12),
            ],
        ),
        dict(
            name="VFO 10us/1us",
            src="INT",
            per=10e-6,
            wid=1e-6,
            tran=None,
            tb=2e-6,
            slope="POS",
            meas=[
                ("PER", 10e-6, 0.005 * 10e-6, 0.001 * 10e-6),
                ("PWID", 1e-6, 0.005 * 1e-6 + 250e-12, 0.001 * 1e-6),
            ],
        ),
        dict(
            name="PLL 1us/100ns",
            src="INT2",
            per=1e-6,
            wid=100e-9,
            tran=None,
            tb=200e-9,
            slope="POS",
            meas=[("PER", 1e-6, 0.0001 * 1e-6, 0.001 * 1e-6 + 100e-12)],
        ),
        dict(
            name="상승 5ns",
            src="INT",
            per=1e-6,
            wid=200e-9,
            tran=5e-9,
            tb=2e-9,
            slope="POS",
            meas=[("RIS", math.hypot(5e-9, SCOPE_RISE), 0.10 * 5e-9 + 200e-12, 150e-12)],
        ),
        dict(
            name="하강 5ns",
            src="INT",
            per=1e-6,
            wid=200e-9,
            tran=5e-9,
            tb=2e-9,
            slope="NEG",
            meas=[("FALL", math.hypot(5e-9, SCOPE_RISE), 0.10 * 5e-9 + 200e-12, 150e-12)],
        ),
        dict(
            name="최소 상승 2ns",
            src="INT",
            per=1e-6,
            wid=200e-9,
            tran=2e-9,
            tb=1e-9,
            slope="POS",
            meas=[("RIS", math.hypot(2e-9, SCOPE_RISE), 0.10 * 2e-9 + 200e-12, 150e-12)],
        ),
    ]


class PulseScopeRecipe(Recipe):
    name = "pulse_scope"
    description = "81110A 펄스 출력 사양 검증 (DSO6104A 자동 스칼라 측정)"
    required_roles = {"pulser": "pulse_generator", "scope": "oscilloscope"}
    params = [
        Param("shots", type=int, default=5, help="경우당 단발 획득 횟수"),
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
        shots = max(1, int(ctx.params["shots"]))
        high_v = float(ctx.params["high_v"])

        rb = pg.configure_base(high_v=high_v, low_v=0.0, ext_imp="50OHM")
        if not (-0.2 <= rb["low"] <= rb["high"] <= max(1.2, high_v * 1.2)):
            raise RuntimeError(f"81110A 레벨 되읽기 범위 초과: {rb}")

        sc_vscale = max(0.05, high_v / 5.0)
        for cmd in (
            "*CLS",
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
            ":TRIG:SWE NORM",
            ":MEAS:DEF THR,STAN",
        ):
            sc.raw_write(cmd)
        sc.raw_query("*OPC?")

        pg.output(1, True)
        ctx.wait(0.05 if ctx.sim else 0.5, label="출력 안정화")
        errs = pg.errors()
        if errs:
            raise RuntimeError("81110A 출력 ON 오류: " + "; ".join(errs))

        rows: list[list[Any]] = []
        ok_count = 0
        fail_count = 0
        for case in _build_cases(high_v):
            ctx.check_abort()
            ctx.log(f"== {case['name']}")
            pg_errs = pg.set_timing(
                period_s=case["per"], width_s=case["wid"], tran_s=case["tran"], source=case["src"]
            )
            if pg_errs:
                ctx.log(f"  [건너뜀] 81110A 설정 오류: {pg_errs}")
                rows.append([case["name"], "", "", "", "", "", "", "81110A 오류"])
                fail_count += 1
                continue
            sc.raw_write(f":TIM:SCAL {case['tb']:.6g}")
            sc.raw_write(f":TRIG:EDGE:SLOP {case['slope']}")
            sc.raw_query("*OPC?")
            ctx.wait(0.02 if ctx.sim else 0.3)

            vals: dict[str, list[float]] = {m[0]: [] for m in case["meas"]}
            for _ in range(shots):
                ctx.check_abort()
                sc.raw_write(":DIG CHAN1")
                sc.raw_query("*OPC?")
                for m_key, *_ in case["meas"]:
                    v = sc.measure_scalar(m_key, channel=1)
                    if abs(v) < 9e37:
                        vals[m_key].append(v)

            for m_key, exp, spec, scope_allow in case["meas"]:
                if not vals[m_key]:
                    rows.append([case["name"], m_key, exp, "", "", spec, scope_allow, "측정 불가"])
                    fail_count += 1
                    continue
                med = statistics.median(vals[m_key])
                err = med - exp
                ok = abs(err) <= spec + scope_allow
                verdict = "OK" if ok else "범위 밖"
                if ok:
                    ok_count += 1
                else:
                    fail_count += 1
                ctx.log(f"  {m_key:5s} 기대={exp:.4g} 측정={med:.4g} 오차={err:+.3g} → {verdict}")
                rows.append([case["name"], m_key, exp, med, err, spec, scope_allow, verdict])

        # 스코프 하드웨어 카운터 (PLL 1 MHz)
        pg.set_timing(period_s=1e-6, width_s=100e-9, tran_s=2e-9, source="INT2")
        sc.raw_write(":TIM:SCAL 200E-9")
        sc.raw_write(":TRIG:EDGE:SLOP POS")
        sc.raw_write(":MEAS:CLE")
        sc.raw_write(":RUN")
        ctx.wait(0.05 if ctx.sim else 1.2, label="카운터 대기")
        counter_hz: float | None = None
        try:
            counter_hz = sc.measure_scalar("COUN", channel=1)
            ppm = (counter_hz / 1e6 - 1.0) * 1e6
            rows.append(["PLL 카운터", "COUN", 1e6, counter_hz, counter_hz - 1e6, 100.0, "", "INFO"])
            ctx.log(f"  카운터: {counter_hz:.3f} Hz ({ppm:+.1f} ppm)")
        except Exception as e:  # noqa: BLE001
            ctx.log(f"  [참고] 카운터 측정 생략: {e}")

        ctx.add_series(
            "pulse_scope",
            ["case", "metric", "expected_SI", "measured_SI", "error_SI", "spec_SI", "scope_allow_SI", "verdict"],
            rows,
        )
        return {
            "shots": shots,
            "ok_count": ok_count,
            "fail_count": fail_count,
            "counter_hz": counter_hz,
        }
