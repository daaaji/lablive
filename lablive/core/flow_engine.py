"""Qt-independent data delivery, Math evaluation and sink buffers."""
from __future__ import annotations

import csv
import os
import threading
import time
from collections import deque
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable

from .flow_graph import FlowEdge, FlowGraph
from .variables import RunVariables, VariableError, eval_math_block, number, state_locked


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
        self._state_lock = threading.RLock()
        self.variables = RunVariables(self._state_lock)
        self.references = None
        self.analysis_run = None
        self.history = None
        self.loop_vars = {}

    @state_locked
    def start_run_clock(self, references=None, *, analysis_run=None, history=None) -> None:
        self.history = history
        self.analysis_run = analysis_run
        self.variables = RunVariables(self._state_lock)
        self.references = references
        self.loop_vars = {}
        self._ma_windows.clear()
        self._run_t0 = time.monotonic()
        self._node_t0.clear()
        self._node_join_elapsed.clear()

    @state_locked
    def mark_node_start(self, node_id: str, reset_join: bool = False) -> None:
        if self.history:
            self.history.begin(node_id)
        if self.analysis_run:
            self.analysis_run.begin(node_id)
        now = time.monotonic()
        if self._run_t0 is None:
            self._run_t0 = now
        if reset_join or node_id not in self._node_join_elapsed:
            self._node_join_elapsed[node_id] = round(max(0.0, now - self._run_t0), 6)
        self._node_t0[node_id] = now

    @state_locked
    def clear_buffers(self) -> None:
        self.history = None
        self.analysis_run = None
        self.variables = RunVariables(self._state_lock)
        self.references = None
        self.loop_vars = {}
        self.sink_buffers.clear()
        self._ma_windows.clear()
        self._run_t0 = None
        self._node_t0.clear()
        self._node_join_elapsed.clear()

    @state_locked
    def invalidate(self, ids):
        self.variables.invalidate(ids)
        for key in list(self._ma_windows):
            if key[0] in ids:
                del self._ma_windows[key]

    @state_locked
    def set_loop_vars(self, values):
        self.loop_vars = dict(values)

    @contextmanager
    def _delivery(self):
        # Keep each fan-out atomic, but never call application code under the lock.
        callbacks = []
        try:
            with self._state_lock:
                yield callbacks
        finally:
            for callback, nid, payload in callbacks:
                callback(nid, payload)

    def push_source(self, source_node_id: str, payload: dict[str, Any], *, live=False) -> None:
        with self._delivery() as callbacks:
            self._push_source(source_node_id, payload, callbacks, live)

    def _push_source(self, source_node_id, payload, callbacks, live):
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
        if not live:
            if self.history:
                self.history.sample(source_node_id)
            if self.analysis_run:
                self.analysis_run.capture(source_node_id, data)
            if self.references:
                self.variables.stage(source_node_id, data, self.references.stream_outputs.get(source_node_id, ()))
            else:
                self.variables.publish(source_node_id, data)
        self._fan_out(source_node_id, data, callbacks, depth=0, live=live)

    def _fan_out(self, node_id: str, data: dict[str, Any], callbacks, depth: int, *, live=False) -> None:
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
            if self.references and dst.kind == "math":
                if dst_id in self.references.step_math or dst_id not in self.references.positions:
                    continue
            self._process_node(dst, forwarded, callbacks, depth + 1, live=live)

    def finish_step(self, event, loop_vars, *, skipped_sources=(), abort=None):
        self.set_loop_vars(loop_vars)
        unavailable = set(skipped_sources)
        timeline = self.history.timeline if self.history else None
        queued = timeline.now() if timeline else None
        for key in self.references.after.get(event, ()):
            # Exit events also schedule parent Math in dependency order.
            if unavailable and not unavailable.isdisjoint(self.references.snapshot[key]["sources"]):
                unavailable.add(key)
                self.invalidate({key})
                continue
            variables = self.variables
            timing = timeline.start("analysis", key, queued, group=self.graph.nodes[key].group_id,
                                    mode="HTTP" if key in self.references.http else "Math") if timeline else None
            try:
                if abort is not None and abort.is_set():
                    raise VariableError("CANCELLED", key)
                spec = self.references.http.get(key)
                if spec:
                    # Acquisition workers have joined. Never wait under the engine lock.
                    run = self.analysis_run
                    if run is None:
                        raise VariableError("ANALYSIS_FAILED", "HTTP 실행 정보 누락")
                    variables.require(spec["source"])
                    values = run.analyze(key, spec)
                    with self._delivery() as callbacks:
                        if run is not self.analysis_run or variables is not self.variables or run.abort.is_set():
                            raise VariableError("CANCELLED", key)
                        variables.publish(key, values)
                        if self.history:
                            self.history.record(key, values, self.loop_vars, callbacks)
                        self._fan_out(key, values, callbacks, depth=0)
                else:
                    with self._state_lock:
                        data = {}
                        fields = {(src, field): variables.resolve(src, field)
                                  for src, field in sorted(self.references.fields[key])}
                        for edge in self.graph.incoming(key):
                            if edge.src_port == "record":
                                data.update(variables.require(edge.src_node))
                            else:
                                data[edge.src_port] = variables.resolve(edge.src_node, edge.src_port)
                        node = self.graph.nodes[key]
                    # Only the frozen inputs are needed during evaluation. Let Hold polls
                    # deliver live samples while the local formula is running.
                    try:
                        computed = eval_math_block(str(node.config.get("expr") or ""), {**data, **loop_vars},
                                                   str(node.config.get("out_name") or "y"),
                                                   resolve=lambda src, field: fields[src, field], abort=abort)
                    except Exception as exc:
                        if self.error_callback:
                            self.error_callback(key, str(exc))
                        raise
                    with self._delivery() as callbacks:
                        if variables is not self.variables or (abort is not None and abort.is_set()):
                            raise VariableError("CANCELLED", key)
                        self._process_node(node, data, callbacks, 0, step=True, computed=computed)
            except Exception as exc:
                if timeline:
                    timeline.error(timing, exc)
                code = variables.fail(key, exc)
                raise VariableError(code, f"{key}: {exc}", node_id=key) from exc
            if timeline:
                timeline.end(timing)

    def _process_node(self, node, data, callbacks, depth, *, live=False, step=False, computed=None):
        if node.kind == "math":
            expr = str(node.config.get("expr") or "")
            out_name = str(node.config.get("out_name") or "y")
            win = max(1, int(node.config.get("window") or 1))
            merged = dict(data)
            trace = self.history.timeline if self.history and not live and not step else None
            timing = trace.start("stream", node.id, group=node.group_id) if trace else None
            try:
                if computed is None:
                    local = data if live else {**data, **self.loop_vars}
                    computed = self.variables.calculate(expr, local, out_name)
                if not computed:
                    raise VariableError("MISSING", node.id)
                for k, v in computed.items():
                    if win > 1:
                        q = self._ma_windows.setdefault((node.id, k), deque(maxlen=win))
                        q.append(v)
                        v = number(sum(q) / len(q), k)
                    merged[k] = v
            except Exception as exc:
                if trace:
                    trace.error(timing, exc)
                if self.error_callback:
                    callbacks.append((self.error_callback, node.id, str(exc)))
                if step:
                    raise
                if not live:
                    if self.references:
                        self.variables.stage_error(node.id, exc)
                    else:
                        self.variables.fail(node.id, exc)
                return
            if not live:
                if self.history:
                    self.history.record(node.id, {k: merged[k] for k in computed}, self.loop_vars, callbacks)
                if self.references and not step:
                    self.variables.stage(node.id, merged)
                else:
                    self.variables.publish(node.id, merged)
            if trace:
                trace.end(timing)
            self._fan_out(node.id, merged, callbacks, depth, live=live)
        elif node.kind == "plot":
            if self.plot_callback is not None:
                callbacks.append((self.plot_callback, node.id, data))
        elif node.kind == "sink":
            clean = {k: v for k, v in data.items() if not k.startswith("_")}
            self.sink_buffers.setdefault(node.id, []).append(clean)

    @state_locked
    def sink_count(self, node_id):
        return len(self.sink_buffers.get(node_id, ()))

    @state_locked
    def sink_rows(self, node_id):
        return list(self.sink_buffers.get(node_id, ()))

    def export_sink_csv(self, sink_node_id: str, out_path: str | os.PathLike[str]) -> Path:
        rows = self.sink_rows(sink_node_id)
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

        rows = self.sink_rows(sink_node_id)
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
