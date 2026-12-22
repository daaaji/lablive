"""순수 Python 데이터플로우 노드 그래프 엔진 (Qt 비의존).

- 와이어에는 Row(1행 dict) 또는 Frame(배열 포함 dict)이 흐른다.
- 개별 포트(Z, freq_Hz 등)와 묶음 포트(record: LabVIEW Cluster 개념)를 모두 지원한다.
- 수식 연산기(eval_math_expr)는 안전한 AST 평가기로 임의 코드 실행을 차단한다.
"""
from __future__ import annotations

import ast
import csv
import json
import math
import operator
import os
import re
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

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
            if isinstance(node.value, (int, float)):
                return float(node.value)
            raise ValueError(f"허용되지 않는 상수: {node.value!r}")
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

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "kind": self.kind,
            "title": self.title,
            "x": float(self.x),
            "y": float(self.y),
            "config": dict(self.config),
            "inputs": list(self.inputs),
            "outputs": list(self.outputs),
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
                            if uk not in ("elapsed_s", "step_elapsed_s"):
                                _add(uk)
                    for o in src.outputs:
                        _add(o)

        for tk in ("elapsed_s", "step_elapsed_s"):
            if tk not in keys:
                keys.append(tk)
        return keys

    def execution_plan(self) -> list[tuple[FlowGroup | None, list[list[FlowNode]]]]:
        """실행 가능한(muted=False) 그룹별 step_order 병렬 배치 계획 반환."""
        runnable_kinds = {"instrument", "control", "source"}
        plan: list[tuple[FlowGroup | None, list[list[FlowNode]]]] = []
        ordered_groups = sorted(self.groups.values(), key=lambda g: (g.order, g.id))
        grouped_ids: set[str] = set()

        for grp in ordered_groups:
            members = [n for n in self.nodes.values() if n.group_id == grp.id and n.kind in runnable_kinds]
            grouped_ids.update(n.id for n in members)
            if grp.muted or not members:
                continue
            by_step: dict[int, list[FlowNode]] = {}
            for m in members:
                by_step.setdefault(int(m.step_order), []).append(m)
            batches = [by_step[k] for k in sorted(by_step)]
            plan.append((grp, batches))

        # 그룹에 속하지 않은 실행 노드들
        ungrouped = [
            n
            for n in self.nodes.values()
            if (not n.group_id or n.group_id not in self.groups)
            and n.id not in grouped_ids
            and n.kind in runnable_kinds
        ]
        if ungrouped:
            by_step_u: dict[int, list[FlowNode]] = {}
            for m in ungrouped:
                by_step_u.setdefault(int(m.step_order), []).append(m)
            plan.append((None, [by_step_u[k] for k in sorted(by_step_u)]))
        return plan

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
            if e.src_node in g.nodes and e.dst_node in g.nodes:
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

    def start_run_clock(self) -> None:
        self._run_t0 = time.monotonic()
        self._node_t0.clear()

    def mark_node_start(self, node_id: str) -> None:
        self._node_t0[node_id] = time.monotonic()

    def clear_buffers(self) -> None:
        self.sink_buffers.clear()
        self._ma_windows.clear()
        self._run_t0 = None
        self._node_t0.clear()

    def push_source(self, source_node_id: str, payload: dict[str, Any]) -> None:
        if source_node_id not in self.graph.nodes:
            return
        now = time.monotonic()
        if self._run_t0 is None:
            self._run_t0 = now
        if source_node_id not in self._node_t0:
            self._node_t0[source_node_id] = now
        data = dict(payload)
        data.setdefault("elapsed_s", round(now - self._run_t0, 6))
        data.setdefault("step_elapsed_s", round(now - self._node_t0[source_node_id], 6))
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
                for tk in ("elapsed_s", "step_elapsed_s", "_conditions"):
                    if tk in data:
                        forwarded[tk] = data[tk]
                if len(ports) == 1:
                    forwarded["_port_value"] = data[ports[0]]
                    forwarded["_port_name"] = ports[0]
            self._process_node(dst, forwarded, depth + 1)

    def _process_node(self, node: FlowNode, data: dict[str, Any], depth: int) -> None:
        if node.kind == "math":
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
                if self.error_callback:
                    self.error_callback(node.id, str(e))
                return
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


_BUILTIN_PRESETS: dict[str, Callable[[], FlowGraph]] = {
    "3532-50 C-f Sweep": preset_cf_instrument_flow,
    "2400 DC Bias (9268) + 3532-50 C-f": preset_bias_cf_flow,
    "2400 Voltage Segment Sweep": preset_segment_sweep_flow,
    "SMU I-V + 전력 연산": preset_iv_instrument_flow,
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


OUTPUT_CAPABLE_DRIVERS: set[str] = {"keithley2400", "agilent81110a"}


class WorkflowExecutor:
    """그룹 순서/반복 + step_order 병렬 배치 + Hold 출력 유지 + 종료 시 일괄 safe_off()."""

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
        output_callback: Callable[[str, bool], None] | None = None,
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
        self._output_state: dict[str, bool] = {}
        self._hold_nodes: dict[str, tuple[str, dict[str, Any]]] = {}

    def _set_status(self, node_id: str, text: str) -> None:
        if self.status_callback is not None:
            self.status_callback(node_id, text)

    def _notify_output(self, driver_name: str, is_on: bool) -> None:
        if self.output_callback is not None:
            self.output_callback(driver_name, is_on)

    def set_device_output(self, driver_name: str, on: bool) -> bool:
        """실행 중인 장비의 출력을 수동으로 ON/OFF 토글한다."""
        with self._dev_lock:
            dev = self._active_devices.get(driver_name)
            hold_nids = [nid for nid, (dname, _m) in self._hold_nodes.items() if dname == driver_name]
        if dev is None:
            return False
        if on:
            dev.output(True)
            with self._dev_lock:
                self._output_state[driver_name] = True
            self.log(f"  [토글 ON] {driver_name}")
            self._notify_output(driver_name, True)
            for nid in hold_nids:
                self._set_status(nid, "출력 ON (수동 토글)")
            return True
        dev.safe_off(reason="user_toggle_off")
        with self._dev_lock:
            self._output_state[driver_name] = False
        self.log(f"  [토글 OFF] {driver_name}")
        self._notify_output(driver_name, False)
        for nid in hold_nids:
            self._set_status(nid, "출력 OFF (수동 토글)")
        return False

    def execute(
        self,
        sim: bool = False,
        ack_warnings: bool = False,
        abort_event: threading.Event | None = None,
        operator: str = "",
        recipe_registry: Any = None,
        keep_alive_poll_s: float | None = None,
    ) -> tuple[str, dict[str, Any], str]:
        from .bench import resolve_devices
        from .bus import BusManager
        from .modes import DRIVER_ROLES, ModeContext
        from .safety import HardLimitError, SafetyGate, WarningAckRequiredError

        evt = abort_event if abort_event is not None else threading.Event()
        plan = self.graph.execution_plan()
        if not plan:
            raise RuntimeError("실행할 활성 노드가 없습니다 (모든 그룹이 Mute되었거나 노드 없음).")

        # 1) 모든 활성 노드의 사전 안전 검증
        all_checks = []
        active_nodes: list[FlowNode] = []
        for _grp, batches in plan:
            for batch in batches:
                for node in batch:
                    active_nodes.append(node)
                    if node.kind in ("instrument", "control"):
                        drv = str(node.config.get("driver") or "control")
                        mname = str(node.config.get("mode") or "")
                        mode = self.mode_reg.get(drv, mname)
                        params = mode.resolve_params(node.config.get("params"))
                        all_checks.extend(mode.safety_checks(params, drv))

        report = SafetyGate.evaluate(all_checks, self.limits.data)
        if report.hard_violations:
            msgs = [v.message() for v in report.hard_violations]
            raise HardLimitError("절대 상한 초과로 실행 차단됨:\n  - " + "\n  - ".join(msgs))
        if report.warnings and not ack_warnings:
            msgs = [w.message() for w in report.warnings]
            raise WarningAckRequiredError("경고 기준 초과:\n  - " + "\n  - ".join(msgs))

        # 2) 필요한 장비 역할 수집 후 공유 BusManager로 1회 오픈
        req_roles: dict[str, str] = {}
        for node in active_nodes:
            if node.kind == "instrument":
                drv = str(node.config.get("driver") or "")
                role = DRIVER_ROLES.get(drv)
                if role and drv not in req_roles:
                    req_roles[drv] = role
            elif node.kind == "source" and recipe_registry is not None:
                rec = recipe_registry.create(str(node.config.get("recipe") or ""))
                for alias, role in rec.required_roles.items():
                    req_roles.setdefault(alias, role)

        bm = BusManager()
        devices: dict[str, Any] = {}
        run_id = datetime.now().strftime("%Y%m%d_%H%M%S_%f")[:19] + "_studio"
        status = "failed"
        summary: dict[str, Any] = {"workflow": self.graph.name, "nodes_run": 0, "hold_active": []}
        run_created = False

        try:
            devices = resolve_devices(
                required_roles=req_roles,
                registry=self.drv_reg,
                bus_manager=bm,
                bench_path=self.bench_path,
                mode="auto",
                sim=sim,
            )
            with self._dev_lock:
                self._active_devices = dict(devices)
                self._output_state = {k: False for k in devices}
                self._hold_nodes.clear()
            inst_meta = {
                k: {"driver": d.spec.name, "model": d.spec.model, "address": d.address}
                for k, d in devices.items()
            }
            self.store.create_run(
                run_id=run_id,
                recipe="studio_flow",
                operator=operator,
                note=self.graph.name,
                params={"groups": len(plan)},
                instruments=inst_meta,
            )
            run_created = True

            # 3) 그룹 순서 × 반복 → step_order 배치(같은 번호 병렬)
            self.engine.start_run_clock()
            for grp, batches in plan:
                repeats = grp.repeat if grp is not None else 1
                g_title = grp.title if grp is not None else "기본"
                for rep in range(1, repeats + 1):
                    if evt.is_set():
                        raise RuntimeError("실행 중단 요청됨")
                    self.log(f"\n=== 그룹 [{g_title}] ({rep}/{repeats}) ===")
                    for batch in batches:
                        if evt.is_set():
                            raise RuntimeError("실행 중단 요청됨")
                        errors: list[tuple[str, BaseException]] = []

                        def _run_node(n: FlowNode) -> None:
                            try:
                                self.engine.mark_node_start(n.id)
                                if n.kind in ("instrument", "control"):
                                    drv_name = str(n.config.get("driver") or "control")
                                    mode_name = str(n.config.get("mode") or "")
                                    mode = self.mode_reg.get(drv_name, mode_name)
                                    params = mode.resolve_params(n.config.get("params"))
                                    dev_obj = None if drv_name == "control" else devices.get(drv_name)
                                    mctx = ModeContext(
                                        node_id=n.id,
                                        driver=dev_obj,
                                        params=params,
                                        emit=lambda rec, nid=n.id: self.engine.push_source(nid, rec),
                                        set_status=lambda txt, nid=n.id: self._set_status(nid, txt),
                                        abort_event=evt,
                                        log=self.log,
                                        sim=sim,
                                    )
                                    res = mode.run(mctx)
                                    summary["nodes_run"] += 1
                                    if res.get("hold"):
                                        summary["hold_active"].append(n.id)
                                        with self._dev_lock:
                                            self._output_state[drv_name] = True
                                            self._hold_nodes[n.id] = (drv_name, dict(res))
                                        self._notify_output(drv_name, True)
                                    # 결과가 rows를 포함하면 DB에 기록
                                    if isinstance(res.get("rows"), list) and res["rows"]:
                                        r0 = res["rows"][0]
                                        cols = list(r0.keys())
                                        trows = [[r.get(c, "") for c in cols] for r in res["rows"]]
                                        self.store.add_series(run_id, f"{n.id}_{mode_name}", cols, trows)
                                elif n.kind == "source" and recipe_registry is not None:
                                    rec = recipe_registry.create(str(n.config.get("recipe") or ""))
                                    from .recipe import RunContext

                                    rctx = RunContext(
                                        run_id=run_id,
                                        recipe=rec,
                                        devices=devices,
                                        params=rec.resolve_params(n.config.get("params")),
                                        store=self.store,
                                        registry=self.drv_reg,
                                        sim=sim,
                                        log=self.log,
                                        abort_event=evt,
                                        emit_callback=lambda _t, d, nid=n.id: self.engine.push_source(nid, d),
                                    )
                                    self._set_status(n.id, "실행 중...")
                                    rec.run(rctx)
                                    self._set_status(n.id, "완료")
                                    summary["nodes_run"] += 1
                            except BaseException as e:  # noqa: BLE001
                                self._set_status(n.id, f"오류: {e}")
                                errors.append((n.id, e))

                        if len(batch) == 1:
                            _run_node(batch[0])
                        else:
                            threads = [threading.Thread(target=_run_node, args=(n,), daemon=True) for n in batch]
                            for t in threads:
                                t.start()
                            for t in threads:
                                t.join()

                        if errors:
                            nid, exc = errors[0]
                            raise RuntimeError(f"노드 '{nid}' 실패: {exc}") from exc

                    if grp is not None and grp.settle_s > 0 and rep < repeats:
                        dur = min(0.05, grp.settle_s) if sim else grp.settle_s
                        end = time.monotonic() + dur
                        while time.monotonic() < end:
                            if evt.is_set():
                                raise RuntimeError("실행 중단 요청됨")
                            evt.wait(timeout=min(0.05, end - time.monotonic()))

            if keep_alive_poll_s is not None and keep_alive_poll_s > 0 and self._hold_nodes and not evt.is_set():
                poll_dt = max(0.01, float(keep_alive_poll_s))
                self.log("[수동 유지] 중단(■) 전까지 실시간 모니터링 및 출력 토글 활성")
                while not evt.is_set():
                    if evt.wait(timeout=poll_dt):
                        break
                    with self._dev_lock:
                        hold_items = list(self._hold_nodes.items())
                    for nid, (drv_name, meta) in hold_items:
                        if evt.is_set():
                            break
                        with self._dev_lock:
                            dev = self._active_devices.get(drv_name)
                            is_on = self._output_state.get(drv_name, False)
                        if drv_name == "keithley2400" and dev is not None:
                            base_set = {}
                            if "set_V" in meta:
                                base_set["set_V"] = meta["set_V"]
                            if "set_I_A" in meta:
                                base_set["set_I_A"] = meta["set_I_A"]
                            if is_on:
                                mv, mi = dev.read()
                                trip = dev.tripped()
                                rec = {**base_set, "meas_V": mv, "meas_I_A": mi, "trip": int(trip), "out_on": 1}
                                self.engine.push_source(nid, rec)
                                self._set_status(nid, f"ON {mv:.3f} V / {mi*1e3:.2f} mA" + (" [TRIP]" if trip else ""))
                            else:
                                rec = {**base_set, "meas_V": 0.0, "meas_I_A": 0.0, "trip": 0, "out_on": 0}
                                self.engine.push_source(nid, rec)
                                self._set_status(nid, "OFF (수동 토글)")

            status = "aborted" if evt.is_set() else "completed"
            return run_id, summary, status
        except Exception as e:
            if evt.is_set():
                status = "aborted"
            summary["error"] = str(e)
            raise
        finally:
            # 전체 워크플로우 종료/오류/중단 시 Hold 장비 포함 모든 장비 일괄 safe_off()
            for alias, d in devices.items():
                try:
                    ok = d.safe_off(reason=status)
                    if not ok:
                        self.log(f"!! [{alias}] safe_off() 확인 실패 !!")
                except Exception as e:  # noqa: BLE001
                    self.log(f"!! [{alias}] safe_off() 오류: {e} !!")
            with self._dev_lock:
                self._active_devices.clear()
                self._output_state.clear()
                self._hold_nodes.clear()
            for alias in devices:
                self._notify_output(alias, False)
            for nid in summary.get("hold_active", []):
                self._set_status(nid, "OFF (safe_off)")
            for d in devices.values():
                try:
                    d.close()
                except Exception:  # noqa: BLE001
                    pass
            bm.close_all()
            if run_created:
                try:
                    self.store.finish_run(run_id, status, summary)
                except Exception:  # noqa: BLE001
                    pass
