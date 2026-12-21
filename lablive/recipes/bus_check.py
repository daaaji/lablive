"""전체 물리 버스(GPIB / USBTMC / RS-232) 연결·식별 점검 레시피 (읽기 전용)."""
from __future__ import annotations

from ..core.bench import scan_all_buses
from ..core.recipe import Recipe, RunContext


class BusCheckRecipe(Recipe):
    name = "bus_check"
    description = "전체 버스(GPIB, USB-B, RS-232) 연결 장비 *IDN? 읽기 전용 점검"
    required_roles = {}
    optional_roles = {}
    params = []

    def run(self, ctx: RunContext):
        hits = scan_all_buses(ctx.registry, sim=ctx.sim, warn=ctx.log)
        rows = []
        matched = 0
        for h in hits:
            if h.get("driver"):
                matched += 1
            rows.append(
                [
                    h.get("address", ""),
                    h.get("transport", ""),
                    h.get("driver") or "-",
                    ",".join(h.get("roles") or []),
                    h.get("idn", ""),
                ]
            )
            ctx.log(
                f"  {h.get('address', ''):40s} [{h.get('transport', ''):5s}] "
                f"{(h.get('driver') or '-'):18s} {h.get('idn', '')}"
            )
        ctx.add_series("bus_scan", ["address", "transport", "driver", "roles", "idn"], rows)
        return {"total_resources": len(hits), "matched_drivers": matched}
