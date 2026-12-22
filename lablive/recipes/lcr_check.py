"""Hioki 3532-50 LCR HiTESTER 읽기 전용 연결·상태 점검 레시피."""
from __future__ import annotations

from typing import Any

from ..core.recipe import Param, Recipe, RunContext


class LcrCheckRecipe(Recipe):
    name = "lcr_check"
    description = "Hioki 3532-50 LCR 연결 및 상태 점검 (읽기 전용, *RST 미실행)"
    required_roles = {"lcr": "impedance_analyzer"}
    output_ports = ["freq_Hz", "Z", "phase_deg", "Cp", "D"]
    params = [
        Param("measure_once", type=bool, default=True, help="현재 설정으로 1회 측정 값 조회"),
    ]

    def run(self, ctx: RunContext) -> dict[str, Any]:
        lcr = ctx.devices["lcr"]
        st = lcr.status_summary()
        ctx.log(f"  IDN       : {st['idn']}")
        ctx.log(f"  주파수     : {st['freq_Hz']:g} Hz")
        ctx.log(f"  신호 레벨  : {st['level_mode']} {st['level_V']} V")
        ctx.log(f"  범위/속도  : AUTO={st['range_auto']}  SPEED={st['speed']}  AVG={st['averaging']}")
        ctx.log(f"  트리거     : {st['trigger']}")
        ctx.log(f"  출력 항목  : {', '.join(st['items'])}")
        ctx.log(f"  *ESR? 오류 : {st['errors'] or '없음'}")

        rows: list[list[Any]] = [
            ["idn", st["idn"]],
            ["freq_Hz", st["freq_Hz"]],
            ["level_mode", st["level_mode"]],
            ["level_V", st["level_V"]],
            ["range_auto", st["range_auto"]],
            ["speed", st["speed"]],
            ["averaging", st["averaging"]],
            ["trigger", st["trigger"]],
            ["items", ",".join(st["items"])],
            ["errors", "; ".join(st["errors"]) if st["errors"] else "none"],
        ]

        sample: dict[str, float] = {}
        if ctx.params.get("measure_once"):
            sample = lcr.measure_once(read_monitor=True)
            sample["freq_Hz"] = st["freq_Hz"]
            ctx.log(f"  1회 측정  : {sample}")
            ctx.emit("lcr", sample)
            for k, v in sample.items():
                rows.append([f"meas.{k}", v])

        ctx.add_series("lcr_status", ["key", "value"], rows)
        return {**st, "sample": sample}
