"""조건문 루프·하위 레시피 조합 템플릿 (예: 온도/광조건 사이클).

향후 Hioki 3532-50 / VersaSTAT 3의 C-f 레시피가 추가되면
`ctx.call_recipe("smu_iv", ...)` 옆에 `ctx.call_recipe("cf_sweep", ...)` 형태로
동일하게 조합할 수 있는 기준 템플릿이다.
"""
from __future__ import annotations

from typing import Any

from ..core.recipe import Param, Recipe, RunContext
from ..core.safety import SafetyCheck


class LoopExampleRecipe(Recipe):
    name = "loop_example"
    description = "조건문 루프·안정화 대기·하위 레시피 조합 템플릿 (SMU I-V 반복)"
    required_roles = {"smu": "source_meter"}
    optional_roles = {"detector": "optical_detector"}
    params = [
        Param("cycles", type=int, default=2, help="사이클 반복 횟수"),
        Param("settle_s", type=float, default=0.2, help="단계 간 안정화 대기 (s)", unit="s"),
        Param("i_stop", type=float, default=0.01, help="각 I-V 끝 전류 (A)", unit="A"),
        Param("points", type=int, default=5, help="각 I-V 스윕 점 수"),
        Param("compliance_v", type=float, default=12.0, help="전압 상한 (V)", unit="V"),
    ]

    def safety_checks(self, params, devices):
        smu = devices["smu"]
        i_stop = abs(float(params["i_stop"]))
        v_comp = abs(float(params["compliance_v"]))
        return [
            SafetyCheck(smu.spec.name, "current_A", i_stop, label="루프 I-V 최대 전류"),
            SafetyCheck(smu.spec.name, "voltage_V", v_comp, label="루프 전압 상한"),
            SafetyCheck(smu.spec.name, "power_W", i_stop * v_comp, label="루프 최대 예상 전력"),
        ]

    def run(self, ctx: RunContext) -> dict[str, Any]:
        p = ctx.params
        cycles = max(1, int(p["cycles"]))
        settle_s = max(0.0, float(p["settle_s"]))
        i_stop = float(p["i_stop"])
        points = max(1, int(p["points"]))
        comp_v = float(p["compliance_v"])

        step_rows: list[list[Any]] = []
        child_ids: list[str] = []
        aborted_on_trip = False

        for c in range(1, cycles + 1):
            ctx.check_abort()
            temp_k = 300.0 + (c - 1) * 10.0  # 예시 조건 태그 (실제 온도계 연동 시 교체)
            cond_dark = {"temp_k": temp_k, "light": "dark"}
            ctx.log(f"\n=== 사이클 {c}/{cycles} ({temp_k:g} K, dark) ===")

            # 조건 안정화 대기 예시 (실제 온도 컨트롤러의 read_fn으로 교체)
            ctx.wait_until(
                read_fn=lambda target=temp_k: target,
                predicate=lambda t, target=temp_k: abs(t - target) <= 0.5,
                stable_for_s=0.05 if ctx.sim else 0.2,
                timeout_s=10.0,
                poll_s=0.05,
                label=f"{temp_k:g} K 안정화",
            )

            res_dark = ctx.call_recipe(
                "smu_iv",
                raw_params={
                    "i_start": min(1e-4, i_stop),
                    "i_stop": i_stop,
                    "points": points,
                    "compliance_v": comp_v,
                    "dwell_s": 0.01 if ctx.sim else 0.05,
                },
                conditions=cond_dark,
            )
            child_ids.append(res_dark["run_id"])
            step_rows.append(
                [c, temp_k, "dark", res_dark["run_id"], res_dark["status"], res_dark["summary"].get("v_max"), int(bool(res_dark["summary"].get("tripped")))]
            )

            # 조건문 분기 예시: compliance 도달 시 후속 단계 중단
            if res_dark["summary"].get("tripped"):
                ctx.log("  [분기] compliance 도달 → 이후 사이클 중단")
                aborted_on_trip = True
                break

            ctx.wait(settle_s, label="광 조건 전환 전 안정화")

            cond_light = {"temp_k": temp_k, "light": "light"}
            ctx.log(f"=== 사이클 {c}/{cycles} ({temp_k:g} K, light) ===")
            res_light = ctx.call_recipe(
                "smu_iv",
                raw_params={
                    "i_start": min(1e-4, i_stop),
                    "i_stop": i_stop,
                    "points": points,
                    "compliance_v": comp_v,
                    "dwell_s": 0.01 if ctx.sim else 0.05,
                },
                conditions=cond_light,
            )
            child_ids.append(res_light["run_id"])
            step_rows.append(
                [c, temp_k, "light", res_light["run_id"], res_light["status"], res_light["summary"].get("v_max"), int(bool(res_light["summary"].get("tripped")))]
            )

            if res_light["summary"].get("tripped"):
                ctx.log("  [분기] 광 조건 compliance 도달 → 이후 사이클 중단")
                aborted_on_trip = True
                break

            if c < cycles:
                ctx.wait(settle_s, label="다음 온도 사이클 대기")

        ctx.add_series(
            "loop_summary",
            ["cycle", "temp_k", "light", "child_run_id", "status", "v_max", "tripped"],
            step_rows,
        )
        return {
            "cycles_requested": cycles,
            "steps_executed": len(child_ids),
            "child_run_ids": child_ids,
            "aborted_on_trip": aborted_on_trip,
        }
