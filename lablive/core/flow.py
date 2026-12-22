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
from collections import deque
from dataclasses import dataclass, field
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
    kind: str  # "source" | "math" | "plot" | "sink"
    title: str
    x: float = 0.0
    y: float = 0.0
    config: dict[str, Any] = field(default_factory=dict)
    inputs: list[str] = field(default_factory=list)
    outputs: list[str] = field(default_factory=list)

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

    def add_node(self, node: FlowNode) -> FlowNode:
        self.nodes[node.id] = node
        return node

    def remove_node(self, node_id: str) -> None:
        self.nodes.pop(node_id, None)
        self.edges = [e for e in self.edges if e.src_node != node_id and e.dst_node != node_id]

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

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "nodes": [n.to_dict() for n in self.nodes.values()],
            "edges": [e.to_dict() for e in self.edges],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> FlowGraph:
        g = cls(name=str(data.get("name") or "untitled"))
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

    def clear_buffers(self) -> None:
        self.sink_buffers.clear()
        self._ma_windows.clear()

    def push_source(self, source_node_id: str, payload: dict[str, Any]) -> None:
        if source_node_id not in self.graph.nodes:
            return
        self._fan_out(source_node_id, dict(payload), depth=0)

    def _fan_out(self, node_id: str, data: dict[str, Any], depth: int) -> None:
        if depth > 16:
            return
        for edge in self.graph.outgoing(node_id):
            dst = self.graph.nodes.get(edge.dst_node)
            if dst is None:
                continue
            if edge.src_port == "record":
                forwarded = dict(data)
            else:
                if edge.src_port not in data:
                    continue
                forwarded = dict(data)
                forwarded["_port_value"] = data[edge.src_port]
                forwarded["_port_name"] = edge.src_port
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
                    "level_v": 0.5,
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
