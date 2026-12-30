"""Static port and dependency checks before device resolution."""
from __future__ import annotations

import math
from dataclasses import replace
from graphlib import CycleError, TopologicalSorter

from .flow_graph import FlowGraph, PortSpec
from .flow_plan import ExecutionPlan


def port_errors(graph: FlowGraph, *, allow_open_inputs: bool = False) -> list[str]:
    """Validate stream wiring without resolving devices or importing drivers."""
    errors = []
    dependencies = TopologicalSorter()
    connected = set()
    for e in graph.edges:
        path = f"{e.src_node}.{e.src_port} → {e.dst_node}.{e.dst_port}"
        src, dst = graph.nodes.get(e.src_node), graph.nodes.get(e.dst_node)
        if src is None or dst is None:
            errors.append(f"{path}: 노드 없음")
            continue
        dependencies.add(dst.id, src.id)
        if not src.has_output(e.src_port):
            errors.append(f"{path}: 출력 포트 없음")
            continue
        if not dst.has_input(e.dst_port):
            errors.append(f"{path}: 입력 포트 없음")
            continue
        connected.add((dst.id, e.dst_port))
        out = src.output_specs.get(e.src_port, PortSpec())
        dtype = "record" if e.src_port == "record" else out.dtype
        if e.dst_port not in dst.input_specs and dst.kind in ("plot", "sink"):
            continue
        target = dst.input_specs.get(e.dst_port, PortSpec())
        for error in target.mismatches(replace(out, dtype=dtype)):
            errors.append(f"{path}: {error}")
    for n in graph.nodes.values():
        for key, spec in n.input_specs.items():
            if not n.has_input(key):
                errors.append(f"{n.id}.{key}: 입력 포트 없음")
            elif spec.required and not allow_open_inputs and (n.id, key) not in connected:
                errors.append(f"{n.id}.{key}: 필수 입력 미연결")
        for key, spec in n.output_specs.items():
            if not n.has_output(key):
                errors.append(f"{n.id}.{key}: 출력 포트 없음")
            elif key == "record" and spec.dtype not in ("any", "record"):
                errors.append(f"{n.id}.record: record 자료형 필요")
    try:
        dependencies.prepare()
    except CycleError as exc:
        errors.append("순환 연결: " + " → ".join(exc.args[1]))
    return errors


def dependency_errors(graph: FlowGraph, plan: ExecutionPlan) -> list[str]:
    """Check analysis prerequisites against the selected schedule without hardware."""
    errors = list(plan.references.errors)
    earlier = set()
    for block in plan.blocks:
        for _, batch in block.batches():
            for node in batch:
                cfg = node.config
                if node.kind == "control" and cfg.get("mode") == "wait_until":
                    params = cfg.get("params") or {}
                    source_id = str(params.get("source_id") or "")
                    sensor = graph.nodes.get(source_id)
                    field = params.get("field")
                    if source_id not in earlier or sensor.kind != "instrument":
                        errors.append(f"{node.id}: 이전 스텝의 활성 Hold 센서를 지정하세요 ({source_id})")
                    elif not field or field == "record" or not sensor.has_output(field):
                        errors.append(f"{node.id}: 센서 출력 없음 ({source_id}.{field})")
                if "required_role" in cfg and (not cfg["required_role"] or not cfg.get("mode")):
                    errors.append(f"{node.id}: 역할과 요구 기능을 지정하세요.")
                dep = cfg.get("depends_on")
                if not dep:
                    continue
                analysis = graph.nodes.get(dep) if isinstance(dep, str) else None
                if not analysis or analysis.kind != "math":
                    errors.append(f"{node.id}: 선행 분석 노드 없음 ({dep})")
                    continue
                if plan.references.positions.get(dep, math.inf) >= plan.references.positions[node.id]:
                    errors.append(f"{node.id}: {dep} 분석 입력은 이전 스텝의 활성 측정 노드에서 받아야 합니다.")
            earlier.update(n.id for n in batch)
    return errors


def validated_plan(graph: FlowGraph, modes, *, hybrid_live, expected_plan):
    """Reject invalid graphs and stale previews before resolving any device."""
    errors = graph.port_errors()
    if errors:
        raise ValueError("\n".join(errors))
    plan = graph.compile_plan(modes, hybrid_live=hybrid_live)
    errors = graph.dependency_errors(plan)
    if errors:
        raise ValueError("\n".join(errors))
    snapshot = plan.snapshot()
    if expected_plan is not None and snapshot != expected_plan:
        raise ValueError("미리보기 이후 실행 계획이 변경되었습니다. 계획을 다시 확인하세요.")
    if not any(batch for block in plan.blocks for _, batch in block.batches()):
        raise RuntimeError("실행할 활성 노드가 없습니다 (모든 그룹이 Mute되었거나 노드 없음).")
    return plan, snapshot
