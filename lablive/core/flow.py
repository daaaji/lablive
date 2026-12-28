"""순수 Python 데이터플로우 노드 그래프 엔진 (Qt 비의존).

- 와이어에는 Row(1행 dict) 또는 Frame(배열 포함 dict)이 흐른다.
- 개별 포트(Z, freq_Hz 등)와 묶음 포트(record: LabVIEW Cluster 개념)를 모두 지원한다.
- 수식 연산기(eval_math_expr)는 안전한 AST 평가기로 임의 코드 실행을 차단한다.
"""
from __future__ import annotations

import ast
import csv
import hashlib
import json
import math
import operator
import os
import re
import threading
import time
from collections import Counter, deque
from dataclasses import asdict, dataclass, field, replace
from graphlib import CycleError, TopologicalSorter
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable

from .bus import bus_key
from .stability import StabilityMonitor, WhileLimitReached

if TYPE_CHECKING:
    from .bench import EstopRequest

_BIN_OPS: dict[type[ast.operator], Callable[[Any, Any], Any]] = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.Pow: operator.pow,
    ast.Mod: operator.mod,
}
_UNARY_OPS: dict[type[ast.unaryop], Callable[[Any], Any]] = {
    ast.UAdd: operator.pos,
    ast.USub: operator.neg,
    ast.Not: operator.not_,
}
_CMP_OPS: dict[type[ast.cmpop], Callable[[Any, Any], bool]] = {
    ast.Lt: operator.lt,
    ast.LtE: operator.le,
    ast.Gt: operator.gt,
    ast.GtE: operator.ge,
    ast.Eq: operator.eq,
    ast.NotEq: operator.ne,
}
_SAFE_FUNCS: dict[str, Callable[..., Any]] = {
    "sin": math.sin,
    "cos": math.cos,
    "tan": math.tan,
    "asin": math.asin,
    "acos": math.acos,
    "atan": math.atan,
    "radians": math.radians,
    "degrees": math.degrees,
    "log10": math.log10,
    "log": math.log,
    "exp": math.exp,
    "sqrt": math.sqrt,
    "abs": abs,
    "min": min,
    "max": max,
}
_SAFE_CONSTS: dict[str, float] = {
    "pi": math.pi,
    "e": math.e,
}


def eval_math_expr(expr: str, env: dict[str, Any]) -> float:
    """안전한 AST 수식 평가기 (단일 수식 → float)."""
    tree = ast.parse(expr.strip(), mode="eval")

    def _eval(node: ast.AST) -> Any:
        if isinstance(node, ast.Expression):
            return _eval(node.body)
        if isinstance(node, ast.Constant):
            if isinstance(node.value, (int, float, bool)):
                return float(node.value)
            raise ValueError(f"허용되지 않는 상수: {node.value!r}")
        if isinstance(node, ast.BoolOp):
            if isinstance(node.op, ast.And):
                return 1.0 if all(bool(_eval(v)) for v in node.values) else 0.0
            if isinstance(node.op, ast.Or):
                return 1.0 if any(bool(_eval(v)) for v in node.values) else 0.0
            raise ValueError(f"허용되지 않는 논리 연산: {type(node.op).__name__}")
        if isinstance(node, ast.Compare):
            left = _eval(node.left)
            for op_node, comp_node in zip(node.ops, node.comparators):
                fn = _CMP_OPS.get(type(op_node))
                if fn is None:
                    raise ValueError(f"허용되지 않는 비교 연산: {type(op_node).__name__}")
                right = _eval(comp_node)
                if not fn(left, right):
                    return 0.0
                left = right
            return 1.0
        if isinstance(node, ast.Name):
            if node.id in env:
                val = env[node.id]
                return float(val) if isinstance(val, (int, float, bool)) else val
            if node.id in _SAFE_CONSTS:
                return _SAFE_CONSTS[node.id]
            raise KeyError(f"알 수 없는 변수: {node.id}")
        if isinstance(node, ast.UnaryOp):
            op = _UNARY_OPS.get(type(node.op))
            if op is None:
                raise ValueError(f"허용되지 않는 단항 연산: {type(node.op).__name__}")
            return op(_eval(node.operand))
        if isinstance(node, ast.BinOp):
            op = _BIN_OPS.get(type(node.op))
            if op is None:
                raise ValueError(f"허용되지 않는 이항 연산: {type(node.op).__name__}")
            return op(_eval(node.left), _eval(node.right))
        if isinstance(node, ast.Call):
            if not isinstance(node.func, ast.Name) or node.func.id not in _SAFE_FUNCS:
                raise ValueError(f"허용되지 않는 함수 호출: {ast.dump(node.func)}")
            if node.keywords:
                raise ValueError("키워드 인자는 지원하지 않음")
            args = [_eval(a) for a in node.args]
            return float(_SAFE_FUNCS[node.func.id](*args))
        raise ValueError(f"허용되지 않는 수식 요소: {type(node).__name__}")

    result = _eval(tree)
    return float(result)


def eval_math_block(expr_block: str, env: dict[str, Any], default_out: str = "y") -> dict[str, float]:
    """단일 수식 또는 여러 줄 '이름 = 수식' 블록을 평가해 {출력명: 값} 반환."""
    local_env = dict(env)
    computed: dict[str, float] = {}
    lines = [ln.strip() for ln in (expr_block or "").splitlines() if ln.strip() and not ln.strip().startswith("#")]
    if not lines:
        return computed
    for line in lines:
        if "=" in line and not line.startswith("="):
            name, rhs = line.split("=", 1)
            key = name.strip()
            if not key.isidentifier():
                raise ValueError(f"유효하지 않은 출력 이름: {key!r}")
            val = eval_math_expr(rhs, local_env)
        else:
            key = default_out
            val = eval_math_expr(line, local_env)
        computed[key] = val
        local_env[key] = val
    return computed


@dataclass(frozen=True)
class PortSpec:
    """Static wire contract. Direction comes from the owning input/output map."""
    dtype: str = "any"
    unit: str = ""
    required: bool = False
    description: str = ""

    def __post_init__(self) -> None:
        if self.dtype not in ("any", "record", "number", "bool", "string"):
            raise ValueError(f"지원하지 않는 포트 자료형: {self.dtype}")
        if not isinstance(self.required, bool) or not isinstance(self.unit, str):
            raise ValueError("포트 required는 bool, unit은 문자열이어야 합니다.")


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
    loop_mode: str = "repeat"  # "repeat" | "while" | "for"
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
            "loop_mode": str(self.loop_mode or "repeat"),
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


def _dev_key_driver(dev_key: str) -> str:
    return dev_key.split("@", 1)[0]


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

    def snapshot(self) -> dict[str, Any]:
        return {
            "hybrid_live": self.hybrid_live,
            "free_live": [n.id for block in self.blocks if block.group is None
                          for _, batch in block.batches() for n in batch if n.id in self.live_ids],
            "blocks": [block.snapshot() for block in self.blocks],
            "wait_until": {n.id: dict(n.config.get("params") or {})
                           for block in self.blocks for _, batch in block.batches() for n in batch
                           if n.kind == "control" and n.config.get("mode") == "wait_until"},
            "requirements": {
                n.id: {
                    "role": n.config.get("required_role"), "mode": n.config.get("mode"),
                    "driver": n.config.get("driver"), "address": n.config.get("address"),
                    "depends_on": n.config.get("depends_on"),
                    "channel": (n.config.get("params") or {}).get("channel"),
                }
                for block in self.blocks for _, batch in block.batches() for n in batch
                if "required_role" in n.config or n.config.get("depends_on")
            },
        }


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
                        "depends_on": n.config.get("depends_on"),
                        "channel": (n.config.get("params") or {}).get("channel"),
                        "wait_until": n.config.get("params") if n.config.get("mode") == "wait_until" else None,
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
        errors = []
        dependencies = TopologicalSorter()
        connected = set()
        for e in self.edges:
            path = f"{e.src_node}.{e.src_port} → {e.dst_node}.{e.dst_port}"
            src, dst = self.nodes.get(e.src_node), self.nodes.get(e.dst_node)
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
            target = dst.input_specs.get(e.dst_port, PortSpec())
            if target.dtype != "any" and dtype != target.dtype:
                errors.append(f"{path}: 자료형 불일치 ({dtype} → {target.dtype})")
            if target.unit and out.unit != target.unit:
                errors.append(f"{path}: 단위 불일치 ({out.unit or '?'} → {target.unit})")
        for n in self.nodes.values():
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

    def dependency_errors(self, plan: ExecutionPlan) -> list[str]:
        """Check analysis prerequisites against the selected schedule without hardware."""
        errors = []
        earlier = set()
        for block in plan.blocks:
            for _, batch in block.batches():
                for node in batch:
                    cfg = node.config
                    if node.kind == "control" and cfg.get("mode") == "wait_until":
                        params = cfg.get("params") or {}
                        source_id = str(params.get("source_id") or "")
                        sensor = self.nodes.get(source_id)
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
                    analysis = self.nodes.get(dep) if isinstance(dep, str) else None
                    if not analysis or analysis.kind != "math":
                        errors.append(f"{node.id}: 선행 분석 노드 없음 ({dep})")
                        continue
                    sources = {e.src_node for e in self.incoming(dep)}
                    if len(sources) != 1 or not sources <= earlier:
                        errors.append(f"{node.id}: {dep} 분석 입력은 이전 스텝의 활성 측정 노드에서 받아야 합니다.")
                        continue
                    expr = str(analysis.config.get("expr") or "").strip()
                    try:
                        tree = ast.parse(expr)
                    except SyntaxError:
                        errors.append(f"{dep}: 분석 수식 문법 오류")
                        continue
                    known = set(self.available_input_keys(dep)) | set(_SAFE_FUNCS) | set(_SAFE_CONSTS)
                    if not tree.body:
                        errors.append(f"{dep}: 분석 수식 누락")
                    for line in tree.body:
                        for term in ast.walk(line):
                            if isinstance(term, ast.Name) and isinstance(term.ctx, ast.Load) and term.id not in known:
                                errors.append(f"{dep}: 분석 입력 누락 ({term.id})")
                        if isinstance(line, ast.Assign):
                            known.update(t.id for t in line.targets if isinstance(t, ast.Name))
                earlier.update(n.id for n in batch)
        return errors

    def compile_plan(self, mode_registry: Any = None, *, hybrid_live: bool = False) -> ExecutionPlan:
        parents = TopologicalSorter()
        for group in self.groups.values():
            if group.parent_group_id in self.groups:
                parents.add(group.id, group.parent_group_id)
        try:
            parents.prepare()
        except CycleError as exc:
            raise ValueError("그룹 순환 참조: " + " → ".join(exc.args[1])) from exc

        steps: dict[str | None, dict[int, list[FlowNode]]] = {}
        for node in sorted(self.nodes.values(), key=lambda n: n.id):
            if node.kind in ("source", "instrument", "control"):
                owner = node.group_id if node.group_id in self.groups else None
                steps.setdefault(owner, {}).setdefault(int(node.step_order), []).append(node)

        def build(g: FlowGroup, depth: int) -> PlanBlock:
            if depth > 12:
                raise ValueError(f"그룹 중첩 깊이 제한 초과: {g.title}")
            # Stable sort puts a parallel batch before children with the same order.
            entries: list[tuple[int, PlanBlock | list[FlowNode]]] = list(steps.get(g.id, {}).items())
            for child in self.child_groups(g.id):
                if not child.muted:
                    entries.append((int(child.order), build(child, depth + 1)))
            return PlanBlock(replace(g), [item for _, item in sorted(entries, key=lambda pair: pair[0])])

        blocks = [build(g, 0) for g in self.child_groups(None) if not g.muted]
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
        return ExecutionPlan(blocks, live_ids, hybrid_live)

    def describe_plan(self, mode_registry: Any = None, *, hybrid_live: bool = False,
                      driver_registry: Any = None) -> dict[str, Any]:
        try:
            plan = self.compile_plan(mode_registry, hybrid_live=hybrid_live)
        except ValueError as exc:
            return {"errors": [str(exc), *self.port_errors()], "lines": [], "warnings": [],
                    "execution_plan": None, "free_live": [], "free_oneshot": []}
        free_live: list[FlowNode] = []
        free_oneshot: list[FlowNode] = []
        free_live_keys: set[str] = set()
        group_keys: set[str] = set()
        lines: list[str] = []

        def _loop_label(g: FlowGroup) -> str:
            if g.loop_kind == "for":
                return f"For {g.for_var}=[{g.for_values}]"
            if g.loop_kind == "while":
                return f"While ({g.while_expr}) max={g.iteration_limit}"
            return f"Repeat {g.iteration_limit}x"

        def render(block: PlanBlock, depth: int) -> None:
            pad = "  " * depth
            g = block.group
            if g:
                lines.append(f"{pad}그룹 #{g.order} {g.title} — {_loop_label(g)}")
            else:
                lines.append("[자유 노드]")
            for item in block.items:
                if isinstance(item, PlanBlock):
                    render(item, depth + 1)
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
                    if n.config.get("depends_on"):
                        tag += f" · {n.config['depends_on']} 분석 후"
                    if n.kind == "control" and n.config.get("mode") == "wait_until":
                        p = n.config.get("params") or {}
                        tag = (f"{p.get('source_id')}.{p.get('field')} · {p.get('target', 0)} ± {p.get('tolerance', 0.1)}"
                               f" · {p.get('stable_s', 1)}s 유지 / {p.get('timeout_s', 30)}s 제한")
                    labels.append(f"{kind}{n.title} ({tag})")
                parallel = " 병렬" if len(item) > 1 else ""
                lines.append(f"{pad}  ├─ [#{item[0].step_order}{parallel}] " + ", ".join(labels))

        for block in plan.blocks:
            render(block, 0)
        for g in self.groups.values():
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
            "errors": self.port_errors() + self.dependency_errors(plan),
            "lines": lines,
        }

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
            "name": self.name,
            "groups": [g.to_dict() for g in self.groups.values()],
            "nodes": [n.to_dict() for n in self.nodes.values()],
            "edges": [e.to_dict() for e in self.edges],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> FlowGraph:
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
        p.write_text(json.dumps(self.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
        return p

    @classmethod
    def load_json(cls, path: str | os.PathLike[str]) -> FlowGraph:
        return cls.from_dict(json.loads(Path(path).read_text(encoding="utf-8")))


class FlowEngine:
    """FlowGraph에 따라 Row/Frame을 연산·시각화·저장 노드로 실시간 전달."""

    def __init__(
        self,
        graph: FlowGraph,
        plot_callback: Callable[[str, dict[str, Any]], None] | None = None,
        error_callback: Callable[[str, str], None] | None = None,
    ):
        self.graph = graph
        self.plot_callback = plot_callback
        self.error_callback = error_callback
        self.sink_buffers: dict[str, list[dict[str, Any]]] = {}
        self._ma_windows: dict[tuple[str, str], deque[float]] = {}
        self._run_t0: float | None = None
        self._node_t0: dict[str, float] = {}
        self._node_join_elapsed: dict[str, float] = {}
        self._latest_vars: dict[str, float] = {}
        self.completed_analysis: set[str] = set()
        self.failed_analysis: set[str] = set()

    def start_run_clock(self) -> None:
        self.completed_analysis.clear()
        self.failed_analysis.clear()
        self._run_t0 = time.monotonic()
        self._node_t0.clear()
        self._node_join_elapsed.clear()
        self._latest_vars.clear()

    def mark_node_start(self, node_id: str, reset_join: bool = False) -> None:
        now = time.monotonic()
        if self._run_t0 is None:
            self._run_t0 = now
        if reset_join or node_id not in self._node_join_elapsed:
            self._node_join_elapsed[node_id] = round(max(0.0, now - self._run_t0), 6)
        self._node_t0[node_id] = now

    def clear_buffers(self) -> None:
        self.completed_analysis.clear()
        self.failed_analysis.clear()
        self.sink_buffers.clear()
        self._ma_windows.clear()
        self._run_t0 = None
        self._node_t0.clear()
        self._node_join_elapsed.clear()
        self._latest_vars.clear()

    def push_source(self, source_node_id: str, payload: dict[str, Any]) -> None:
        if source_node_id not in self.graph.nodes:
            return
        now = time.monotonic()
        if self._run_t0 is None:
            self._run_t0 = now
        elapsed = round(max(0.0, now - self._run_t0), 6)
        if source_node_id not in self._node_join_elapsed:
            self._node_join_elapsed[source_node_id] = elapsed
        if source_node_id not in self._node_t0:
            self._node_t0[source_node_id] = now
        joined_at = self._node_join_elapsed[source_node_id]
        data = dict(payload)
        data.setdefault("elapsed_s", elapsed)
        data.setdefault("joined_at_s", joined_at)
        data.setdefault("node_elapsed_s", round(max(0.0, elapsed - joined_at), 6))
        data.setdefault("step_elapsed_s", round(max(0.0, now - self._node_t0[source_node_id]), 6))
        for k, v in data.items():
            if not k.startswith("_") and isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(float(v)):
                self._latest_vars[k] = float(v)
        self._fan_out(source_node_id, data, depth=0)

    def _fan_out(self, node_id: str, data: dict[str, Any], depth: int) -> None:
        if depth > 16:
            return
        by_dst: dict[str, list[FlowEdge]] = {}
        for edge in self.graph.outgoing(node_id):
            by_dst.setdefault(edge.dst_node, []).append(edge)

        for dst_id, edges_to_dst in by_dst.items():
            dst = self.graph.nodes.get(dst_id)
            if dst is None:
                continue
            if any(e.src_port == "record" for e in edges_to_dst):
                forwarded = dict(data)
            else:
                ports: list[str] = []
                for e in edges_to_dst:
                    if e.src_port in data and e.src_port not in ports:
                        ports.append(e.src_port)
                if not ports:
                    continue
                forwarded = {p: data[p] for p in ports}
                for tk in ("elapsed_s", "joined_at_s", "node_elapsed_s", "step_elapsed_s", "_conditions"):
                    if tk in data:
                        forwarded[tk] = data[tk]
                if len(ports) == 1:
                    forwarded["_port_value"] = data[ports[0]]
                    forwarded["_port_name"] = ports[0]
            self._process_node(dst, forwarded, depth + 1)

    def _process_node(self, node: FlowNode, data: dict[str, Any], depth: int) -> None:
        if node.kind == "math":
            self.completed_analysis.discard(node.id)
            expr = str(node.config.get("expr") or "")
            out_name = str(node.config.get("out_name") or "y")
            win = max(1, int(node.config.get("window") or 1))
            merged = dict(data)
            try:
                computed = eval_math_block(expr, merged, default_out=out_name)
                for k, v in computed.items():
                    if win > 1 and math.isfinite(v):
                        q = self._ma_windows.setdefault((node.id, k), deque(maxlen=win))
                        q.append(v)
                        v = sum(q) / len(q)
                    merged[k] = v
            except Exception as e:  # noqa: BLE001
                self.failed_analysis.add(node.id)
                if self.error_callback:
                    self.error_callback(node.id, str(e))
                return
            if not computed or not all(math.isfinite(v) for v in computed.values()):
                self.failed_analysis.add(node.id)
            elif node.id not in self.failed_analysis:
                self.completed_analysis.add(node.id)
            self._fan_out(node.id, merged, depth)
        elif node.kind == "plot":
            if self.plot_callback is not None:
                self.plot_callback(node.id, data)
        elif node.kind == "sink":
            clean = {k: v for k, v in data.items() if not k.startswith("_")}
            self.sink_buffers.setdefault(node.id, []).append(clean)

    def export_sink_csv(self, sink_node_id: str, out_path: str | os.PathLike[str]) -> Path:
        rows = self.sink_buffers.get(sink_node_id) or []
        p = Path(out_path)
        p.parent.mkdir(parents=True, exist_ok=True)
        cols: list[str] = []
        seen: set[str] = set()
        for r in rows:
            for k in r:
                if k not in seen:
                    seen.add(k)
                    cols.append(k)
        with open(p, "w", newline="", encoding="utf-8-sig") as fh:
            w = csv.writer(fh)
            w.writerow(cols)
            for r in rows:
                w.writerow([r.get(c, "") for c in cols])
        return p

    def export_sink_xlsx(self, sink_node_id: str, out_path: str | os.PathLike[str]) -> Path:
        import openpyxl

        rows = self.sink_buffers.get(sink_node_id) or []
        p = Path(out_path)
        p.parent.mkdir(parents=True, exist_ok=True)
        cols: list[str] = []
        seen: set[str] = set()
        for r in rows:
            for k in r:
                if k not in seen:
                    seen.add(k)
                    cols.append(k)
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Data"
        ws.append(cols)
        for r in rows:
            ws.append([r.get(c, "") for c in cols])
        wb.save(str(p))
        return p


def default_cf_flow() -> FlowGraph:
    """기본 프리셋: Hioki 3532-50 C-f 스윕 → 복소 임피던스 연산기 → 2D 플롯 + Numeric + Origin Sink."""
    g = FlowGraph("Hioki 3532-50 C-f Studio")
    g.add_node(
        FlowNode(
            id="src_cf",
            kind="source",
            title="Hioki 3532-50 (cf_sweep)",
            x=40,
            y=160,
            config={
                "recipe": "cf_sweep",
                "topic": "cf",
                "params": {
                    "f_start": 100.0,
                    "f_stop": 1e6,
                    "points": 30,
                    "log_scale": True,
                    "step_hz": 0.0,
                    "freq_segments": "",
                    "level_mode": "V",
                    "level_v": 0.5,
                    "level_i": 0.01,
                    "speed": "NORMAL",
                    "items": "Z,PHASE,CP,D,RS,X",
                },
            },
            outputs=["record", "freq_Hz", "Z", "phase_deg", "Cp", "D", "Rs", "X"],
        )
    )
    g.add_node(
        FlowNode(
            id="math_z",
            kind="math",
            title="Impedance 연산기",
            x=320,
            y=160,
            config={
                "expr": "ReZ = Z * cos(radians(phase_deg))\nImZ = -Z * sin(radians(phase_deg))",
                "out_name": "ReZ",
                "window": 1,
            },
            inputs=["in"],
            outputs=["record", "ReZ", "ImZ"],
        )
    )
    g.add_node(
        FlowNode(
            id="plot_z",
            kind="plot",
            title="2D Plot: |Z| vs f",
            x=610,
            y=40,
            config={"mode": "2d", "x_key": "freq_Hz", "y_key": "Z", "log_x": True, "log_y": True},
            inputs=["in"],
        )
    )
    g.add_node(
        FlowNode(
            id="plot_cp",
            kind="plot",
            title="2D Plot: Cp vs f",
            x=610,
            y=190,
            config={"mode": "2d", "x_key": "freq_Hz", "y_key": "Cp", "log_x": True, "log_y": False},
            inputs=["in"],
        )
    )
    g.add_node(
        FlowNode(
            id="num_live",
            kind="plot",
            title="Numeric 현재값",
            x=610,
            y=340,
            config={"mode": "numeric", "x_key": "freq_Hz", "y_key": "Z"},
            inputs=["in"],
        )
    )
    g.add_node(
        FlowNode(
            id="sink_origin",
            kind="sink",
            title="Origin 내보내기 버퍼",
            x=610,
            y=460,
            inputs=["in"],
        )
    )
    g.add_edge("src_cf", "record", "math_z", "in")
    g.add_edge("math_z", "record", "plot_z", "in")
    g.add_edge("math_z", "record", "plot_cp", "in")
    g.add_edge("math_z", "record", "num_live", "in")
    g.add_edge("math_z", "record", "sink_origin", "in")
    return g


def default_iv_flow() -> FlowGraph:
    """기본 프리셋: SMU I-V 스윕 → 전력 연산기 → 2D 플롯 + Origin Sink."""
    g = FlowGraph("SMU I-V Studio")
    g.add_node(
        FlowNode(
            id="src_iv",
            kind="source",
            title="SMU I-V (smu_iv)",
            x=40,
            y=150,
            config={
                "recipe": "smu_iv",
                "topic": "iv",
                "params": {"i_start": 1e-4, "i_stop": 0.02, "points": 12, "compliance_v": 12.0, "dwell_s": 0.05},
            },
            outputs=["record", "set_I_A", "meas_V", "meas_I_A", "I_pd_A"],
            output_specs={
                "set_I_A": PortSpec("number", "A", description="설정 전류"),
                "meas_V": PortSpec("number", "V", description="측정 전압"),
                "meas_I_A": PortSpec("number", "A", description="측정 전류"),
                "I_pd_A": PortSpec("number", "A", description="광전류"),
            },
        )
    )
    g.add_node(
        FlowNode(
            id="math_p",
            kind="math",
            title="전력 연산기 (P=V·I)",
            x=320,
            y=150,
            config={"expr": "P_W = meas_V * meas_I_A", "out_name": "P_W", "window": 1},
            inputs=["in"],
            outputs=["record", "P_W"],
        )
    )
    g.add_node(
        FlowNode(
            id="plot_iv",
            kind="plot",
            title="2D Plot: V vs I",
            x=610,
            y=60,
            config={"mode": "2d", "x_key": "set_I_A", "y_key": "meas_V", "log_x": False, "log_y": False},
            inputs=["in"],
        )
    )
    g.add_node(
        FlowNode(
            id="plot_p",
            kind="plot",
            title="2D Plot: P_W vs I",
            x=610,
            y=220,
            config={"mode": "2d", "x_key": "set_I_A", "y_key": "P_W", "log_x": False, "log_y": False},
            inputs=["in"],
        )
    )
    g.add_node(
        FlowNode(
            id="sink_origin",
            kind="sink",
            title="Origin 내보내기 버퍼",
            x=610,
            y=370,
            inputs=["in"],
        )
    )
    g.add_edge("src_iv", "record", "math_p", "in")
    g.add_edge("math_p", "record", "plot_iv", "in")
    g.add_edge("math_p", "record", "plot_p", "in")
    g.add_edge("math_p", "record", "sink_origin", "in")
    return g


def preset_bias_cf_flow() -> FlowGraph:
    """프리셋: 2400 DC Bias (9268 Hold) → 안정화 대기 → 3532-50 C-f Sweep."""
    g = FlowGraph("2400 DC Bias (9268) + 3532-50 C-f")
    g.add_group(
        FlowGroup(
            id="grp_bias_cf",
            title="Bias + C-f 측정",
            x=20,
            y=20,
            w=290,
            h=540,
            order=1,
            repeat=1,
            settle_s=0.0,
        )
    )
    g.add_node(
        FlowNode(
            id="inst_2400",
            kind="instrument",
            title="Keithley 2400",
            x=50,
            y=60,
            step_order=1,
            group_id="grp_bias_cf",
            config={
                "driver": "keithley2400",
                "mode": "dc_bias_hold",
                "params": {"voltage_v": 2.0, "ilim_a": 0.005, "settle_s": 0.5},
            },
            outputs=["record", "set_V", "meas_V", "meas_I_A", "trip"],
        )
    )
    g.add_node(
        FlowNode(
            id="ctrl_wait",
            kind="control",
            title="안정화 대기",
            x=50,
            y=240,
            step_order=2,
            group_id="grp_bias_cf",
            config={
                "driver": "control",
                "mode": "wait_delay",
                "params": {"seconds": 1.0, "label": "Bias 안정화"},
            },
            outputs=["record", "waited_s"],
        )
    )
    g.add_node(
        FlowNode(
            id="inst_3532",
            kind="instrument",
            title="Hioki 3532-50",
            x=50,
            y=370,
            step_order=3,
            group_id="grp_bias_cf",
            config={
                "driver": "hioki3532",
                "mode": "cf_sweep",
                "params": {
                    "f_start": 100.0,
                    "f_stop": 1e6,
                    "points": 25,
                    "log_scale": True,
                    "step_hz": 0.0,
                    "freq_segments": "",
                    "level_mode": "V",
                    "level_v": 0.5,
                    "level_i": 0.01,
                    "speed": "NORMAL",
                    "items": "Z,PHASE,CP,D,RS,X",
                    "settle_s": 0.05,
                },
            },
            outputs=["record", "freq_Hz", "Z", "phase_deg", "Cp", "D", "Rs", "X"],
        )
    )
    g.add_node(
        FlowNode(
            id="math_z",
            kind="math",
            title="Impedance 연산기",
            x=370,
            y=260,
            config={
                "expr": "ReZ = Z * cos(radians(phase_deg))\nImZ = -Z * sin(radians(phase_deg))",
                "out_name": "ReZ",
                "window": 1,
            },
            inputs=["in"],
            outputs=["record", "ReZ", "ImZ"],
        )
    )
    g.add_node(
        FlowNode(
            id="plot_z",
            kind="plot",
            title="2D Plot: |Z| vs f",
            x=660,
            y=40,
            config={"mode": "2d", "x_key": "freq_Hz", "y_key": "Z", "log_x": True, "log_y": True},
            inputs=["in"],
        )
    )
    g.add_node(
        FlowNode(
            id="plot_cp",
            kind="plot",
            title="2D Plot: Cp vs f",
            x=660,
            y=190,
            config={"mode": "2d", "x_key": "freq_Hz", "y_key": "Cp", "log_x": True, "log_y": False},
            inputs=["in"],
        )
    )
    g.add_node(
        FlowNode(
            id="num_live",
            kind="plot",
            title="Numeric 현재값",
            x=660,
            y=340,
            config={"mode": "numeric", "x_key": "freq_Hz", "y_key": "Cp"},
            inputs=["in"],
        )
    )
    g.add_node(
        FlowNode(
            id="sink_origin",
            kind="sink",
            title="Origin 내보내기 버퍼",
            x=660,
            y=460,
            inputs=["in"],
        )
    )
    g.add_edge("inst_3532", "record", "math_z", "in")
    g.add_edge("math_z", "record", "plot_z", "in")
    g.add_edge("math_z", "record", "plot_cp", "in")
    g.add_edge("math_z", "record", "num_live", "in")
    g.add_edge("math_z", "record", "sink_origin", "in")
    return g


def preset_segment_sweep_flow() -> FlowGraph:
    """프리셋: Keithley 2400 Voltage Segment Sweep (히스테리시스)."""
    g = FlowGraph("2400 Voltage Segment Sweep")
    g.add_node(
        FlowNode(
            id="inst_2400_seg",
            kind="instrument",
            title="Keithley 2400",
            x=40,
            y=140,
            step_order=1,
            config={
                "driver": "keithley2400",
                "mode": "voltage_segment_sweep",
                "params": {
                    "segments": "0->2:0.5, 2->-2:0.5, -2->0:0.5",
                    "ilim_a": 0.01,
                    "dwell_s": 0.05,
                    "nplc": 1.0,
                    "stop_on_trip": False,
                },
            },
            outputs=["record", "step", "seg_idx", "set_V", "meas_V", "meas_I_A", "trip"],
        )
    )
    g.add_node(
        FlowNode(
            id="plot_iv",
            kind="plot",
            title="2D Plot: I vs V",
            x=380,
            y=60,
            config={"mode": "2d", "x_key": "set_V", "y_key": "meas_I_A", "log_x": False, "log_y": False},
            inputs=["in"],
        )
    )
    g.add_node(
        FlowNode(
            id="plot_seg",
            kind="plot",
            title="2D Plot: V vs Step",
            x=380,
            y=220,
            config={"mode": "2d", "x_key": "step", "y_key": "set_V", "log_x": False, "log_y": False},
            inputs=["in"],
        )
    )
    g.add_node(
        FlowNode(
            id="sink_origin",
            kind="sink",
            title="Origin 내보내기 버퍼",
            x=380,
            y=370,
            inputs=["in"],
        )
    )
    g.add_edge("inst_2400_seg", "record", "plot_iv", "in")
    g.add_edge("inst_2400_seg", "record", "plot_seg", "in")
    g.add_edge("inst_2400_seg", "record", "sink_origin", "in")
    return g


def preset_cf_instrument_flow() -> FlowGraph:
    """프리셋: Hioki 3532-50 단독 C-f Sweep (장비 중심)."""
    g = FlowGraph("3532-50 C-f Sweep")
    g.add_node(
        FlowNode(
            id="inst_3532",
            kind="instrument",
            title="Hioki 3532-50",
            x=40,
            y=150,
            step_order=1,
            config={
                "driver": "hioki3532",
                "mode": "cf_sweep",
                "params": {
                    "f_start": 100.0,
                    "f_stop": 1e6,
                    "points": 30,
                    "log_scale": True,
                    "level_v": 0.5,
                    "speed": "NORMAL",
                    "items": "Z,PHASE,CP,D,RS,X",
                    "settle_s": 0.05,
                },
            },
            outputs=["record", "freq_Hz", "Z", "phase_deg", "Cp", "D", "Rs", "X"],
        )
    )
    g.add_node(
        FlowNode(
            id="math_z",
            kind="math",
            title="Impedance 연산기",
            x=340,
            y=150,
            config={
                "expr": "ReZ = Z * cos(radians(phase_deg))\nImZ = -Z * sin(radians(phase_deg))",
                "out_name": "ReZ",
                "window": 1,
            },
            inputs=["in"],
            outputs=["record", "ReZ", "ImZ"],
        )
    )
    g.add_node(
        FlowNode(
            id="plot_z",
            kind="plot",
            title="2D Plot: |Z| vs f",
            x=640,
            y=40,
            config={"mode": "2d", "x_key": "freq_Hz", "y_key": "Z", "log_x": True, "log_y": True},
            inputs=["in"],
        )
    )
    g.add_node(
        FlowNode(
            id="plot_cp",
            kind="plot",
            title="2D Plot: Cp vs f",
            x=640,
            y=190,
            config={"mode": "2d", "x_key": "freq_Hz", "y_key": "Cp", "log_x": True, "log_y": False},
            inputs=["in"],
        )
    )
    g.add_node(
        FlowNode(
            id="num_live",
            kind="plot",
            title="Numeric 현재값",
            x=640,
            y=340,
            config={"mode": "numeric", "x_key": "freq_Hz", "y_key": "Z"},
            inputs=["in"],
        )
    )
    g.add_node(
        FlowNode(
            id="sink_origin",
            kind="sink",
            title="Origin 내보내기 버퍼",
            x=640,
            y=460,
            inputs=["in"],
        )
    )
    g.add_edge("inst_3532", "record", "math_z", "in")
    g.add_edge("math_z", "record", "plot_z", "in")
    g.add_edge("math_z", "record", "plot_cp", "in")
    g.add_edge("math_z", "record", "num_live", "in")
    g.add_edge("math_z", "record", "sink_origin", "in")
    return g


def preset_iv_instrument_flow() -> FlowGraph:
    """프리셋: Keithley 2400 I-V Sweep + 전력 연산 (장비 중심)."""
    g = FlowGraph("SMU I-V + 전력 연산")
    g.add_node(
        FlowNode(
            id="inst_2400_iv",
            kind="instrument",
            title="Keithley 2400",
            x=40,
            y=150,
            step_order=1,
            config={
                "driver": "keithley2400",
                "mode": "iv_sweep",
                "params": {"i_start": 1e-4, "i_stop": 0.02, "points": 12, "compliance_v": 12.0, "dwell_s": 0.05},
            },
            outputs=["record", "set_I_A", "meas_V", "meas_I_A", "trip"],
        )
    )
    g.add_node(
        FlowNode(
            id="math_p",
            kind="math",
            title="전력 연산기 (P=V·I)",
            x=340,
            y=150,
            config={"expr": "P_W = meas_V * meas_I_A", "out_name": "P_W", "window": 1},
            inputs=["in"],
            outputs=["record", "P_W"],
        )
    )
    g.add_node(
        FlowNode(
            id="plot_iv",
            kind="plot",
            title="2D Plot: V vs I",
            x=640,
            y=60,
            config={"mode": "2d", "x_key": "set_I_A", "y_key": "meas_V", "log_x": False, "log_y": False},
            inputs=["in"],
        )
    )
    g.add_node(
        FlowNode(
            id="plot_p",
            kind="plot",
            title="2D Plot: P_W vs I",
            x=640,
            y=220,
            config={"mode": "2d", "x_key": "set_I_A", "y_key": "P_W", "log_x": False, "log_y": False},
            inputs=["in"],
        )
    )
    g.add_node(
        FlowNode(
            id="sink_origin",
            kind="sink",
            title="Origin 내보내기 버퍼",
            x=640,
            y=370,
            inputs=["in"],
        )
    )
    g.add_edge("inst_2400_iv", "record", "math_p", "in")
    g.add_edge("math_p", "record", "plot_iv", "in")
    g.add_edge("math_p", "record", "plot_p", "in")
    g.add_edge("math_p", "record", "sink_origin", "in")
    return g


def preset_spectral_responsivity_flow() -> FlowGraph:
    """프리셋: 광 파장/광자 주파수 의존 응답도 (Chromex 250is + 2400 + 1936-R)."""
    g = FlowGraph("광 파장/f 의존 응답도 (Chromex + 2400 + 1936-R)")
    g.add_node(
        FlowNode(
            id="inst_2400_bias",
            kind="instrument",
            title="Keithley 2400",
            x=40,
            y=40,
            step_order=1,
            config={
                "driver": "keithley2400",
                "mode": "dc_bias_hold",
                "params": {"voltage_v": 0.0, "ilim_a": 0.01, "settle_s": 0.1},
            },
            outputs=["record", "set_V", "meas_V", "meas_I_A", "trip"],
        )
    )
    g.add_node(
        FlowNode(
            id="inst_1936_pm",
            kind="instrument",
            title="Newport 1936-R",
            x=40,
            y=210,
            step_order=2,
            config={
                "driver": "newport1936",
                "mode": "live_monitor",
                "params": {"units": "W", "lambda_nm": 550},
            },
            outputs=["record", "reading", "power_W", "I_pd_A", "lambda_nm", "range_idx"],
        )
    )
    g.add_node(
        FlowNode(
            id="inst_chromex_wl",
            kind="instrument",
            title="NEO Chromex 250is",
            x=40,
            y=380,
            step_order=3,
            config={
                "driver": "chromex250is",
                "mode": "wavelength_sweep",
                "params": {
                    "wl_start_nm": 400.0,
                    "wl_stop_nm": 800.0,
                    "wl_step_nm": 20.0,
                    "grating": 0,
                    "entrance_slit_um": -1,
                    "exit_slit_um": -1,
                    "settle_s": 0.1,
                },
            },
            outputs=["record", "wavelength_nm", "photon_freq_THz", "photon_energy_eV", "grating", "entrance_slit_um", "exit_slit_um"],
        )
    )
    g.add_node(
        FlowNode(
            id="math_resp",
            kind="math",
            title="광응답도 연산기",
            x=360,
            y=260,
            config={
                "expr": "photon_freq_THz = 299792.458 / wavelength_nm\nphoton_energy_eV = 1239.841984 / wavelength_nm",
                "out_name": "photon_freq_THz",
                "window": 1,
            },
            inputs=["in"],
            outputs=["record", "photon_freq_THz", "photon_energy_eV"],
        )
    )
    g.add_node(
        FlowNode(
            id="plot_f",
            kind="plot",
            title="2D Plot: E(eV) vs f(THz)",
            x=660,
            y=120,
            config={"mode": "2d", "x_key": "photon_freq_THz", "y_key": "photon_energy_eV", "log_x": False, "log_y": False},
            inputs=["in"],
        )
    )
    g.add_node(
        FlowNode(
            id="sink_origin",
            kind="sink",
            title="Origin 내보내기 버퍼",
            x=660,
            y=320,
            inputs=["in"],
        )
    )
    g.add_edge("inst_chromex_wl", "record", "math_resp", "in")
    g.add_edge("math_resp", "record", "plot_f", "in")
    g.add_edge("math_resp", "record", "sink_origin", "in")
    return g


def offline_iv_flow() -> FlowGraph:
    """An unbound design. Mode names identify required operations, not a driver."""
    graph = FlowGraph("예비 I-V → 전압 분석 → Sweep")
    graph.add_group(FlowGroup("measure", "측정", x=20, y=20, w=880, h=400))
    graph.add_node(FlowNode(
        "iv", "instrument", "예비 I-V", 45, 80, group_id="measure",
        config={"required_role": "source_meter", "mode": "iv_sweep",
                "params": {"i_start": 0.0001, "i_stop": 0.001, "points": 4,
                           "compliance_v": 5.0, "dwell_s": 0.05}},
        outputs=["record", "meas_V"], output_specs={"meas_V": PortSpec("number", "V")},
    ))
    graph.add_node(FlowNode(
        "analysis", "math", "측정 전압 절댓값", 340, 80, group_id="measure",
        config={"expr": "abs_V = abs(meas_V)"}, inputs=["in"], outputs=["record", "abs_V"],
        input_specs={"in": PortSpec("number", "V", True)}, output_specs={"abs_V": PortSpec("number", "V")},
    ))
    graph.add_node(FlowNode(
        "sweep", "instrument", "전압 Sweep", 630, 80, step_order=2, group_id="measure",
        config={"required_role": "source_meter", "mode": "voltage_segment_sweep", "depends_on": "analysis",
                "params": {"segments": "0->1:0.25", "ilim_a": 0.001, "dwell_s": 0.05}},
        outputs=["record", "meas_I_A"], output_specs={"meas_I_A": PortSpec("number", "A")},
    ))
    graph.add_edge("iv", "meas_V", "analysis", "in")
    return graph


_BUILTIN_PRESETS: dict[str, Callable[[], FlowGraph]] = {
    "오프라인 · 예비 I-V → 분석 → Sweep": offline_iv_flow,
    "3532-50 C-f Sweep": preset_cf_instrument_flow,
    "2400 DC Bias (9268) + 3532-50 C-f": preset_bias_cf_flow,
    "2400 Voltage Segment Sweep": preset_segment_sweep_flow,
    "SMU I-V + 전력 연산": preset_iv_instrument_flow,
    "광 파장/f 의존 응답도 (Chromex + 2400 + 1936-R)": preset_spectral_responsivity_flow,
}


class PresetLibrary:
    """내장 + 사용자(<home>/presets/*.json) 전체 워크플로우 프리셋 라이브러리."""

    @staticmethod
    def list_presets(presets_dir: str | os.PathLike[str] | None = None) -> list[dict[str, Any]]:
        out = [{"name": name, "builtin": True, "path": ""} for name in _BUILTIN_PRESETS]
        if presets_dir:
            p = Path(presets_dir)
            if p.is_dir():
                for fp in sorted(p.glob("*.json")):
                    out.append({"name": fp.stem, "builtin": False, "path": str(fp)})
        return out

    @staticmethod
    def load_preset(name: str, presets_dir: str | os.PathLike[str] | None = None) -> FlowGraph:
        if name in _BUILTIN_PRESETS:
            return _BUILTIN_PRESETS[name]()
        if presets_dir:
            fp = Path(presets_dir) / f"{name}.json"
            if fp.is_file():
                return FlowGraph.load_json(fp)
        raise KeyError(f"프리셋을 찾지 못함: {name}")

    @staticmethod
    def save_preset(name: str, graph: FlowGraph, presets_dir: str | os.PathLike[str]) -> Path:
        safe = re.sub(r'[<>:"/\\|?*]', "_", name.strip())
        if not safe:
            raise ValueError("프리셋 이름이 비어 있음")
        graph.name = name.strip()
        return graph.save_json(Path(presets_dir) / f"{safe}.json")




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


class WorkflowExecutor:
    """하이브리드 실행(자유 상시 노드 + 중첩 조건/루프 그룹) + 버스 충돌 방어 + 실시간 파라미터 반영."""

    def __init__(
        self,
        graph: FlowGraph,
        engine: FlowEngine,
        driver_registry: Any,
        mode_registry: Any,
        store: Any,
        limits: Any,
        bench_path: str | os.PathLike[str],
        log: Callable[[str], None] = print,
        status_callback: Callable[[str, str], None] | None = None,
        output_callback: Callable[[str, bool | None], None] | None = None,
    ):
        self.graph = graph
        self.engine = engine
        self.drv_reg = driver_registry
        self.mode_reg = mode_registry
        self.store = store
        self.limits = limits
        self.bench_path = bench_path
        self.log = log
        self.status_callback = status_callback
        self.output_callback = output_callback
        self._dev_lock = threading.Lock()
        self._active_devices: dict[str, Any] = {}
        self._active_bus_manager: Any = None
        self._active_abort_event: threading.Event | None = None
        self._estop_active: bool = False
        self._has_completed_run = False
        self._manual_control_ready: bool = False
        self._shutdown_lock = threading.Lock()
        self._shutdown_results_by_alias: dict[str, tuple[str, str, str]] = {}
        self._output_state: dict[str, bool] = {}
        self._hold_nodes: dict[str, tuple[str, Any, dict[str, Any], dict[str, Any]]] = {}
        self._free_live_nodes: dict[str, tuple[str, Any, dict[str, Any], dict[str, Any]]] = {}
        self._paused_drivers: Counter[str] = Counter()

    def latch_emergency_stop(self) -> EstopRequest:
        """현재 실행 중인 버스 워커에 즉시 ESTOP 래치를 적용하고 수동 토글 ON과 실행 루프를 중단한다."""
        from .bench import EstopRequest

        with self._dev_lock:
            bm = self._active_bus_manager
            if bm is not None or not self._has_completed_run:
                self._estop_active = True
                self._manual_control_ready = False
            results = self._shutdown_results_by_alias
            owned = {dev.address.strip().upper() for dev in self._active_devices.values()}
            evt = self._active_abort_event
        if evt is not None:
            evt.set()
        if bm is not None:
            bm.emergency_cancel_all(latch=True)
            owned.update(bm.reserved_addresses())
        return EstopRequest(
            owned, lambda: self._shutdown_active_devices("estop", expected=results),
            bm.pending_opens() if bm is not None else (),
        )

    def _shutdown_active_devices(
        self, reason: str, close_after: bool = False,
        expected: dict[str, tuple[str, str, str]] | None = None,
    ) -> list[tuple[str, str, str]]:
        from .driver import shutdown_devices_by_bus

        with self._shutdown_lock:
            # Each execution owns a distinct result map. A delayed request can
            # read its completed results but must never stop the next execution.
            with self._dev_lock:
                if expected is not None and expected is not self._shutdown_results_by_alias:
                    return list(expected.values())
                self._manual_control_ready = False
                bm = self._active_bus_manager
            if bm is not None:
                bm.emergency_cancel_all(latch=True)
            while True:
                with self._dev_lock:
                    pending = [
                        (alias, dev)
                        for alias, dev in self._active_devices.items()
                        if alias not in self._shutdown_results_by_alias
                    ]
                if not pending:
                    break
                for alias, drv_name, addr, status in shutdown_devices_by_bus(pending, reason=reason, log=self.log):
                    self._shutdown_results_by_alias[alias] = (drv_name, addr, status)
                if not close_after:
                    break
            if close_after:
                with self._dev_lock:
                    devs_to_close = list(self._active_devices.values())
                    bm_to_close = self._active_bus_manager
                    self._active_devices.clear()
                    self._active_bus_manager = None
                    self._has_completed_run = True
                    self._active_abort_event = None
                    self._manual_control_ready = False
                    self._output_state.clear()
                    self._hold_nodes.clear()
                    self._free_live_nodes.clear()
                    self._paused_drivers.clear()
                for d in devs_to_close:
                    try:
                        d.close()
                    except Exception:  # noqa: BLE001
                        pass
                if bm_to_close is not None:
                    bm_to_close.close_all()
                with self._dev_lock:
                    self._estop_active = False
            return list(self._shutdown_results_by_alias.values())

    def emergency_stop(self) -> list[tuple[str, str, str]]:
        """실행 중인 워크플로우의 활성 버스·장비 경로로 버스별 병렬 ESTOP safe_off를 수행한다."""
        return self.latch_emergency_stop().shutdown()

    def _set_status(self, node_id: str, text: str) -> None:
        if self.status_callback is not None:
            self.status_callback(node_id, text)

    def _notify_output(self, driver_name: str, is_on: bool | None) -> None:
        if self.output_callback is not None:
            self.output_callback(driver_name, is_on)

    def update_node_params(self, node_id: str, new_params: dict[str, Any]) -> tuple[bool, str]:
        """실행 중인 Hold/라이브 노드의 파라미터를 중단 없이 즉시 반영한다."""
        from .safety import SafetyGate

        with self._dev_lock:
            entry = self._hold_nodes.get(node_id) or self._free_live_nodes.get(node_id)
            if entry is None:
                return False, "실행 중인 라이브 노드가 아닙니다"
            dev_key, mode, _old_params, meta = entry
            dev = self._active_devices.get(dev_key)
        drv_name = _dev_key_driver(dev_key)
        if dev is None:
            return False, f"연결된 장비 없음: {dev_key}"

        params = mode.resolve_params(new_params)
        checks = mode.safety_checks(params, drv_name)
        report = SafetyGate.evaluate(checks, self.limits.data)
        if report.hard_violations:
            msg = "; ".join(v.message() for v in report.hard_violations)
            return False, f"절대 상한 초과로 실시간 적용 거부: {msg}"

        new_meta = dict(meta)
        if not mode.update_live(dev, params, new_meta):
            return False, "이 모드는 실시간 설정 변경을 지원하지 않습니다."

        with self._dev_lock:
            if node_id in self._hold_nodes:
                self._hold_nodes[node_id] = (dev_key, mode, params, new_meta)
            if node_id in self._free_live_nodes:
                self._free_live_nodes[node_id] = (dev_key, mode, params, new_meta)
        self.log(f"  [실시간 적용] {node_id} ({dev_key}:{mode.name}) -> {params}")
        return True, "적용됨"

    def set_device_output(self, dev_key: str, on: bool) -> bool:
        """실행 중인 장비(dev_key: 'driver' 또는 'driver@address')의 출력을 수동으로 ON/OFF 토글한다.

        - 전환 중 해당 장비의 백그라운드 폴링을 일시정지해 `:READ?` 경합을 막는다.
        - Hold 모드가 요구하는 설정 복원을 마친 뒤 출력을 켠다.
        """
        with self._dev_lock:
            if not self._manual_control_ready or (on and self._estop_active):
                return False
            dev = self._active_devices.get(dev_key)
            hold_entries = [
                (nid, mode, params, meta)
                for nid, (dkey, mode, params, meta) in self._hold_nodes.items()
                if dkey == dev_key
            ]
            if not hold_entries:
                hold_entries = [
                    (nid, mode, params, meta)
                    for nid, (dkey, mode, params, meta) in self._free_live_nodes.items()
                    if dkey == dev_key
                ]
            hold_nids = [e[0] for e in hold_entries]
            if dev is None:
                return False
            self._paused_drivers[dev_key] += 1
            if not on:
                self._output_state[dev_key] = False

        try:
            if on:
                restored_msg = ""
                if hold_entries:
                    _nid, mode, params, meta = hold_entries[0]
                    restored_msg = mode.restore_output(dev, params, meta)
                dev.output(True)
                with self._dev_lock:
                    if not self._manual_control_ready or self._active_devices.get(dev_key) is not dev:
                        return False
                    self._output_state[dev_key] = True
                self.log(f"  [토글 ON] {dev_key}{restored_msg}")
                self._notify_output(dev_key, True)
                for nid in hold_nids:
                    self._set_status(nid, f"출력 ON (수동 토글){restored_msg}")
                return True

            dev.safe_off(reason="user_toggle_off")
            with self._dev_lock:
                if not self._manual_control_ready or self._active_devices.get(dev_key) is not dev:
                    return False
                self._output_state[dev_key] = False
            self.log(f"  [토글 OFF] {dev_key}")
            self._notify_output(dev_key, False)
            for nid in hold_nids:
                self._set_status(nid, "출력 OFF (수동 토글)")
            return False
        finally:
            with self._dev_lock:
                self._paused_drivers -= Counter([dev_key])

    def execute(
        self,
        sim: bool = False,
        ack_warnings: bool = False,
        abort_event: threading.Event | None = None,
        operator: str = "",
        recipe_registry: Any = None,
        keep_alive_poll_s: float | None = None,
        hybrid_live: bool = False,
        expected_plan: dict[str, Any] | None = None,
    ) -> tuple[str, dict[str, Any], str]:
        from .bench import resolve_devices
        from .bus import BusManager
        from .identity import MappingError
        from .store import guard_cleanup, new_run_id
        from .binding import check_bindings
        from .modes import ModeContext
        from .safety import HardLimitError, SafetyGate, WarningAckRequiredError

        errors = self.graph.port_errors()
        if errors:
            raise ValueError("\n".join(errors))
        evt = abort_event if abort_event is not None else threading.Event()
        plan = self.graph.compile_plan(self.mode_reg, hybrid_live=hybrid_live)
        errors = self.graph.dependency_errors(plan)
        if errors:
            raise ValueError("\n".join(errors))
        snapshot = plan.snapshot()
        if expected_plan is not None and snapshot != expected_plan:
            raise ValueError("미리보기 이후 실행 계획이 변경되었습니다. 계획을 다시 확인하세요.")
        active_nodes = [n for block in plan.blocks for _, batch in block.batches() for n in batch]
        run_params = {
            "groups": sum(b.group is not None for b in plan.blocks),
            "hybrid_live": hybrid_live,
            "execution_plan": snapshot,
        }
        if not active_nodes:
            raise RuntimeError("실행할 활성 노드가 없습니다 (모든 그룹이 Mute되었거나 노드 없음).")

        report = check_bindings(self.graph, plan, self.drv_reg, self.mode_reg, self.limits,
                                sim=sim, recipe_registry=recipe_registry)
        run_params["bindings"] = report.bindings

        # 2) 필요한 장비 역할 수집 후 공유 BusManager로 1회 오픈 (주소별 독립 dev_key)
        req_roles = report.required_roles
        users = report.users
        bindings = {}
        expected_drivers = {}
        for nid, binding in report.bindings.items():
            key = node_device_key(self.graph.nodes[nid])[0]
            expected_drivers[key] = binding["driver"]
            if binding["address"]:
                bindings[key] = f"{binding['driver']}@{binding['address']}"

        if report.errors:
            for nid, message in report.errors.items():
                self._set_status(nid, message)
            error_type = HardLimitError if report.hard_limit else RuntimeError
            raise error_type("\n".join(f"{nid}: {msg}" for nid, msg in report.errors.items()))
        if report.warnings and not ack_warnings:
            raise WarningAckRequiredError("경고 기준 초과:\n  - " + "\n  - ".join(report.warnings))

        bm = BusManager()
        with self._shutdown_lock, self._dev_lock:
            already_estopped = self._estop_active or evt.is_set()
            self._shutdown_results_by_alias = {}
            shutdown_results = self._shutdown_results_by_alias
            self._active_bus_manager = bm
            self._active_abort_event = evt
            self._manual_control_ready = False
            if already_estopped:
                self._estop_active = True
        devices: dict[str, Any] = {}
        opened_aliases: list[str] = []
        run_id = new_run_id("studio")
        status = "failed"
        summary: dict[str, Any] = {"workflow": self.graph.name, "nodes_run": 0, "hold_active": [], "free_live": []}
        summary["started_batches"] = []
        run_created = False
        resolving = False
        poll_stop = threading.Event()
        stability = StabilityMonitor()
        poll_thread: threading.Thread | None = None
        summary_lock = threading.Lock()
        store_lock = threading.Lock()
        failures: list[tuple[str, BaseException]] = []
        attempts: dict[str, int] = {}

        def _record_failure(node: FlowNode, exc: BaseException, loop_vars=None) -> None:
            with summary_lock:
                if failures or "cancellation" in summary:
                    return
                path = []
                group = self.graph.groups.get(node.group_id)
                while group and group.id not in path:
                    path.append(group.id)
                    group = self.graph.groups.get(group.parent_group_id)
                detail = {
                    "group_path": path[::-1], "node_id": node.id, "step": node.step_order,
                    "attempt": attempts.get(node.id, 1),
                    "loop_vars": dict(loop_vars or {}), "type": type(exc).__name__, "message": str(exc),
                }
                if getattr(exc, "code", None):
                    detail["code"] = exc.code
                if evt.is_set():
                    summary["cancellation"] = detail
                    return
                failures.append((node.id, exc))
                summary["failure"] = detail
                evt.set()
            # The other nodes in this batch may still have outstanding commands.
            with self._dev_lock:
                self._manual_control_ready = False
            bm.emergency_cancel_all(latch=True)

        def _emit(nid: str, record: dict[str, Any]) -> None:
            self.store.save_sample(run_id, nid, record)
            self.engine.push_source(nid, record)

        def _wait_for_stability(ctx):
            source = ctx.params["source_id"]
            with self._dev_lock:
                if source not in self._hold_nodes:
                    raise RuntimeError(f"활성 Hold 센서 없음: {source}")
            return stability.wait(ctx)

        def _on_device_open(alias: str, dev: Any) -> None:
            with self._dev_lock:
                self._active_devices[alias] = dev
                self._output_state[alias] = False
                opened_aliases.append(alias)

        try:
            if already_estopped:
                bm.emergency_cancel_all(latch=True)
                status = "aborted"
                raise RuntimeError("실행 중단 요청됨")
            resolving = True
            devices = resolve_devices(
                required_roles=req_roles,
                expected_drivers=expected_drivers,
                registry=self.drv_reg,
                bus_manager=bm,
                bench_path=self.bench_path,
                mode="auto",
                bindings=bindings,
                sim=sim,
                on_open=_on_device_open,
                abort_event=evt,
            )
            resolving = False
            with self._dev_lock:
                if evt.is_set() or self._estop_active:
                    status = "aborted"
                    raise RuntimeError("실행 중단 요청됨")
                self._hold_nodes.clear()
                self._free_live_nodes.clear()
                self._paused_drivers.clear()
            inst_meta = {
                k: {"driver": d.spec.name, "model": d.spec.model, "address": d.address, "physical_id": d.physical_id}
                for k, d in devices.items()
            }
            for nid, binding in report.bindings.items():
                device_key = node_device_key(self.graph.nodes[nid])[0]
                binding["address"] = inst_meta[device_key]["address"]
            self.store.create_run(
                run_id=run_id,
                recipe="studio_flow",
                operator=operator,
                note=self.graph.name,
                params=run_params,
                instruments=inst_meta,
            )
            run_created = True
            with self._dev_lock:
                self._manual_control_ready = not (evt.is_set() or self._estop_active)

            def _wait_interruptible(seconds: float) -> None:
                dur = min(0.05, seconds) if sim else seconds
                end = time.monotonic() + max(0.0, dur)
                while time.monotonic() < end:
                    if evt.is_set():
                        raise RuntimeError("실행 중단 요청됨")
                    evt.wait(timeout=min(0.05, end - time.monotonic()))

            def _run_node(n: FlowNode, loop_vars: dict[str, Any] | None = None, is_free: bool = False) -> None:
                dep = n.config.get("depends_on")
                if dep and dep not in self.engine.completed_analysis:
                    raise RuntimeError(f"{n.id}: 선행 분석 미완료 ({dep})")
                for edge in self.graph.outgoing(n.id):
                    self.engine.completed_analysis.discard(edge.dst_node)
                    self.engine.failed_analysis.discard(edge.dst_node)
                with summary_lock:
                    attempts[n.id] = attempts.get(n.id, 0) + 1
                    attempt = attempts[n.id]
                self.engine.mark_node_start(n.id)
                if n.kind in ("instrument", "control"):
                    dev_key, drv_name, _addr = node_device_key(n)
                    mode_name = str(n.config.get("mode") or "")
                    mode = self.mode_reg.get(drv_name, mode_name)
                    raw_p = _apply_loop_vars(dict(n.config.get("params") or {}), loop_vars or {})
                    params = mode.resolve_params(raw_p)
                    # for 루프 등으로 바뀐 파라미터에 대해 절대 상한 재확인
                    if loop_vars:
                        rep_lv = SafetyGate.evaluate(mode.safety_checks(params, drv_name), self.limits.data)
                        if rep_lv.hard_violations:
                            raise HardLimitError("; ".join(v.message() for v in rep_lv.hard_violations))
                    dev_obj = None if drv_name == "control" else devices.get(dev_key)
                    mctx = ModeContext(
                        node_id=n.id,
                        driver=dev_obj,
                        params=params,
                        emit=lambda rec, nid=n.id: _emit(nid, rec),
                        wait_for_stability=_wait_for_stability,
                        set_status=lambda txt, nid=n.id: self._set_status(nid, txt),
                        abort_event=evt,
                        log=self.log,
                        sim=sim,
                    )
                    res = mode.run(mctx)
                    with summary_lock:
                        summary["nodes_run"] += 1
                    if res.get("hold"):
                        with summary_lock:
                            if n.id not in summary["hold_active"]:
                                summary["hold_active"].append(n.id)
                            if is_free and n.id not in summary["free_live"]:
                                summary["free_live"].append(n.id)
                        with self._dev_lock:
                            self._output_state[dev_key] = True
                            self._hold_nodes[n.id] = (dev_key, mode, params, dict(res))
                            if is_free:
                                self._free_live_nodes[n.id] = (dev_key, mode, params, dict(res))
                        self._notify_output(dev_key, True)
                    if isinstance(res.get("rows"), list) and res["rows"]:
                        r0 = res["rows"][0]
                        cols = list(r0.keys())
                        trows = [[r.get(c, "") for c in cols] for r in res["rows"]]
                        with store_lock:
                            suffix = f"_{attempt}" if attempt > 1 else ""
                            self.store.add_series(run_id, f"{n.id}_{mode_name}{suffix}", cols, trows, stream=n.id)
                elif n.kind == "source" and recipe_registry is not None:
                    rec = recipe_registry.create(str(n.config.get("recipe") or ""))
                    from .recipe import RunContext

                    raw_p = _apply_loop_vars(dict(n.config.get("params") or {}), loop_vars or {})
                    rctx = RunContext(
                        run_id=run_id,
                        recipe=rec,
                        devices=devices,
                        params=rec.resolve_params(raw_p),
                        store=self.store,
                        registry=self.drv_reg,
                        sim=sim,
                        log=self.log,
                        abort_event=evt,
                        emit_callback=lambda _t, d, nid=n.id: self.engine.push_source(nid, d),
                        stream_prefix=f"{n.id}_",
                    )
                    self._set_status(n.id, "실행 중...")
                    rec.run(rctx)
                    self._set_status(n.id, "완료")
                    with summary_lock:
                        summary["nodes_run"] += 1

            def _run_batch(batch: list[FlowNode], loop_vars: dict[str, Any] | None = None, is_free: bool = False) -> None:
                if evt.is_set():
                    raise RuntimeError("실행 중단 요청됨")
                summary["started_batches"].append([n.id for n in batch])
                # Reserve before launching peers so a fast waiter cannot poll between starts.
                pauses = {}
                with self._dev_lock:
                    for node in batch:
                        if node.kind != "instrument":
                            continue
                        dev = devices.get(node_device_key(node)[0])
                        if dev is None:
                            continue
                        bus = bus_key(dev.address)
                        pauses[node.id] = Counter(k for k, d in self._active_devices.items()
                                                  if bus_key(d.address) == bus)
                        self._paused_drivers.update(pauses[node.id])

                def _release(node_id):
                    with self._dev_lock:
                        held = pauses.pop(node_id, None)
                        if held:
                            self._paused_drivers -= held
                            if any(key in held and key not in self._paused_drivers
                                   for key, *_ in self._hold_nodes.values()):
                                stability.wake.set()

                try:
                    errors: list[tuple[str, BaseException]] = []

                    def _wrap(node: FlowNode) -> None:
                        try:
                            _run_node(node, loop_vars=loop_vars, is_free=is_free)
                        except BaseException as e:  # noqa: BLE001
                            _record_failure(node, e, loop_vars)
                            errors.append((node.id, e))
                            self._set_status(node.id, f"오류: {e}")
                        finally:
                            _release(node.id)

                    if len(batch) == 1:
                        _wrap(batch[0])
                    else:
                        threads = [threading.Thread(target=_wrap, args=(n,), daemon=True) for n in batch]
                        for t in threads:
                            t.start()
                        for t in threads:
                            t.join()
                    if failures or errors:
                        nid, exc = (failures or errors)[0]
                        if not failures and evt.is_set():
                            raise RuntimeError(f"노드 '{nid}' 실행 중단: {exc}") from exc
                        raise RuntimeError(f"노드 '{nid}' 실패: {exc}") from exc
                finally:
                    # Also release reservations if a worker could not be started.
                    for node_id in list(pauses):
                        _release(node_id)

            def _poll_once_dict(items_dict: list[tuple[str, tuple[str, Any, dict[str, Any], dict[str, Any]]]]) -> None:
                for nid, (drv_name, mode, params, meta) in items_dict:
                    if evt.is_set() or poll_stop.is_set():
                        break
                    with self._dev_lock:
                        if drv_name in self._paused_drivers:
                            continue
                        dev = self._active_devices.get(drv_name)
                        is_on = self._output_state.get(drv_name, False)
                    if dev is None:
                        continue
                    listeners = stability.listeners(nid)

                    def emit_poll(record, _nid=nid, callbacks=listeners, enabled=is_on):
                        _emit(_nid, record)
                        for notify in callbacks:
                            notify(record if enabled else {})

                    poll_ctx = ModeContext(
                        node_id=nid,
                        driver=dev,
                        params=params,
                        emit=emit_poll,
                        set_status=lambda txt, _nid=nid: self._set_status(_nid, txt),
                        abort_event=evt,
                        log=self.log,
                        sim=sim,
                    )
                    try:
                        mode.poll_once(poll_ctx, meta, is_on=is_on)
                    except Exception as exc:
                        _record_failure(self.graph.nodes[nid], exc)
                        if threading.current_thread() is poll_thread:
                            return
                        raise

            def _exec_group(block: PlanBlock, loop_vars: dict[str, Any]) -> None:
                grp = block.group
                assert grp is not None
                try:
                    _run_group(block, loop_vars)
                except Exception as exc:
                    if not failures:
                        key = "cancellation" if evt.is_set() else "failure"
                        detail = summary.setdefault(key, {
                            "group_path": [], "type": type(exc).__name__, "message": str(exc),
                            "loop_vars": dict(loop_vars),
                        })
                        # Node exceptions already carry the complete owner path.
                        if "node_id" not in detail:
                            detail["group_path"].insert(0, grp.id)
                            if isinstance(exc, WhileLimitReached):
                                detail["code"] = exc.code
                    raise

            def _run_group(block: PlanBlock, loop_vars: dict[str, Any]) -> None:
                grp = block.group
                assert grp is not None
                if not block.items:
                    return

                produced = {e.dst_node for _, batch in block.batches() for n in batch
                            for e in self.graph.outgoing(n.id)}

                def _run_body(cur_vars: dict[str, Any]) -> None:
                    # A skipped child must not satisfy a prerequisite from an older iteration.
                    self.engine.completed_analysis.difference_update(produced)
                    for item in block.items:
                        if evt.is_set():
                            raise RuntimeError("실행 중단 요청됨")
                        if isinstance(item, PlanBlock):
                            _exec_group(item, cur_vars)
                        else:
                            _run_batch(item, loop_vars=cur_vars)

                mode_l = grp.loop_kind
                if mode_l == "for":
                    vals = _parse_for_values(grp.for_values)
                    if not vals:
                        raise ValueError(f"For 그룹 '{grp.title}'의 값 목록(for_values)이 비어 있습니다")
                    vname = str(grp.for_var or "x").strip()
                    for idx, val in enumerate(vals, start=1):
                        if evt.is_set():
                            raise RuntimeError("실행 중단 요청됨")
                        self.log(f"\n=== 그룹 [{grp.title}] For {vname}={val} ({idx}/{len(vals)}) ===")
                        cur_vars = dict(loop_vars)
                        cur_vars[vname] = val
                        _run_body(cur_vars)
                        if grp.settle_s > 0 and idx < len(vals):
                            _wait_interruptible(grp.settle_s)
                elif mode_l == "while":
                    expr = str(grp.while_expr or "").strip()
                    max_it = grp.iteration_limit
                    # The final condition check decides whether another body was needed.
                    for idx in range(1, max_it + 2):
                        if evt.is_set():
                            raise RuntimeError("실행 중단 요청됨")
                        env = {**self.engine._latest_vars, **loop_vars, "iter_idx": float(idx)}
                        continuing = not expr or bool(eval_math_expr(expr, env))
                        if not continuing or idx > max_it:
                            outcome = "LIMIT_REACHED" if continuing else "CONDITION_MET"
                            summary.setdefault("while_results", []).append({
                                "group_id": grp.id, "iterations": idx - 1, "outcome": outcome,
                            })
                            if continuing:
                                raise WhileLimitReached(f"LIMIT_REACHED: {grp.title} · {max_it}회 후에도 반복 조건 참")
                            self.log(f"  [While 종료] {grp.title}: CONDITION_MET ({idx - 1}회)")
                            break
                        self.log(f"\n=== 그룹 [{grp.title}] While ({idx}/{max_it}) ===")
                        _run_body(dict(loop_vars))
                        if grp.settle_s > 0 and idx < max_it:
                            _wait_interruptible(grp.settle_s)
                else:
                    repeats = grp.iteration_limit
                    for rep in range(1, repeats + 1):
                        if evt.is_set():
                            raise RuntimeError("실행 중단 요청됨")
                        self.log(f"\n=== 그룹 [{grp.title}] ({rep}/{repeats}) ===")
                        _run_body(dict(loop_vars))
                        if grp.settle_s > 0 and rep < repeats:
                            _wait_interruptible(grp.settle_s)

            # 3) 기준 시계 시작 (elapsed_s = 0s 고정)
            self.engine.start_run_clock()

            live_poll_dt = max(0.01, float(keep_alive_poll_s if keep_alive_poll_s is not None else 0.2))
            poll_free = threading.Event()

            def _bg_poll() -> None:
                while not poll_stop.is_set() and not evt.is_set():
                    stability.wake.wait(live_poll_dt)
                    stability.wake.clear()
                    if poll_stop.is_set() or evt.is_set():
                        break
                    sources = stability.sources()
                    with self._dev_lock:
                        if poll_free.is_set():
                            sources.update(self._free_live_nodes)
                        items = [(nid, entry) for nid, entry in self._hold_nodes.items() if nid in sources]
                    _poll_once_dict(items)

            if snapshot["wait_until"]:
                poll_thread = threading.Thread(target=_bg_poll, daemon=True)
                poll_thread.start()

            for block in plan.blocks:
                if block.group is not None:
                    _exec_group(block, {})
                    continue
                for _, batch in block.batches():
                    _run_batch(batch, is_free=True)

                if hybrid_live and self._free_live_nodes and not evt.is_set():
                    poll_free.set()
                    if poll_thread is None:
                        poll_thread = threading.Thread(target=_bg_poll, daemon=True)
                        poll_thread.start()

            if hybrid_live:
                # 3d) 그룹 완료 후 자유 상시 노드 또는 수동 유지가 있으면 중단까지 계속 유지
                stay_alive = bool(self._free_live_nodes) or (
                    keep_alive_poll_s is not None and keep_alive_poll_s > 0 and bool(self._hold_nodes)
                )
                if stay_alive and not evt.is_set():
                    self.log("[상시 유지] 중단(■) 전까지 자유/Hold 노드 실시간 모니터링 활성")
                    while not evt.is_set():
                        if evt.wait(timeout=live_poll_dt):
                            break
                        # 그룹 안 Hold 노드만 추가 폴링 (자유 상시 노드는 백그라운드 스레드가 담당)
                        if keep_alive_poll_s is not None and keep_alive_poll_s > 0:
                            with self._dev_lock:
                                grp_hold = [
                                    (nid, val)
                                    for nid, val in self._hold_nodes.items()
                                    if nid not in self._free_live_nodes
                                ]
                            if grp_hold:
                                _poll_once_dict(grp_hold)
            else:
                if keep_alive_poll_s is not None and keep_alive_poll_s > 0 and self._hold_nodes and not evt.is_set():
                    poll_dt = max(0.01, float(keep_alive_poll_s))
                    self.log("[수동 유지] 중단(■) 전까지 실시간 모니터링 및 출력 토글 활성")
                    while not evt.is_set():
                        if evt.wait(timeout=poll_dt):
                            break
                        with self._dev_lock:
                            hold_items = list(self._hold_nodes.items())
                        _poll_once_dict(hold_items)

            if failures:
                nid, exc = failures[0]
                raise RuntimeError(f"노드 '{nid}' 실패: {exc}") from exc
            status = "aborted" if evt.is_set() else "completed"
            if status == "aborted":
                summary["error"] = "실행 중단 요청됨"
            return run_id, summary, status
        except MappingError as e:
            for alias in e.aliases:
                for node in users.get(alias, []):
                    self._set_status(node.id, f"장비 매핑 오류: {e}")
                if alias not in opened_aliases:
                    self._notify_output(alias, None)
            summary["error"] = str(e)
            raise
        except (Exception, KeyboardInterrupt) as e:
            if failures:
                nid, cause = failures[0]
                summary["error"] = f"{nid}: {type(cause).__name__}: {cause}"
                if e is not cause and e.__cause__ is not cause:
                    raise RuntimeError(summary["error"]) from cause
                raise
            if evt.is_set() or isinstance(e, KeyboardInterrupt):
                status = "aborted"
            summary["error"] = f"{type(e).__name__}: {e}"
            raise
        finally:
            with self._dev_lock:
                self._manual_control_ready = False
            bm.emergency_cancel_all(latch=True)
            poll_stop.set()
            stability.wake.set()
            if poll_thread is not None:
                poll_thread.join(timeout=2.0)
            # 전체 워크플로우 종료/오류/중단 시 Hold 장비 포함 모든 장비 단일 소유 safe_off() 후 종료
            with self._dev_lock:
                final_reason = "estop" if self._estop_active else status
                hold_dev_by_nid = {nid: dkey for nid, (dkey, _, _, _) in self._hold_nodes.items()}
            self._shutdown_active_devices(reason=final_reason, close_after=True)
            with self._shutdown_lock:
                status_by_alias = {
                    alias: st for alias, (_dn, _ad, st) in shutdown_results.items()
                }
            for alias in opened_aliases:
                st = status_by_alias.get(alias, "unverified")
                with guard_cleanup(run_id, f"{alias} 출력 상태 표시", self.log):
                    self._notify_output(alias, False if st in ("verified_off", "passive") else None)
            for nid in summary.get("hold_active", []):
                alias = hold_dev_by_nid.get(nid)
                st = status_by_alias.get(alias, "unverified") if alias else "unverified"
                with guard_cleanup(run_id, f"{nid} 노드 상태 표시", self.log):
                    self._set_status(nid, "OFF (safe_off)" if st in ("verified_off", "passive") else "OFF 미확인")
            for key, label in (("failure", "실패"), ("cancellation", "중단")):
                if key in summary:
                    with guard_cleanup(run_id, "실행 경로 표시", self.log):
                        detail = summary[key]
                        path = [*detail["group_path"], detail.get("node_id", "")]
                        self.log(f"[{label}] {' / '.join(filter(None, path))} · {detail['message']}")
            with guard_cleanup(run_id, "종료 DB 기록", self.log):
                if resolving and shutdown_results:
                    summary["phase"] = "resolve_devices"
                    self.store.create_run(
                        run_id=run_id, recipe="studio_flow", operator=operator, note=self.graph.name,
                        params=run_params,
                        instruments={k: {"driver": v[0], "address": v[1]} for k, v in shutdown_results.items()},
                    )
                    run_created = True
                if run_created:
                    summary["shutdown"] = status_by_alias
                    self.store.finish_run(run_id, status, summary, log=self.log)
