"""Persistence and per-attempt bookkeeping for one Studio workflow run."""
from __future__ import annotations

from contextlib import contextmanager
from copy import deepcopy
from threading import Lock

from .flow_graph import node_device_key
from .store import guard_cleanup, new_run_id
from .timeline import RunTimeline
from .variables import VariableError
from .workflow_snapshot import AnalysisHistory, instrument_info, snapshot


class WorkflowRecord:
    """Own run data separately from device lifetime and scheduling decisions."""

    def __init__(self, store, graph, plan, plan_snapshot, report, *, operator, sim, abort, log):
        self.store = store
        self.graph = graph
        self.operator = operator
        self.warning_scopes = report.warning_scopes
        self.log = log
        self.run_id = new_run_id("studio")
        self.created = False
        self.instruments = {}
        self.raw_sources = plan.references.raw_sources
        self.params = {
            "groups": sum(b.group is not None for b in plan.blocks),
            "hybrid_live": plan.hybrid_live,
            "execution_plan": plan_snapshot,
            "workflow_snapshot": snapshot(graph, sim),
            "bindings": report.bindings,
            "device_roles": {
                alias: {"role": role, "nodes": [n.id for n in report.users.get(alias, [])]}
                for alias, role in report.required_roles.items()
            },
        }
        self.summary = {
            "workflow": graph.name, "nodes_run": 0, "hold_active": [], "free_live": [],
            "node_runs": [], "live_updates": [], "started_batches": [],
        }
        self.timeline = RunTimeline(abort)
        self.history = AnalysisHistory(store, self.run_id, plan.references, log, self.timeline)
        self._attempts = {}
        self._lock = Lock()
        self._series_lock = Lock()

    def device_opened(self, alias, device, limits):
        self.instruments[alias] = instrument_info(device, limits)

    def _create(self, instruments):
        acknowledgements = [dict(item, operator=self.operator) for item in self.warning_scopes]
        self.store.create_run(run_id=self.run_id, recipe="studio_flow", operator=self.operator,
                              note=self.graph.name, params=self.params, instruments=instruments,
                              warnings_ack=acknowledgements)
        self.created = True
        for item in acknowledgements:
            self.store.log_audit(
                event_type="warning_ack", operator=self.operator or "unknown",
                target=f"{self.run_id}:{item['node_id']}:{item['driver']}.{item['param']}",
                old_obj={"limit": item["limit"], "unit": item["unit"]},
                new_obj={**item, "acked": True}, reason=item["label"] or "사용자 경고 숙지 확인",
            )

    def start(self, devices, limits):
        for alias, dev in devices.items():
            if alias not in self.instruments:
                self.device_opened(alias, dev, limits)
        for nid, binding in self.params["bindings"].items():
            key = node_device_key(self.graph.nodes[nid])[0]
            binding["address"] = self.instruments[key]["address"]
        self._create(self.instruments)

    def sample(self, nid, record, *, live, invocation):
        # Persist physical field names before logical mapping. Keep live Hold samples
        # separate from the next acquisition consumed by a postprocessing group.
        stream = f"live:{nid}" if live and nid in self.raw_sources else nid
        seq = self.store.save_sample(self.run_id, stream, record)
        if invocation is not None:
            invocation.setdefault("first_sample", seq)
            invocation["last_sample"] = seq

    def save_rows(self, invocation, rows):
        nid, attempt = invocation["node_id"], invocation["attempt"]
        suffix = f"_{attempt}" if attempt > 1 else ""
        if isinstance(rows, list) and rows:
            columns = list(rows[0])
            values = [[row.get(c, "") for c in columns] for row in rows]
            name = f"{nid}_{invocation['mode']}{suffix}"
            with self._series_lock:
                invocation["series_id"] = self.store.add_series(self.run_id, name, columns, values, stream=nid)
        elif nid in self.raw_sources and "first_sample" in invocation:
            invocation["series_id"] = self.store.seal_stream(self.run_id, nid, f"raw_{nid}{suffix}")

    def invocation(self, nid, loop_vars):
        with self._lock:
            attempt = self._attempts.get(nid, 0) + 1
            self._attempts[nid] = attempt
        return dict(node_id=nid, attempt=attempt, loop_vars=loop_vars, status="started")

    def started(self, invocation, params, *, prepared=None, **metadata):
        invocation.update(params=deepcopy(params), **metadata)
        with self._lock:
            self.summary["node_runs"].append(invocation)
            if prepared is not None:
                prepared.update(attempt=invocation["attempt"], status="started")
                self.summary.setdefault("applied_params", []).append(prepared)

    def completed(self, invocation, prepared=None):
        with self._lock:
            invocation["status"] = "completed"
            self.summary["nodes_run"] += 1
            if prepared is not None:
                prepared["status"] = "completed"

    def hold(self, nid, is_free):
        with self._lock:
            if nid not in self.summary["hold_active"]:
                self.summary["hold_active"].append(nid)
            if is_free and nid not in self.summary["free_live"]:
                self.summary["free_live"].append(nid)

    def interrupted(self, nid, aborted):
        with self._lock:
            for item in reversed(self.summary["node_runs"]):
                if item["node_id"] == nid and item["attempt"] == self._attempts.get(nid):
                    item["status"] = "aborted" if aborted else "failed"
                    break

    def node_error(self, node, exc, loop_vars, cancelled):
        path = []
        group = self.graph.groups.get(node.group_id)
        while group and group.id not in path:
            path.append(group.id)
            group = self.graph.groups.get(group.parent_group_id)
        detail = {
            "group_path": path[::-1], "node_id": node.id, "step": node.step_order,
            "attempt": self._attempts.get(node.id, 1),
            "loop_vars": dict(loop_vars or {}), "type": type(exc).__name__, "message": str(exc),
        }
        if cancelled:
            detail["code"] = "CANCELLED"
        elif isinstance(exc, TimeoutError):
            detail["code"] = "TIMEOUT"
        elif getattr(exc, "code", None):
            detail["code"] = exc.code
        self.summary["cancellation" if cancelled else "failure"] = detail

    @contextmanager
    def branch(self, group, env):
        result = {"group_id": group.id, "expression": group.while_expr, "loop_vars": env}
        self.summary.setdefault("branch_results", []).append(result)
        event = self.timeline.start("branch", group.id, loop_vars=env, expression=group.while_expr)
        try:
            yield result
        finally:
            self.timeline.end(event, result.get("verdict", "failed"), result.get("reason", ""))

    def group_error(self, group_id, exc, loop_vars, cancelled):
        key = "cancellation" if cancelled else "failure"
        detail = self.summary.setdefault(key, {
            "group_path": [], "type": type(exc).__name__, "message": str(exc),
            "loop_vars": dict(loop_vars),
        })
        # Node exceptions already carry the complete owner path.
        if "node_id" not in detail:
            detail["group_path"].insert(0, group_id)
            if cancelled:
                detail["code"] = "CANCELLED"
            elif getattr(exc, "code", None):
                detail["code"] = exc.code

    def run_error(self, exc, aborted):
        if aborted:
            detail = self.summary.pop("failure", None)
            if detail:
                self.summary.setdefault("cancellation", detail)["code"] = "CANCELLED"
        elif isinstance(exc, VariableError):
            detail = self.summary.setdefault("failure", {"code": exc.code, "message": str(exc), "group_path": []})
            if exc.node_id:
                detail["node_id"] = exc.node_id
        self.summary["error"] = f"{type(exc).__name__}: {exc}"

    def log_outcome(self):
        for key, label in (("failure", "실패"), ("cancellation", "중단")):
            if key in self.summary:
                with guard_cleanup(self.run_id, "실행 경로 표시", self.log):
                    detail = self.summary[key]
                    path = [*detail.get("group_path", []), detail.get("node_id", "")]
                    self.log(f"[{label}] {' / '.join(filter(None, path))} · {detail.get('message', detail.get('code'))}")

    def finish(self, status, reason, shutdown, *, resolving, shutdown_results):
        """After safe_off, preserve partial opens and isolate independent write failures."""
        with guard_cleanup(self.run_id, "분석값 기록", self.log):
            self.history.finish()
        with guard_cleanup(self.run_id, "종료 DB 기록", self.log):
            if resolving and shutdown_results:
                self.summary["phase"] = "resolve_devices"
                self._create({k: self.instruments.get(k, {"driver": v[0], "address": v[1]})
                              for k, v in shutdown_results.items()})
            if self.created:
                self.summary["shutdown"] = shutdown
                self.summary["analysis_count"] = self.history.seq
                self.store.finish_run(self.run_id, status, self.summary, log=self.log, workflow=True)
        if self.created:
            with guard_cleanup(self.run_id, "타임라인 기록", self.log):
                self.store.save_timeline(self.run_id, self.timeline.finish(status, self.summary, reason))
