"""Workflow data model, graph editing and versioned JSON interchange."""
from __future__ import annotations

import hashlib
import json
import os
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .workflow_format import FORMAT_VERSION, read_json, validate_workflow

if TYPE_CHECKING:
    from .flow_plan import ExecutionPlan


@dataclass(frozen=True)
class PortSpec:
    """Static wire contract. Direction comes from the owning input/output map."""
    dtype: str = "any"
    unit: str = ""
    required: bool = False
    description: str = ""
    quantity: str = ""
    value_kind: str = ""
    shape: str = "scalar"

    def __post_init__(self) -> None:
        if self.dtype not in ("any", "record", "number", "bool", "string"):
            raise ValueError(f"지원하지 않는 포트 자료형: {self.dtype}")
        if not isinstance(self.required, bool) or not isinstance(self.unit, str):
            raise ValueError("포트 required는 bool, unit은 문자열이어야 합니다.")
        if not isinstance(self.quantity, str) or self.value_kind not in ("", "measurement", "setpoint"):
            raise ValueError("포트 물리량 또는 값 구분 오류")
        if self.shape not in ("scalar", "array"):
            raise ValueError("포트 형태는 scalar 또는 array여야 합니다.")

    def mismatches(self, actual):
        for attr, label in (("dtype", "자료형"), ("unit", "단위"), ("quantity", "물리량"),
                            ("value_kind", "값 구분"), ("shape", "형태")):
            expected = getattr(self, attr)
            if expected and not (attr == "dtype" and expected == "any") and expected != getattr(actual, attr):
                yield f"{label} 불일치 ({getattr(actual, attr) or '?'} → {expected})"


@dataclass
class FlowNode:
    id: str
    kind: str  # "instrument" | "control" | "source" | "math" | "plot" | "sink"
    title: str
    x: float = 0.0
    y: float = 0.0
    config: dict[str, Any] = field(default_factory=dict)
    inputs: list[str] = field(default_factory=list)
    outputs: list[str] = field(default_factory=list)
    step_order: int = 1
    group_id: str | None = None
    input_specs: dict[str, PortSpec] = field(default_factory=dict)
    output_specs: dict[str, PortSpec] = field(default_factory=dict)

    def has_input(self, key: str) -> bool:
        return self.kind in ("math", "plot", "sink") and key in (self.inputs or ["in"])

    def has_output(self, key: str) -> bool:
        return self.kind in ("source", "instrument", "control", "math") and (
            key == "record" or key in self.outputs
        )

    def input_keys(self) -> list[str]:
        return [k for k in dict.fromkeys(self.inputs or ["in"]) if self.has_input(k)]

    def output_keys(self) -> list[str]:
        return [k for k in dict.fromkeys([*self.outputs, "record"]) if self.has_output(k)]

    def physical_output(self, key):
        mapping = self.config.get("output_map", {})
        if not isinstance(mapping, dict) or not isinstance(mapping.get(key, key), str):
            raise ValueError(f"{self.id}: 출력 매핑 형식 오류")
        return mapping.get(key, key)

    def port_contract(self) -> dict[str, Any]:
        return {
            "inputs": list(self.inputs),
            "outputs": list(self.outputs),
            "input_specs": {k: asdict(v) for k, v in self.input_specs.items()},
            "output_specs": {k: asdict(v) for k, v in self.output_specs.items()},
        }

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "kind": self.kind,
            "title": self.title,
            "x": float(self.x),
            "y": float(self.y),
            "config": dict(self.config),
            **self.port_contract(),
            "step_order": int(self.step_order),
            "group_id": self.group_id,
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> FlowNode:
        return cls(
            id=str(d["id"]),
            kind=str(d["kind"]),
            title=str(d.get("title") or d["id"]),
            x=float(d.get("x", 0.0)),
            y=float(d.get("y", 0.0)),
            config=dict(d.get("config") or {}),
            inputs=[str(p) for p in (d.get("inputs") or [])],
            outputs=[str(p) for p in (d.get("outputs") or [])],
            input_specs={k: PortSpec(**v) for k, v in (d.get("input_specs") or {}).items()},
            output_specs={k: PortSpec(**v) for k, v in (d.get("output_specs") or {}).items()},
            step_order=int(d.get("step_order", 1)),
            group_id=str(d["group_id"]) if d.get("group_id") else None,
        )


@dataclass
class FlowGroup:
    id: str
    title: str
    x: float = 0.0
    y: float = 0.0
    w: float = 520.0
    h: float = 280.0
    order: int = 1
    repeat: int = 1
    settle_s: float = 0.0
    muted: bool = False
    parent_group_id: str | None = None
    loop_mode: str = "repeat"  # repeat, while, for, if, else
    while_expr: str = ""
    max_iters: int = 50
    for_var: str = ""
    for_values: str = ""
    library_name: str = ""
    library_version: int = 0

    @property
    def loop_kind(self) -> str:
        return str(self.loop_mode or "repeat").lower()

    @property
    def iteration_limit(self) -> int:
        if self.loop_kind in ("if", "else"):
            return 1
        if self.loop_kind == "while":
            return max(1, int(self.max_iters or 50))
        if self.loop_kind == "for":
            return len(_parse_for_values(self.for_values))
        return max(1, int(self.repeat or 1))

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "title": self.title,
            "x": float(self.x),
            "y": float(self.y),
            "w": float(self.w),
            "h": float(self.h),
            "order": int(self.order),
            "repeat": int(self.repeat),
            "settle_s": float(self.settle_s),
            "muted": bool(self.muted),
            "parent_group_id": self.parent_group_id,
            "loop_mode": self.loop_kind,
            "while_expr": str(self.while_expr or ""),
            "max_iters": int(self.max_iters),
            "for_var": str(self.for_var or ""),
            "for_values": str(self.for_values or ""),
            "library_name": self.library_name,
            "library_version": self.library_version,
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> FlowGroup:
        return cls(
            id=str(d["id"]),
            title=str(d.get("title") or d["id"]),
            x=float(d.get("x", 0.0)),
            y=float(d.get("y", 0.0)),
            w=float(d.get("w", 520.0)),
            h=float(d.get("h", 280.0)),
            order=int(d.get("order", 1)),
            repeat=max(1, int(d.get("repeat", 1))),
            settle_s=max(0.0, float(d.get("settle_s", 0.0))),
            muted=bool(d.get("muted", False)),
            parent_group_id=str(d["parent_group_id"]) if d.get("parent_group_id") else None,
            loop_mode=str(d.get("loop_mode") or "repeat"),
            while_expr=str(d.get("while_expr") or ""),
            max_iters=max(1, int(d.get("max_iters") or 50)),
            for_var=str(d.get("for_var") or ""),
            for_values=str(d.get("for_values") or ""),
            library_name=str(d.get("library_name") or ""),
            library_version=int(d.get("library_version") or 0),
        )


@dataclass
class FlowEdge:
    src_node: str
    src_port: str
    dst_node: str
    dst_port: str

    def to_dict(self) -> dict[str, str]:
        return {
            "src_node": self.src_node,
            "src_port": self.src_port,
            "dst_node": self.dst_node,
            "dst_port": self.dst_port,
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> FlowEdge:
        return cls(
            src_node=str(d["src_node"]),
            src_port=str(d.get("src_port") or "record"),
            dst_node=str(d["dst_node"]),
            dst_port=str(d.get("dst_port") or "in"),
        )


def node_device_key(node: FlowNode) -> tuple[str, str, str]:
    """노드의 (장치키, 드라이버명, 주소) 반환. 주소 지정 시 'driver@address'로 독립 인스턴스 구분."""
    drv = str(node.config.get("driver") or "control")
    addr = str(node.config.get("address") or "").strip()
    dev_key = f"{drv}@{addr}" if addr else drv
    return dev_key, drv, addr


def _parse_for_values(spec: str) -> list[Any]:
    s = str(spec or "").strip()
    if not s:
        return []
    if "->" in s or "~" in s or ":to:" in s:
        from .modes import parse_voltage_segments

        return [v for _, v in parse_voltage_segments(s)]
    out: list[Any] = []
    for tok in s.split(","):
        t = tok.strip()
        if not t:
            continue
        try:
            out.append(float(t))
        except ValueError:
            out.append(t)
    return out


def _apply_loop_vars(raw_params: dict[str, Any], loop_vars: dict[str, Any]) -> dict[str, Any]:
    if not loop_vars:
        return dict(raw_params)
    out = dict(raw_params)
    for k, v in loop_vars.items():
        if k in out:
            out[k] = v
    for k, v in list(out.items()):
        if isinstance(v, str) and "{" in v and "}" in v:
            try:
                out[k] = v.format(**loop_vars)
            except (KeyError, ValueError):
                pass
    return out


class FlowGraph:
    def __init__(self, name: str = "untitled"):
        self.name = name
        self.nodes: dict[str, FlowNode] = {}
        self.edges: list[FlowEdge] = []
        self.groups: dict[str, FlowGroup] = {}

    def add_node(self, node: FlowNode) -> FlowNode:
        self.nodes[node.id] = node
        return node

    def remove_node(self, node_id: str) -> None:
        self.nodes.pop(node_id, None)
        self.edges = [e for e in self.edges if e.src_node != node_id and e.dst_node != node_id]

    def add_group(self, group: FlowGroup) -> FlowGroup:
        self.groups[group.id] = group
        return group

    def remove_group(self, group_id: str) -> None:
        self.groups.pop(group_id, None)
        for n in self.nodes.values():
            if n.group_id == group_id:
                n.group_id = None
        for g in self.groups.values():
            if g.parent_group_id == group_id:
                g.parent_group_id = None

    def child_groups(self, parent_id: str | None) -> list[FlowGroup]:
        if parent_id is None:
            return sorted(
                [g for g in self.groups.values() if not g.parent_group_id or g.parent_group_id not in self.groups],
                key=lambda g: (g.order, g.id),
            )
        return sorted(
            [g for g in self.groups.values() if g.parent_group_id == parent_id],
            key=lambda g: (g.order, g.id),
        )

    def group_descendants(self, group_id: str) -> set[str]:
        out: set[str] = set()
        stack = [group_id]
        while stack:
            cur = stack.pop()
            for g in self.groups.values():
                if g.parent_group_id == cur and g.id not in out:
                    out.add(g.id)
                    stack.append(g.id)
        return out

    def structure_hash(self) -> str:
        """노드·그룹 배치 좌표(x,y,w,h)를 제외한 토폴로지/실행 구조 해시."""
        payload = {
            "nodes": sorted(
                [
                    {
                        "id": n.id,
                        "kind": n.kind,
                        "driver": n.config.get("driver"),
                        "address": n.config.get("address"),
                        "mode": n.config.get("mode"),
                        "required_role": n.config.get("required_role"),
                        "output_map": n.config.get("output_map"),
                        "depends_on": n.config.get("depends_on"),
                        "channel": (n.config.get("params") or {}).get("channel"),
                        "wait_until": n.config.get("params") if n.config.get("mode") == "wait_until" else None,
                        "math": n.config if n.kind == "math" else None,
                        "dynamic": n.config if n.config.get("param_bindings") else None,
                        "recipe": n.config.get("recipe"),
                        **n.port_contract(),
                        "step_order": int(n.step_order),
                        "group_id": n.group_id,
                    }
                    for n in self.nodes.values()
                ],
                key=lambda d: d["id"],
            ),
            "groups": sorted(
                [
                    {
                        "id": g.id,
                        "parent_group_id": g.parent_group_id,
                        "library_name": g.library_name,
                        "library_version": g.library_version,
                        "order": int(g.order),
                        "loop_mode": g.loop_mode,
                        "repeat": int(g.repeat),
                        "settle_s": float(g.settle_s),
                        "while_expr": g.while_expr,
                        "max_iters": int(g.max_iters),
                        "for_var": g.for_var,
                        "for_values": g.for_values,
                        "muted": bool(g.muted),
                    }
                    for g in self.groups.values()
                ],
                key=lambda d: d["id"],
            ),
            "edges": sorted(
                [(e.src_node, e.src_port, e.dst_node, e.dst_port) for e in self.edges]
            ),
        }
        raw = json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
        return hashlib.sha256(raw).hexdigest()

    def port_errors(self, *, allow_open_inputs: bool = False) -> list[str]:
        """Validate stream wiring without resolving devices or importing drivers."""
        from .flow_validation import port_errors
        return port_errors(self, allow_open_inputs=allow_open_inputs)

    def dependency_errors(self, plan: ExecutionPlan) -> list[str]:
        """Check analysis prerequisites against the selected schedule without hardware."""
        from .flow_validation import dependency_errors
        return dependency_errors(self, plan)

    def compile_plan(self, mode_registry: Any = None, *, hybrid_live: bool = False) -> ExecutionPlan:
        from .flow_plan import compile_plan
        return compile_plan(self, mode_registry, hybrid_live=hybrid_live)

    def describe_plan(self, mode_registry: Any = None, *, hybrid_live: bool = False,
                      driver_registry: Any = None) -> dict[str, Any]:
        from .flow_plan import describe_plan
        return describe_plan(self, mode_registry, hybrid_live=hybrid_live, driver_registry=driver_registry)

    def add_edge(self, src_node: str, src_port: str, dst_node: str, dst_port: str) -> FlowEdge:
        if src_node not in self.nodes or dst_node not in self.nodes:
            raise KeyError(f"연결 대상 노드 없음: {src_node} -> {dst_node}")
        edge = FlowEdge(src_node, src_port, dst_node, dst_port)
        if edge not in self.edges:
            self.edges.append(edge)
        return edge

    def remove_edge(self, edge: FlowEdge) -> None:
        self.edges = [e for e in self.edges if e != edge]

    def outgoing(self, node_id: str) -> list[FlowEdge]:
        return [e for e in self.edges if e.src_node == node_id]

    def incoming(self, node_id: str) -> list[FlowEdge]:
        return [e for e in self.edges if e.dst_node == node_id]

    def available_input_keys(self, node_id: str, _visited: set[str] | None = None) -> list[str]:
        """노드로 실제로 연결된 입력 포트에서 받을 수 있는 키 목록 반환 (+ elapsed_s, step_elapsed_s)."""
        visited = set() if _visited is None else _visited
        if node_id in visited:
            return []
        visited.add(node_id)

        edges = self.incoming(node_id)
        if not edges:
            return []

        keys: list[str] = []

        def _add(k: str) -> None:
            if k and k != "record" and k not in keys:
                keys.append(k)

        for edge in edges:
            if edge.src_port != "record":
                _add(edge.src_port)
            else:
                src = self.nodes.get(edge.src_node)
                if src is not None:
                    if src.kind == "math":
                        for uk in self.available_input_keys(src.id, visited):
                            if uk not in ("elapsed_s", "node_elapsed_s", "step_elapsed_s"):
                                _add(uk)
                    for o in src.outputs:
                        _add(o)

        for tk in ("elapsed_s", "node_elapsed_s", "step_elapsed_s"):
            if tk not in keys:
                keys.append(tk)
        return keys

    def execution_plan(self, *, hybrid_live: bool = False) -> list[tuple[FlowGroup | None, list[list[FlowNode]]]]:
        """Legacy batch view. A parent can resume after a nested group."""
        result = []
        for block in self.compile_plan(hybrid_live=hybrid_live).blocks:
            for group, batch in block.batches():
                group = self.groups[group.id] if group else None
                if not result or result[-1][0] is not group:
                    result.append((group, []))
                result[-1][1].append(batch)
        return result

    def to_dict(self) -> dict[str, Any]:
        return {
            "format_version": FORMAT_VERSION,
            "name": self.name,
            "groups": [g.to_dict() for g in self.groups.values()],
            "nodes": [n.to_dict() for n in self.nodes.values()],
            "edges": [e.to_dict() for e in self.edges],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> FlowGraph:
        data = validate_workflow(data)
        g = cls(name=str(data.get("name") or "untitled"))
        for gd in data.get("groups") or []:
            g.add_group(FlowGroup.from_dict(gd))
        for nd in data.get("nodes") or []:
            g.add_node(FlowNode.from_dict(nd))
        for ed in data.get("edges") or []:
            e = FlowEdge.from_dict(ed)
            g.edges.append(e)
        return g

    def save_json(self, path: str | os.PathLike[str]) -> Path:
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        data = validate_workflow(self.to_dict())
        p.write_text(json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")
        return p

    @classmethod
    def load_json(cls, path: str | os.PathLike[str]) -> FlowGraph:
        return cls.from_dict(read_json(path))
