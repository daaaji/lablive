"""Build the ordered workflow schedule shared by Studio preview and execution."""
from __future__ import annotations

import json
import re
from copy import deepcopy
from dataclasses import asdict, dataclass, field, replace
from graphlib import CycleError, TopologicalSorter
from typing import Any

from .bus import bus_key
from .flow_graph import FlowGraph, FlowGroup, FlowNode, node_device_key
from .references import ReferencePlan


@dataclass
class PlanBlock:
    """One group body (before loop expansion), or the free-node phase."""
    group: FlowGroup | None
    items: list[PlanBlock | list[FlowNode]] = field(default_factory=list)

    def batches(self):
        for item in self.items:
            if isinstance(item, PlanBlock):
                yield from item.batches()
            else:
                yield self.group, item

    def snapshot(self) -> dict[str, Any]:
        g = self.group
        return {
            "group": g.id if g else None,
            **({"library": g.library_name, "version": g.library_version} if g and g.library_name else {}),
            "loop": None if not g else {
                "mode": g.loop_mode, "repeat": int(g.repeat), "settle_s": float(g.settle_s),
                "while_expr": g.while_expr, "max_iters": int(g.max_iters),
                "for_var": g.for_var, "for_values": g.for_values,
            },
            "items": [
                item.snapshot() if isinstance(item, PlanBlock) else
                {"step": int(item[0].step_order), "nodes": [n.id for n in item]}
                for item in self.items
            ],
        }


@dataclass
class ExecutionPlan:
    blocks: list[PlanBlock]
    live_ids: set[str]
    hybrid_live: bool
    references: ReferencePlan

    def snapshot(self) -> dict[str, Any]:
        return {
            "hybrid_live": self.hybrid_live,
            "math": self.references.snapshot,
            "postprocess": self.references.postprocess,
            "param_bindings": {k: binding.snapshot() for k, binding in self.references.parameters.items()},
            "free_live": [n.id for block in self.blocks if block.group is None
                          for _, batch in block.batches() for n in batch if n.id in self.live_ids],
            "blocks": [block.snapshot() for block in self.blocks],
            "wait_until": {n.id: dict(n.config.get("params") or {})
                           for block in self.blocks for _, batch in block.batches() for n in batch
                           if n.kind == "control" and n.config.get("mode") == "wait_until"},
            "requirements": {
                n.id: {
                    "role": n.config.get("required_role"), "mode": n.config.get("mode"),
                    "output_map": deepcopy(n.config.get("output_map", {})),
                    "outputs": {k: asdict(v) for k, v in n.output_specs.items()},
                    "driver": n.config.get("driver"), "address": n.config.get("address"),
                    "depends_on": n.config.get("depends_on"),
                    "channel": (n.config.get("params") or {}).get("channel"),
                }
                for block in self.blocks for _, batch in block.batches() for n in batch
                if "required_role" in n.config or n.config.get("depends_on") or n.config.get("param_bindings")
            },
        }


def compile_plan(graph: FlowGraph, mode_registry: Any = None, *, hybrid_live: bool = False) -> ExecutionPlan:
    parents = TopologicalSorter()
    for group in graph.groups.values():
        if group.parent_group_id in graph.groups:
            parents.add(group.id, group.parent_group_id)
    try:
        parents.prepare()
    except CycleError as exc:
        raise ValueError("그룹 순환 참조: " + " → ".join(exc.args[1])) from exc

    steps: dict[str | None, dict[int, list[FlowNode]]] = {}
    for node in sorted(graph.nodes.values(), key=lambda n: n.id):
        if node.kind in ("source", "instrument", "control"):
            owner = node.group_id if node.group_id in graph.groups else None
            steps.setdefault(owner, {}).setdefault(int(node.step_order), []).append(node)

    def build(g: FlowGroup, depth: int) -> PlanBlock:
        if depth > 12:
            raise ValueError(f"그룹 중첩 깊이 제한 초과: {g.title}")
        # Stable sort puts a parallel batch before children with the same order.
        entries: list[tuple[int, PlanBlock | list[FlowNode]]] = list(steps.get(g.id, {}).items())
        for child in graph.child_groups(g.id):
            if not child.muted:
                entries.append((int(child.order), build(child, depth + 1)))
        return PlanBlock(replace(g), [item for _, item in sorted(entries, key=lambda pair: pair[0])])

    blocks = [build(g, 0) for g in graph.child_groups(None) if not g.muted]
    free = PlanBlock(None)
    live_ids = set()
    for _, batch in sorted(steps.get(None, {}).items()):
        free.items.append(batch)
        for n in batch:
            if n.kind == "instrument" and mode_registry is not None:
                try:
                    if mode_registry.get(n.config.get("driver"), n.config.get("mode")).hold:
                        live_ids.add(n.id)
                except KeyError:
                    pass  # Unknown modes are diagnosed during device preflight.
    if free.items:
        blocks.insert(0 if hybrid_live else len(blocks), free)
    return ExecutionPlan(blocks, live_ids, hybrid_live, ReferencePlan(graph, blocks, mode_registry))


def describe_plan(graph: FlowGraph, mode_registry: Any = None, *, hybrid_live: bool = False,
                  driver_registry: Any = None) -> dict[str, Any]:
    try:
        plan = graph.compile_plan(mode_registry, hybrid_live=hybrid_live)
    except ValueError as exc:
        return {"errors": [str(exc), *graph.port_errors()], "lines": [], "warnings": [],
                "execution_plan": None, "free_live": [], "free_oneshot": []}
    free_live: list[FlowNode] = []
    free_oneshot: list[FlowNode] = []
    free_live_keys: set[str] = set()
    group_keys: set[str] = set()
    lines: list[str] = []

    def _loop_label(g: FlowGroup) -> str:
        if g.loop_kind == "if":
            return f"If ({g.while_expr})"
        if g.loop_kind == "else":
            return "Else"
        if g.loop_kind == "for":
            return f"For {g.for_var}=[{g.for_values}]"
        if g.loop_kind == "while":
            return f"While ({g.while_expr}) max={g.iteration_limit}"
        return f"Repeat {g.iteration_limit}x"

    def render(block: PlanBlock, depth: int, for_vars: frozenset[str] = frozenset()) -> None:
        pad = "  " * depth
        g = block.group
        if g and g.loop_kind == "for":
            for_vars = for_vars | {str(g.for_var or "x").strip()}

        def show_math(event):
            for key in plan.references.after.get(event, ()):
                sources = ", ".join(plan.references.snapshot[key]["sources"])
                spec = plan.references.http.get(key)
                label = f"HTTP 127.0.0.1:{spec['port']} ({spec['timeout_s']}s)" if spec else "Math"
                lines.append(f"{pad}  ├─ {label} {key} ← {sources} (스텝 완료 후)")

        if g:
            label = "후처리 그룹" if g.id in plan.references.postprocess else "그룹"
            lines.append(f"{pad}{label} #{g.order} {g.title} — {_loop_label(g)}")
        else:
            lines.append("[자유 노드]")
        show_math(("enter", g.id if g else None))
        for item in block.items:
            if isinstance(item, PlanBlock):
                render(item, depth + 1, for_vars)
                show_math(("exit", item.group.id))
                continue
            labels = []
            for n in item:
                dk, drv, addr = node_device_key(n)
                tag = n.config.get("recipe") if n.kind == "source" else (
                    f"{drv}{'@' + addr if addr else ''}:{n.config.get('mode')}"
                )
                kind = ""
                if not g:
                    if n.id in plan.live_ids:
                        free_live.append(n)
                        free_live_keys.add(dk)
                        kind = "상시 "
                    else:
                        free_oneshot.append(n)
                        kind = "1회 "
                elif n.kind == "instrument":
                    group_keys.add(dk)
                if n.config.get("required_role"):
                    tag = f"{n.config['required_role']} / {n.config.get('mode')} · {n.config.get('driver') or '미연결'}{('@' + addr) if addr else ''}"
                    if n.config.get("output_map"):
                        tag += " · 출력 매핑 " + json.dumps(n.config["output_map"], ensure_ascii=False)
                if n.config.get("depends_on"):
                    tag += f" · {n.config['depends_on']} 분석 후"
                if n.id in plan.references.parameters:
                    tag += " · 동적 설정 " + json.dumps(n.config["param_bindings"], ensure_ascii=False)
                if n.kind == "control" and n.config.get("mode") == "wait_until":
                    p = {key: f"For {key}" if key in for_vars else value
                         for key, value in (n.config.get("params") or {}).items()}
                    tag = (f"{p.get('source_id')}.{p.get('field')} · {p.get('target', 0)} ± {p.get('tolerance', 0.1)}"
                           f" · {p.get('stable_s', 1)}s 유지 / {p.get('timeout_s', 30)}s 제한")
                labels.append(f"{kind}{n.title} ({tag})")
            parallel = " 병렬" if len(item) > 1 else ""
            lines.append(f"{pad}  ├─ [#{item[0].step_order}{parallel}] " + ", ".join(labels))
            show_math(("batch", item[0].id))

    for block in plan.blocks:
        render(block, 0)
    for g in graph.groups.values():
        if g.muted:
            lines.append(f"[MUTE] 그룹 #{g.order} {g.title}")

    warnings: list[str] = []
    for dk in sorted(free_live_keys & group_keys):
        warnings.append(f"동일 장비 공유({dk}): 그룹 시퀀스 실행 중 자유 폴링이 일시정지됩니다.")

    def gpib_board(key: str) -> str | None:
        driver, _, address = key.partition("@")
        if address:
            board = bus_key(address)
            return board if re.fullmatch(r"GPIB\d+", board) else None
        if driver_registry is None:
            return None
        try:
            return "*" if "gpib" in driver_registry.get(driver).transports else None
        except KeyError:
            return None

    boards = {gpib_board(k) for k in group_keys} - {None}
    for dk in sorted(free_live_keys - group_keys):
        board = gpib_board(dk)
        if board and boards and (board in boards or board == "*" or "*" in boards):
            if board != "*" and board in boards:
                warnings.append(f"공유 {board} 버스({dk}): 같은 버스의 그룹 작업 중 자유 폴링이 일시정지됩니다.")
            else:
                warnings.append(f"GPIB 버스 공유 가능({dk}): 연결 후 같은 보드인 경우에만 자유 폴링이 일시정지됩니다.")
    return {
        "execution_plan": plan.snapshot(),
        "free_live": [n.id for n in free_live],
        "free_oneshot": [n.id for n in free_oneshot],
        "warnings": warnings,
        "errors": graph.port_errors() + graph.dependency_errors(plan),
        "lines": lines,
    }
