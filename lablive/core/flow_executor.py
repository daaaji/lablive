"""Workflow device ownership, ordered execution, live polling and shutdown."""
from __future__ import annotations

import math
import os
import threading
import time
from collections import Counter
from contextlib import contextmanager
from copy import deepcopy
from typing import TYPE_CHECKING, Any, Callable

from .bus import bus_key
from .flow_engine import FlowEngine
from .driver import safe_off_result, safe_off_status_label
from .flow_graph import FlowGraph, FlowNode, _apply_loop_vars, _parse_for_values, node_device_key
from .flow_plan import PlanBlock
from .flow_record import WorkflowRecord
from .flow_validation import validated_plan
from .http_analysis import AnalysisRun
from .stability import StabilityMonitor, WhileLimitReached
from .variables import VariableError

if TYPE_CHECKING:
    from .bench import EstopRequest


def _dev_key_driver(dev_key: str) -> str:
    return dev_key.split("@", 1)[0]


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
        self.last_shutdown: dict[str, str] = {}
        self.last_status = None
        self._output_state: dict[str, bool] = {}
        # Serialize a device's toggles and Hold registration, never ESTOP or unrelated buses.
        self._output_locks: dict[str, threading.RLock] = {}
        self._hold_nodes: dict[str, tuple[str, Any, dict[str, Any], dict[str, Any]]] = {}
        self._live_updates = None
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
                    self._output_locks.clear()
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

        if self.engine.references and node_id in self.engine.references.parameters:
            return False, "동적 설정이 있는 노드는 다음 실행에서 다시 계산합니다."
        with self._dev_lock:
            entry = self._hold_nodes.get(node_id) or self._free_live_nodes.get(node_id)
            if entry is None:
                return False, "실행 중인 라이브 노드가 아닙니다"
            dev_key, mode, _old_params, meta = entry
            updates = self._live_updates
            dev = self._active_devices.get(dev_key)
        drv_name = _dev_key_driver(dev_key)
        if dev is None:
            return False, f"연결된 장비 없음: {dev_key}"

        try:
            params = mode.resolve_params(new_params)
            checks = mode.safety_checks(params, drv_name)
            report = SafetyGate.evaluate(checks, self.limits.data)
        except (KeyError, TypeError, ValueError, OverflowError) as exc:
            return False, str(exc)
        if report.hard_violations:
            msg = "; ".join(v.message() for v in report.hard_violations)
            return False, f"절대 상한 초과로 실시간 적용 거부: {msg}"
        if report.warnings:
            return False, "; ".join(w.message() for w in report.warnings)

        new_meta = dict(meta)
        with self._dev_lock:
            if (self._estop_active or not self._manual_control_ready
                    or self._active_devices.get(dev_key) is not dev):
                return False, "정지 중이거나 실행이 종료되었습니다."
        if not mode.update_live(dev, params, new_meta):
            return False, "이 모드는 실시간 설정 변경을 지원하지 않습니다."

        with self._dev_lock:
            if updates is not self._live_updates:
                return False, "실행이 종료되었습니다."
            if updates is not None:
                updates.append({"node_id": node_id, "device": dev_key, "params": deepcopy(params)})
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
            dev = self._active_devices.get(dev_key)
            if not self._manual_control_ready or dev is None:
                return False
            lock = self._output_locks.setdefault(dev_key, threading.RLock())
        with lock:
            return self._toggle_output(dev_key, dev, on)

    def _toggle_output(self, dev_key, dev, on):
        with self._dev_lock:
            if (not self._manual_control_ready or (on and self._estop_active)
                    or self._active_devices.get(dev_key) is not dev):
                return False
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
            self._paused_drivers[dev_key] += 1
            if not on:
                self._output_state[dev_key] = False

        try:
            if on:
                restored_msg = ""
                if hold_entries:
                    _nid, mode, params, meta = hold_entries[0]
                    restored_msg = mode.restore_output(dev, params, meta)
                # Restoration can span several I/O calls. The bus latch also
                # rejects a submission racing the final check.
                with self._dev_lock:
                    if (self._estop_active or not self._manual_control_ready
                            or self._active_devices.get(dev_key) is not dev):
                        return False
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

            try:
                result = safe_off_result(dev, dev.safe_off(reason="user_toggle_off"))
            except Exception:
                self._notify_output(dev_key, None)
                for nid in hold_nids:
                    self._set_status(nid, "OFF 미확인")
                raise
            with self._dev_lock:
                if not self._manual_control_ready or self._active_devices.get(dev_key) is not dev:
                    return False
                self._output_state[dev_key] = False
            label = safe_off_status_label(result)
            self._notify_output(dev_key, False if result == "verified_off" else None)
            for nid in hold_nids:
                self._set_status(nid, f"{label} (수동 토글)")
            self.log(f"  [토글 OFF] {dev_key} {label}")
            return False
        finally:
            with self._dev_lock:
                if self._active_devices.get(dev_key) is dev:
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
        poll_interval_s: float = 0.2,
    ) -> tuple[str, dict[str, Any], str]:
        from .bench import resolve_devices
        from .bus import BusManager
        from .identity import MappingError
        from .store import guard_cleanup
        from .binding import check_bindings, check_mode
        from .modes import ModeContext
        from .safety import HardLimitError, WarningAckRequiredError

        self.last_shutdown = {}
        self.last_status = None
        if not math.isfinite(poll_interval_s) or poll_interval_s <= 0:
            raise ValueError("폴링 주기는 유한한 양수여야 합니다.")
        graph = deepcopy(self.graph)
        evt = abort_event if abort_event is not None else threading.Event()
        plan, snapshot = validated_plan(graph, self.mode_reg, hybrid_live=hybrid_live, expected_plan=expected_plan)

        report = check_bindings(graph, plan, self.drv_reg, self.mode_reg, self.limits,
                                sim=sim, recipe_registry=recipe_registry)

        # 2) 필요한 장비 역할 수집 후 공유 BusManager로 1회 오픈 (주소별 독립 dev_key)
        req_roles = report.required_roles
        users = report.users

        bindings = {}
        expected_drivers = {}
        for nid, binding in report.bindings.items():
            key = node_device_key(graph.nodes[nid])[0]
            expected_drivers[key] = binding["driver"]
            if binding["address"]:
                bindings[key] = f"{binding['driver']}@{binding['address']}"

        if report.errors:
            for nid, message in report.errors.items():
                self._set_status(nid, message)
            error_type = HardLimitError if report.hard_limit else RuntimeError
            raise error_type("\n".join(f"{nid}: {msg}" for nid, msg in report.errors.items()))

        def check_mapping(preview):
            for node, recipe, params in report.deferred_recipes:
                try:
                    report.check_source(node, recipe, params, preview, self.limits)
                except (HardLimitError, KeyError, TypeError, ValueError, OverflowError) as exc:
                    self._set_status(node.id, str(exc))
                    raise
            if report.warnings and not ack_warnings:
                for scope in report.warning_scopes:
                    self._set_status(scope["node_id"], "경고 확인 필요")
                raise WarningAckRequiredError("경고 기준 초과:\n  - " + "\n  - ".join(report.warnings))

        if not report.deferred_recipes:
            check_mapping({})

        bm = BusManager()
        journal = WorkflowRecord(self.store, graph, plan, snapshot, report, operator=operator,
                                 sim=sim, abort=evt, log=self.log)
        timeline = journal.timeline
        bm.timeline = timeline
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
        run_id = journal.run_id
        status = "failed"
        summary = journal.summary
        original_graph = self.engine.graph
        resolving = False
        poll_stop = threading.Event()
        stability = StabilityMonitor()
        poll_thread: threading.Thread | None = None
        failure_lock = threading.Lock()
        failures: list[tuple[str, BaseException]] = []

        def _record_failure(node: FlowNode, exc: BaseException, loop_vars=None) -> None:
            with failure_lock:
                if failures or "cancellation" in summary:
                    return
                cancelled = evt.is_set()
                journal.node_error(node, exc, loop_vars, cancelled)
                if cancelled:
                    return
                failures.append((node.id, exc))
                evt.set()
            # The other nodes in this batch may still have outstanding commands.
            with self._dev_lock:
                self._manual_control_ready = False
            bm.emergency_cancel_all(latch=True)

        def _emit(nid: str, record: dict[str, Any], *, live=False, invocation=None):
            journal.sample(nid, record, live=live, invocation=invocation)
            mapping = report.bindings.get(nid, {}).get("output_map")
            if mapping:
                # Read all aliases from the original sample, including swapped names.
                raw = record
                record = {k: v for k, v in raw.items() if k not in mapping}
                record.update({k: raw[v] for k, v in mapping.items() if v in raw})
            if not evt.is_set() and not poll_stop.is_set():
                self.engine.push_source(nid, record, live=live)
            return record

        def _wait_for_stability(ctx):
            source = ctx.params["source_id"]
            with self._dev_lock:
                if source not in self._hold_nodes:
                    raise RuntimeError(f"활성 Hold 센서 없음: {source}")
            decision = timeline.start("branch", ctx.node_id, expression=f"{source}.{ctx.params['field']}")
            try:
                value = stability.wait(ctx)
            except Exception as exc:
                timeline.error(decision, exc)
                raise
            timeline.end(decision, "CONDITION_MET")
            return value

        def _on_device_open(alias: str, dev: Any) -> None:
            with self._dev_lock:
                self._active_devices[alias] = dev
                # Missing means no decision yet. False is a manual OFF, even before registration.
                self._output_state.pop(alias, None)
                self._output_locks[alias] = threading.RLock()
                opened_aliases.append(alias)
            journal.device_opened(alias, dev, self.limits)

        try:
            if already_estopped:
                bm.emergency_cancel_all(latch=True)
                status = "aborted"
                raise RuntimeError("실행 중단 요청됨")
            resolving = True
            devices = resolve_devices(
                before_open=check_mapping if report.deferred_recipes else None,
                required_roles=req_roles,
                expected_drivers=expected_drivers,
                operator=operator,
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
            journal.start(devices, self.limits)
            with self._dev_lock:
                self._live_updates = summary["live_updates"]
                self._manual_control_ready = not (evt.is_set() or self._estop_active)

            def _wait_interruptible(seconds: float) -> None:
                dur = min(0.05, seconds) if sim else seconds
                end = time.monotonic() + max(0.0, dur)
                while time.monotonic() < end:
                    if evt.is_set():
                        raise RuntimeError("실행 중단 요청됨")
                    evt.wait(timeout=min(0.05, end - time.monotonic()))

            @contextmanager
            def _hold_activation(key, dev):
                # Only serialize the ON command. Setup, settling and sampling must not block OFF.
                with self._dev_lock:
                    lock = self._output_locks[key]
                with lock:
                    with self._dev_lock:
                        if (evt.is_set() or not self._manual_control_ready
                                or self._active_devices.get(key) is not dev):
                            raise RuntimeError("실행 중단 요청됨")
                        if self._output_state.get(key) is False:
                            raise RuntimeError(f"{key}: 수동 OFF로 Hold 출력 시작 차단")
                    yield

            def _check_scope(node, params, safety, **operation):
                if safety.hard_violations:
                    raise HardLimitError("; ".join(v.message() for v in safety.hard_violations))
                for warning in safety.warnings:
                    scope = dict(node_id=node.id, params=params, **operation, **vars(warning))
                    if not ack_warnings or scope not in report.warning_scopes:
                        raise WarningAckRequiredError(warning.message())

            def _run_node(n: FlowNode, loop_vars: dict[str, Any] | None = None, is_free: bool = False,
                          prepared: dict[str, Any] | None = None) -> None:
                if evt.is_set():
                    raise RuntimeError("실행 중단 요청됨")
                invocation = journal.invocation(n.id, _expression_vars(loop_vars))
                self.engine.mark_node_start(n.id)
                if n.kind in ("instrument", "control"):
                    dev_key, drv_name, _addr = node_device_key(n)
                    mode_name = str(n.config.get("mode") or "")
                    mode = self.mode_reg.get(drv_name, mode_name)
                    if prepared is not None:
                        if (dev_key, mode_name) != (prepared["device"], prepared["mode"]):
                            raise RuntimeError("검사 이후 동적 설정 대상이 변경되었습니다.")
                        params = prepared["params"].copy()
                    else:
                        raw_p = _apply_loop_vars(dict(n.config.get("params") or {}), loop_vars or {})
                        params = mode.resolve_params(raw_p)
                    dev_obj = None if drv_name == "control" else devices.get(dev_key)
                    spec = dev_obj.spec if dev_obj is not None else None
                    safety = check_mode(mode, params, drv_name, spec, self.limits)
                    _check_scope(n, params, safety, mode=mode_name)
                    mctx = ModeContext(
                        node_id=n.id,
                        driver=dev_obj,
                        params=params,
                        emit=lambda rec, nid=n.id: _emit(nid, rec, invocation=invocation),
                        wait_for_stability=_wait_for_stability,
                        hold_output_guard=lambda: _hold_activation(dev_key, dev_obj),
                        set_status=lambda txt, nid=n.id: self._set_status(nid, txt),
                        abort_event=evt,
                        log=self.log,
                        sim=sim,
                    )
                    mctx.check_abort()
                    journal.started(invocation, params, prepared=prepared, device=dev_key, mode=mode_name, stream=n.id)
                    res = mode.run(mctx)
                    journal.completed(invocation, prepared)
                    if res.get("hold"):
                        journal.hold(n.id, is_free)
                        with self._dev_lock:
                            lock = self._output_locks[dev_key]
                        with lock:
                            with self._dev_lock:
                                if evt.is_set() or not self._manual_control_ready:
                                    raise RuntimeError("실행 중단 요청됨")
                                entry = (dev_key, mode, params, dict(res))
                                self._hold_nodes[n.id] = entry
                                if is_free:
                                    self._free_live_nodes[n.id] = entry
                                initial = dev_key not in self._output_state
                                on = self._output_state.setdefault(dev_key, True)
                            if initial:
                                self._notify_output(dev_key, True)
                            elif not on:
                                self._set_status(n.id, "출력 OFF (수동 토글)")
                    journal.save_rows(invocation, res.get("rows"))
                elif n.kind == "source" and recipe_registry is not None:
                    rec = recipe_registry.create(str(n.config.get("recipe") or ""))
                    from .recipe import RunContext, check_recipe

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
                        stream_prefix=f"{n.id}_", data_refs=[],
                    )
                    safety = check_recipe(rec, rctx.params, devices, self.limits)
                    _check_scope(n, rctx.params, safety, recipe=rec.name)
                    self._set_status(n.id, "실행 중...")
                    rctx.check_abort()
                    journal.started(invocation, rctx.params, recipe=n.config["recipe"],
                                    stream_prefix=rctx.stream_prefix, data_refs=rctx.data_refs)
                    rec.run(rctx)
                    self._set_status(n.id, "완료")
                    journal.completed(invocation)

            while_indices = []

            def _expression_vars(loop_vars):
                # While counters belong to expressions only, never device parameters.
                local = dict(loop_vars or {})
                if while_indices:
                    local["iter_idx"] = while_indices[-1]
                return local

            def _run_batch(batch: list[FlowNode], loop_vars: dict[str, Any] | None = None, is_free: bool = False) -> None:
                if evt.is_set():
                    raise RuntimeError("실행 중단 요청됨")
                self.engine.set_loop_vars(_expression_vars(loop_vars))
                queued = timeline.now()
                # Check the whole batch before any sibling can start an output.
                prepared = {}
                for node in batch:
                    dep = node.config.get("depends_on")
                    try:
                        if dep:
                            self.engine.variables.require(dep)
                        binding = plan.references.parameters.get(node.id)
                        if binding:
                            if binding.target != tuple(node.config.get(k) for k in ("driver", "address", "mode")):
                                raise ValueError("실행 중 동적 설정 대상이 변경되었습니다.")
                            device, driver, _ = node_device_key(node)
                            mode = self.mode_reg.get(driver, node.config["mode"])
                            raw = _apply_loop_vars(binding.base, loop_vars or {})
                            params, inputs = binding.resolve(self.engine.variables, raw, mode, driver,
                                                             self.drv_reg.get(driver), self.limits)
                            prepared[node.id] = dict(node_id=node.id, device=device, mode=mode.name,
                                                     loop_vars=_expression_vars(loop_vars),
                                                     inputs=inputs, params=params)
                    except VariableError as exc:
                        timeline.error(timeline.start("preflight", node.id, queued), exc)
                        _record_failure(node, exc, loop_vars)
                        raise
                    except (ValueError, TypeError, ArithmeticError, KeyError) as exc:
                        error = VariableError("INVALID_PARAMETER", f"{node.id}: {exc}", node_id=node.id)
                        timeline.error(timeline.start("preflight", node.id, queued), error)
                        _record_failure(node, error, loop_vars)
                        raise error from exc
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
                            with timeline.track("node", node.id, queued_us=queued, group=node.group_id,
                                                mode=node.config.get("mode") or node.config.get("recipe"),
                                                loop_vars=_expression_vars(loop_vars)):
                                _run_node(node, loop_vars=loop_vars, is_free=is_free, prepared=prepared.get(node.id))
                        except BaseException as e:  # noqa: BLE001
                            journal.interrupted(node.id, evt.is_set())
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
                        if isinstance(exc, (HardLimitError, WarningAckRequiredError)):
                            raise exc
                        if not failures and evt.is_set():
                            raise RuntimeError(f"노드 '{nid}' 실행 중단: {exc}") from exc
                        raise RuntimeError(f"노드 '{nid}' 실패: {exc}") from exc
                finally:
                    # Also release reservations if a worker could not be started.
                    for node_id in list(pauses):
                        _release(node_id)

                if not evt.is_set():
                    self.engine.variables.commit_batch()
                    _finish_step(("batch", batch[0].id), _expression_vars(loop_vars))

            def _poll_once_dict(
                items_dict: list[tuple[str, tuple[str, Any, dict[str, Any], dict[str, Any]]]],
                scheduled_us: int,
            ) -> None:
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
                        timing.setdefault("sample_us", timeline.now())
                        record = _emit(_nid, record, live=True)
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
                        with timeline.track("poll", nid, mode=mode.name, bus=bus_key(dev.address),
                                            scheduled_us=scheduled_us,
                                            period_us=round(live_poll_dt * 1_000_000)) as timing:
                            mode.poll_once(poll_ctx, meta, is_on=is_on)
                    except Exception as exc:
                        _record_failure(graph.nodes[nid], exc)
                        if threading.current_thread() is poll_thread:
                            return
                        raise

            verdicts = {}

            def _selected(grp, loop_vars):
                if grp.loop_kind == "else":
                    source = plan.references.else_sources[grp.id]
                    verdict = verdicts.pop(source)
                    timeline.end(timeline.start("branch", grp.id), verdict, f"Else ← {source}")
                    return verdict == "FAIL"
                if grp.loop_kind != "if":
                    return True
                env = _expression_vars(loop_vars)
                with journal.branch(grp, env) as result:
                    try:
                        value = self.engine.variables.evaluate(grp.while_expr.strip(), env)
                        result["verdict"] = "PASS" if value else "FAIL"
                    except VariableError as exc:
                        result.update(verdict="PENDING" if exc.code == "MISSING" else exc.code, reason=str(exc))
                        if exc.code != "MISSING":
                            raise
                verdicts[grp.id] = result["verdict"]
                self.log(f"[If] {grp.title}: {result['verdict']}")
                return result["verdict"] == "PASS"

            def _exec_group(block: PlanBlock, loop_vars: dict[str, Any]) -> None:
                grp = block.group
                assert grp is not None
                group_time = timeline.start("group", grp.id, mode=grp.loop_kind, title=grp.title)
                try:
                    self.engine.invalidate(plan.references.owned[grp.id])
                    if evt.is_set():
                        raise RuntimeError("실행 중단 요청됨")
                    selected = _selected(grp, loop_vars)
                    if selected:
                        _run_group(block, loop_vars)
                    else:
                        summary.setdefault("skipped_groups", []).append(grp.id)
                        self.log(f"[건너뜀] {grp.title}")
                    if not evt.is_set():
                        _finish_step(("exit", grp.id), _expression_vars(loop_vars),
                                     skipped_sources=() if selected else plan.references.owned[grp.id])
                    timeline.end(group_time, "aborted" if evt.is_set() else "completed" if selected else "skipped")
                except Exception as exc:
                    if failures:
                        timeline.end(group_time, "failed", str(exc))
                    else:
                        timeline.error(group_time, exc)
                        journal.group_error(grp.id, exc, loop_vars, evt.is_set())
                    raise

            def _run_group(block: PlanBlock, loop_vars: dict[str, Any]) -> None:
                grp = block.group
                assert grp is not None
                if not block.items and not plan.references.after.get(("enter", grp.id)):
                    return

                def _run_body(cur_vars: dict[str, Any]) -> None:
                    self.engine.invalidate(plan.references.owned[grp.id])
                    _finish_step(("enter", grp.id), _expression_vars(cur_vars))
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
                        env = {**loop_vars, "iter_idx": float(idx)}
                        decision = timeline.start("branch", grp.id, expression=expr, loop_vars=env)
                        try:
                            continuing = not expr or bool(self.engine.variables.evaluate(
                                expr, env, plan.references.aliases.get(grp.id, {})))
                        except Exception as exc:
                            timeline.error(decision, exc)
                            raise
                        outcome = "CONDITION_MET" if not continuing else "LIMIT_REACHED" if idx > max_it else "CONTINUE"
                        timeline.end(decision, outcome)
                        if not continuing or idx > max_it:
                            summary.setdefault("while_results", []).append({
                                "group_id": grp.id, "iterations": idx - 1, "outcome": outcome,
                            })
                            if continuing:
                                raise WhileLimitReached(f"LIMIT_REACHED: {grp.title} · {max_it}회 후에도 반복 조건 참")
                            self.log(f"  [While 종료] {grp.title}: CONDITION_MET ({idx - 1}회)")
                            break
                        self.log(f"\n=== 그룹 [{grp.title}] While ({idx}/{max_it}) ===")
                        while_indices.append(float(idx))
                        try:
                            _run_body(dict(loop_vars))
                        finally:
                            while_indices.pop()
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
            analysis = AnalysisRun(plan.references.http, run_id, evt, summary) if plan.references.http else None
            self.engine.graph = graph
            self.engine.start_run_clock(plan.references, analysis_run=analysis, history=journal.history)

            live_poll_dt = max(0.01, float(keep_alive_poll_s if keep_alive_poll_s is not None else poll_interval_s))
            poll_free = threading.Event()
            analysis_poll_due = None
            poll_cycle = threading.Lock()

            def _ensure_polling():
                nonlocal poll_thread
                if poll_thread is None:
                    poll_thread = threading.Thread(target=_bg_poll, daemon=True)
                    poll_thread.start()

            def _finish_step(event, env, *, skipped_sources=()):
                nonlocal analysis_poll_due
                keys = plan.references.after.get(event)
                if not keys:
                    self.engine.set_loop_vars(env)
                    return
                with self._dev_lock:
                    monitor = any(mode.supports_poll for _, mode, _, _ in self._hold_nodes.values())
                if monitor:
                    _ensure_polling()
                    with self._dev_lock:
                        # A bus-release wake belongs to the preceding measurement.
                        # It must not request an immediate extra analysis sample.
                        analysis_poll_due = time.monotonic() + live_poll_dt
                try:
                    self.engine.finish_step(event, env, skipped_sources=skipped_sources, abort=evt)
                finally:
                    if monitor:
                        with self._dev_lock:
                            analysis_poll_due = None
                # On success drain the last poll before reserving a bus. On failure
                # go directly to cancellation and shutdown, even if a poll is blocked.
                if monitor:
                    while not evt.is_set():
                        if poll_cycle.acquire(timeout=0.05):
                            poll_cycle.release()
                            break
                if evt.is_set():
                    raise VariableError("CANCELLED", keys[-1], node_id=keys[-1])

            def _bg_poll() -> None:
                nonlocal analysis_poll_due
                while not poll_stop.is_set() and not evt.is_set():
                    delay = live_poll_dt
                    with self._dev_lock:
                        if analysis_poll_due is not None:
                            delay = max(0.0, analysis_poll_due - time.monotonic())
                    scheduled_us = timeline.now() + round(delay * 1_000_000)
                    if stability.wake.wait(delay):
                        # A newly subscribed waiter or released bus can request an earlier cycle.
                        scheduled_us = min(scheduled_us, timeline.now())
                    stability.wake.clear()
                    if poll_stop.is_set() or evt.is_set():
                        break
                    with poll_cycle:
                        sources = stability.sources()
                        with self._dev_lock:
                            if poll_free.is_set():
                                sources.update(self._free_live_nodes)
                            analysis_due = analysis_poll_due is not None and time.monotonic() >= analysis_poll_due
                            if analysis_due:
                                sources.update(nid for nid, (_, mode, _, _) in self._hold_nodes.items()
                                               if mode.supports_poll)
                            items = [(nid, entry) for nid, entry in self._hold_nodes.items() if nid in sources]
                        _poll_once_dict(items, scheduled_us)
                        if analysis_due:
                            with self._dev_lock:
                                if analysis_poll_due is not None:
                                    analysis_poll_due = time.monotonic() + live_poll_dt

            if snapshot["wait_until"]:
                _ensure_polling()

            for block in plan.blocks:
                if block.group is not None:
                    _exec_group(block, {})
                    continue
                _finish_step(("enter", None), {})
                for _, batch in block.batches():
                    _run_batch(batch, is_free=True)

                if hybrid_live and self._free_live_nodes and not evt.is_set():
                    poll_free.set()
                    _ensure_polling()

            if hybrid_live:
                # 3d) 그룹 완료 후 자유 상시 노드 또는 수동 유지가 있으면 중단까지 계속 유지
                stay_alive = bool(self._free_live_nodes) or (
                    keep_alive_poll_s is not None and keep_alive_poll_s > 0 and bool(self._hold_nodes)
                )
                if stay_alive and not evt.is_set():
                    self.log("[상시 유지] 중단(■) 전까지 자유/Hold 노드 실시간 모니터링 활성")
                    while not evt.is_set():
                        scheduled_us = timeline.now() + round(live_poll_dt * 1_000_000)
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
                                _poll_once_dict(grp_hold, scheduled_us)
            else:
                if keep_alive_poll_s is not None and keep_alive_poll_s > 0 and self._hold_nodes and not evt.is_set():
                    poll_dt = max(0.01, float(keep_alive_poll_s))
                    self.log("[수동 유지] 중단(■) 전까지 실시간 모니터링 및 출력 토글 활성")
                    while not evt.is_set():
                        scheduled_us = timeline.now() + round(poll_dt * 1_000_000)
                        if evt.wait(timeout=poll_dt):
                            break
                        with self._dev_lock:
                            hold_items = list(self._hold_nodes.items())
                        _poll_once_dict(hold_items, scheduled_us)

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
                if isinstance(cause, (HardLimitError, WarningAckRequiredError)):
                    raise cause
                if e is not cause and e.__cause__ is not cause:
                    raise RuntimeError(summary["error"]) from cause
                raise
            if evt.is_set() or isinstance(e, KeyboardInterrupt):
                status = "aborted"
            journal.run_error(e, aborted=status == "aborted")
            raise
        finally:
            with self._dev_lock:
                self._manual_control_ready = False
            bm.emergency_cancel_all(latch=True)
            poll_stop.set()
            stability.wake.set()
            if poll_thread is not None:
                poll_thread.join(timeout=2.0)
            if status == "aborted":
                summary.setdefault("cancellation", {}).setdefault("code", "CANCELLED")
                self.engine.variables.stop("CANCELLED")
            elif status == "failed":
                self.engine.variables.stop(summary.get("failure", {}).get("code", "FAILED"))
            # 전체 워크플로우 종료/오류/중단 시 Hold 장비 포함 모든 장비 단일 소유 safe_off() 후 종료
            with self._dev_lock:
                self._live_updates = None
                final_reason = "estop" if self._estop_active else status
                hold_dev_by_nid = {nid: dkey for nid, (dkey, _, _, _) in self._hold_nodes.items()}
            shutdown_time = timeline.start("shutdown", final_reason)
            self._shutdown_active_devices(reason=final_reason, close_after=True)
            with self._shutdown_lock:
                status_by_alias = {
                    alias: st for alias, (_dn, _ad, st) in shutdown_results.items()
                }
            self.last_shutdown = status_by_alias
            self.last_status = status
            uncertain = [key for key in opened_aliases
                         if status_by_alias.get(key) not in ("verified_off", "passive")]
            timeline.end(shutdown_time, "unverified" if uncertain else "completed", ", ".join(uncertain))
            for alias in opened_aliases:
                st = status_by_alias.get(alias, "unverified")
                with guard_cleanup(run_id, f"{alias} 출력 상태 표시", self.log):
                    self._notify_output(alias, False if st == "verified_off" else None)
            for nid in summary.get("hold_active", []):
                alias = hold_dev_by_nid.get(nid)
                st = status_by_alias.get(alias, "unverified") if alias else "unverified"
                with guard_cleanup(run_id, f"{nid} 노드 상태 표시", self.log):
                    self._set_status(nid, "OFF (safe_off)" if st == "verified_off" else
                                     "출력 없음" if st == "passive" else "OFF 미확인")
            journal.log_outcome()
            self.engine.graph = original_graph
            self.engine.history = None
            journal.finish(status, final_reason, status_by_alias, resolving=resolving,
                           shutdown_results=shutdown_results)
