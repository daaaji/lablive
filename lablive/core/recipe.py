"""측정 레시피 엔진: 파라미터 선언, 동적 플러그인 로더, 안전 게이트 및 자동 safe_off() 실행 컨텍스트."""
from __future__ import annotations

import importlib
import importlib.util
import math
import os
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable

from .bench import EstopRequest, resolve_devices
from .bus import BusCancelledError, BusManager
from .driver import BaseDriver, DriverRegistry
from .safety import HardLimitError, LimitsStore, SafetyCheck, SafetyGate, WarningAckRequiredError
from .store import LabStore, guard_cleanup, new_run_id


@dataclass
class Param:
    name: str
    type: type = str
    default: Any = None
    help: str = ""
    required: bool = False
    choices: list[Any] | None = None
    unit: str | None = None


def coerce_param(spec: Param, raw: Any) -> Any:
    if raw is None:
        if getattr(spec, "required", True):
            raise ValueError(f"필수 파라미터 '{spec.name}' 누락")
        return spec.default
    if spec.type is bool:
        if isinstance(raw, bool):
            val = raw
        else:
            s = str(raw).strip().lower()
            if s in ("1", "true", "yes", "y", "on"):
                val = True
            elif s in ("0", "false", "no", "n", "off"):
                val = False
            else:
                raise ValueError(f"파라미터 '{spec.name}'는 bool이어야 함 (입력: {raw!r})")
    else:
        val = spec.type(raw)
    if isinstance(val, float) and not math.isfinite(val):
        raise ValueError(f"{spec.name}: 유한한 설정값이 필요합니다.")
    if spec.choices and val not in spec.choices:
        raise ValueError(f"파라미터 '{spec.name}' 값은 {spec.choices} 중 하나여야 함 (입력: {val!r})")
    return val


class RunAbortedError(RuntimeError):
    """사용자가 실행 중단(abort_event)을 요청했을 때 발생."""


@dataclass
class SeriesBuffer:
    """각 행을 먼저 기록하고 측정이 끝나면 하나의 결과표로 확정한다."""
    ctx: RunContext
    name: str
    columns: list[str]
    rows: list[list[Any]] = field(default_factory=list)

    def append(self, row: list[Any]) -> None:
        if len(row) != len(self.columns):
            raise ValueError(f"{self.name}: 열 수와 측정값 수가 다릅니다.")
        self.ctx.checkpoint(self.name, dict(zip(self.columns, row)))
        self.rows.append(row)

    def save(self) -> int:
        return self.ctx.add_series(self.name, self.columns, self.rows)


@dataclass
class RunContext:
    run_id: str
    recipe: Recipe
    devices: dict[str, BaseDriver]
    params: dict[str, Any]
    store: LabStore
    registry: DriverRegistry
    sim: bool = False
    log: Callable[[str], None] = print
    summary: dict[str, Any] = field(default_factory=dict)
    abort_event: threading.Event = field(default_factory=threading.Event)
    prompt_callback: Callable[[str], bool] | None = None
    emit_callback: Callable[[str, dict[str, Any]], None] | None = None
    conditions: dict[str, Any] = field(default_factory=dict)
    operator: str = ""
    note: str = ""
    _runner: RecipeRunner | None = None
    _recipe_registry: RecipeRegistry | None = None
    _step_counter: int = 0
    _approved_limits: frozenset = frozenset()
    stream_prefix: str = ""
    data_refs: list[dict[str, Any]] | None = None

    def series_buffer(self, name: str, columns: list[str]) -> SeriesBuffer:
        return SeriesBuffer(self, name, columns)

    def checkpoint(self, name: str, data: dict[str, Any]) -> None:
        self.store.save_sample(self.run_id, self.stream_prefix + name, data)

    def add_series(self, name: str, columns: list[str], rows: list[list[Any]]) -> int:
        sid = self.store.add_series(self.run_id, name, columns, rows, stream=self.stream_prefix + name)
        if self.data_refs is not None:
            self.data_refs.append({"kind": "series", "id": sid, "name": name})
        return sid

    def add_waveform(
        self,
        name: str,
        x: list[float],
        y: list[float],
        x_label: str = "x",
        y_label: str = "y",
        meta: dict[str, Any] | None = None,
    ) -> int:
        wid = self.store.add_waveform(self.run_id, name, x, y, x_label=x_label, y_label=y_label, meta=meta)
        if self.data_refs is not None:
            self.data_refs.append({"kind": "waveform", "id": wid, "name": name})
        return wid

    def emit(self, topic: str, data: dict[str, Any], *, stream: str | None = None,
             already_saved: bool = False) -> None:
        """실시간 시각화/노드 파이프라인(Studio)으로 Row 또는 Frame 데이터를 전달."""
        if not already_saved:
            self.checkpoint(stream or topic, data)
        if self.emit_callback is not None:
            payload = dict(data)
            if self.conditions:
                payload.setdefault("_conditions", dict(self.conditions))
            self.emit_callback(topic, payload)

    def check_abort(self) -> None:
        if self.abort_event.is_set():
            raise RunAbortedError("실행 중단 요청됨")

    def wait(self, seconds: float, label: str = "") -> None:
        """중단 요청(abort_event)에 즉시 반응하는 안정화 대기."""
        dur = max(0.0, float(seconds))
        if label:
            self.log(f"[대기] {label} ({dur:g}s)")
        end = time.monotonic() + dur
        while True:
            self.check_abort()
            rem = end - time.monotonic()
            if rem <= 0:
                return
            self.abort_event.wait(timeout=min(0.05, rem))

    def wait_until(
        self,
        read_fn: Callable[[], Any],
        predicate: Callable[[Any], bool],
        stable_for_s: float = 0.0,
        timeout_s: float = 300.0,
        poll_s: float = 0.5,
        label: str = "",
    ) -> Any:
        """조건(predicate)이 stable_for_s 동안 연속으로 참이 될 때까지 대기."""
        if label:
            self.log(f"[조건 대기] {label} (유지 {stable_for_s:g}s, 제한 {timeout_s:g}s)")
        start = time.monotonic()
        stable_since: float | None = None
        last_val: Any = None
        while True:
            self.check_abort()
            last_val = read_fn()
            now = time.monotonic()
            if predicate(last_val):
                if stable_since is None:
                    stable_since = now
                if now - stable_since >= stable_for_s:
                    return last_val
            else:
                stable_since = None
            if now - start >= timeout_s:
                raise TimeoutError(f"조건 대기 시간 초과({timeout_s:g}s): {label or last_val!r}")
            rem = timeout_s - (now - start)
            self.abort_event.wait(timeout=min(max(0.01, float(poll_s)), max(0.01, rem)))

    def prompt_user(self, message: str) -> bool:
        """광원 변경·시료 교체 등 사용자 확인이 필요한 단계."""
        self.check_abort()
        if self.prompt_callback is not None:
            return bool(self.prompt_callback(message))
        self.log(f"[사용자 확인 필요] {message}")
        return False

    def call_recipe(
        self,
        recipe_name: str,
        raw_params: dict[str, Any] | None = None,
        conditions: dict[str, Any] | None = None,
        device_map: dict[str, BaseDriver] | None = None,
        ack_warnings: bool = False,
    ) -> dict[str, Any]:
        """현재 회차의 하위 단계(자식 run)로 다른 레시피를 실행한다.

        - 기존 연결된 장비를 재사용하며 BusManager/장비를 닫지 않는다.
        - 안전 검증(절대 상한은 항상 차단)과 DB 회차/감사 기록을 수행한다.
        """
        self.check_abort()
        if self._runner is None or self._recipe_registry is None:
            raise RuntimeError("call_recipe는 RecipeRunner 컨텍스트 안에서만 사용할 수 있음")
        sub_recipe = self._recipe_registry.create(recipe_name)
        sub_params = sub_recipe.resolve_params(raw_params)
        sub_devices = dict(device_map) if device_map is not None else dict(self.devices)

        missing = [alias for alias in sub_recipe.required_roles if alias not in sub_devices]
        if missing:
            raise RuntimeError(f"하위 레시피 '{recipe_name}'에 필요한 장비 역할 누락: {', '.join(missing)}")

        merged_cond = dict(self.conditions)
        if conditions:
            merged_cond.update(conditions)

        # 2단계 안전 게이트 (절대 상한은 항상 차단)
        report = check_recipe(sub_recipe, sub_params, sub_devices, self._runner.limits)
        ack_records: list[dict[str, Any]] = []
        if report.warnings:
            msgs = [w.message() for w in report.warnings]
            inherited = (all(self.devices.get(k) is dev for k, dev in sub_devices.items())
                         and warning_limits(report) <= self._approved_limits)
            if not ack_warnings and not inherited:
                raise WarningAckRequiredError(
                    f"하위 레시피 '{recipe_name}' 경고 기준 초과:\n  - " + "\n  - ".join(msgs)
                )
            for w in report.warnings:
                ack_records.append(
                    {
                        "driver": w.driver,
                        "param": w.param,
                        "value": w.value,
                        "limit": w.limit,
                        "unit": w.unit,
                        "label": w.label,
                        "operator": self.operator,
                    }
                )

        self._step_counter += 1
        step_idx = self._step_counter
        sub_run_id = new_run_id(sub_recipe.name)

        inst_meta = {
            alias: {
                "driver": d.spec.name,
                "model": d.spec.model,
                "address": d.address,
                "physical_id": d.physical_id,
                "transport": d.transport.transport,
            }
            for alias, d in sub_devices.items()
        }
        self.store.create_run(
            run_id=sub_run_id,
            recipe=sub_recipe.name,
            operator=self.operator,
            note=f"step {step_idx} of {self.run_id}",
            params=sub_params,
            instruments=inst_meta,
            warnings_ack=ack_records,
            parent_run_id=self.run_id,
            step_index=step_idx,
            conditions=merged_cond,
        )
        for rec in ack_records:
            self.store.log_audit(
                event_type="warning_ack",
                operator=self.operator or "unknown",
                target=f"{sub_run_id}:{rec['driver']}.{rec['param']}",
                old_obj={"limit": rec["limit"], "unit": rec["unit"]},
                new_obj={"value": rec["value"], "acked": True},
                reason=rec["label"] or "하위 레시피 경고 확인",
            )

        sub_ctx = RunContext(
            run_id=sub_run_id,
            recipe=sub_recipe,
            devices=sub_devices,
            params=sub_params,
            store=self.store,
            registry=self.registry,
            sim=self.sim,
            log=self.log,
            abort_event=self.abort_event,
            prompt_callback=self.prompt_callback,
            emit_callback=self.emit_callback,
            conditions=merged_cond,
            operator=self.operator,
            note=self.note,
            _runner=self._runner,
            _recipe_registry=self._recipe_registry,
            _approved_limits=warning_limits(report),
        )
        sub_status = "failed"
        try:
            res = sub_recipe.run(sub_ctx)
            if isinstance(res, dict):
                sub_ctx.summary.update(res)
            sub_status = "completed"
            return {"run_id": sub_run_id, "summary": sub_ctx.summary, "status": sub_status}
        except (Exception, KeyboardInterrupt) as e:
            if isinstance(e, (RunAbortedError, BusCancelledError, KeyboardInterrupt)):
                sub_status = "aborted"
            sub_ctx.summary["error"] = f"{type(e).__name__}: {e}"
            self.summary["failed_child"] = {"run_id": sub_run_id, "recipe": recipe_name, "step": step_idx}
            raise
        finally:
            with guard_cleanup(sub_run_id, "하위 회차 DB 기록", self.log):
                self.store.finish_run(sub_run_id, sub_status, sub_ctx.summary, log=self.log)


def warning_limits(report):
    """Child labels can differ, but the approved quantity, value and limit must match."""
    return frozenset((w.driver, w.param, w.value, w.limit, w.unit) for w in report.warnings)


def offline_devices(recipe, registry, roles):
    """Preview only known roles with a unique driver, without bus discovery."""
    devices = {}
    for alias in recipe.required_roles.keys() | recipe.optional_roles.keys():
        if alias not in roles:
            continue
        role = roles[alias]
        candidates = registry.by_role(role)
        if len(candidates) != 1:
            return None
        devices[alias] = SimpleNamespace(spec=candidates[0])
    return devices


def check_recipe(recipe, params, devices, limits):
    for name, value in params.items():
        if isinstance(value, float) and not math.isfinite(value):
            raise ValueError(f"{name}: 유한한 설정값이 필요합니다.")
    checks = recipe.safety_checks(params, devices)
    report = SafetyGate.evaluate(checks, limits.data)
    if report.hard_violations:
        raise HardLimitError("; ".join(v.message() for v in report.hard_violations))
    return report


class Recipe:
    """모든 측정 레시피의 베이스 클래스."""

    name: str = ""
    description: str = ""
    required_roles: dict[str, str] = {}
    optional_roles: dict[str, str] = {}
    params: list[Param] = []
    output_ports: list[str] = []

    def preflight_roles(self, params):
        """Roles known to be needed before standalone discovery."""
        return self.required_roles

    def resolve_params(self, raw_params: dict[str, Any] | None = None) -> dict[str, Any]:
        raw = raw_params or {}
        out: dict[str, Any] = {}
        for p in self.params:
            if p.name in raw:
                out[p.name] = coerce_param(p, raw[p.name])
            elif p.required:
                raise ValueError(f"필수 파라미터 '{p.name}' 누락")
            else:
                out[p.name] = p.default
        return out

    def safety_checks(self, params: dict[str, Any], devices: dict[str, BaseDriver]) -> list[SafetyCheck]:
        return []

    def run(self, ctx: RunContext) -> dict[str, Any] | None:
        raise NotImplementedError


def _builtin_recipes_dir() -> Path:
    return Path(__file__).resolve().parent.parent / "recipes"


class RecipeRegistry:
    """내장(lablive/recipes/) + 사용자 폴더(<home>/recipes/) 레시피 로더."""

    def __init__(self):
        self._recipes: dict[str, tuple[type[Recipe], str, bool]] = {}

    def load_all(self, extra_dirs: tuple[str | os.PathLike[str], ...] = ()) -> RecipeRegistry:
        self._recipes.clear()
        dirs: list[tuple[Path, bool]] = [(_builtin_recipes_dir(), False)]
        for d in extra_dirs:
            if d:
                dirs.append((Path(d), True))
        for folder, is_user in dirs:
            if not folder.is_dir():
                continue
            for py_path in sorted(folder.glob("*.py")):
                if py_path.name.startswith("_"):
                    continue
                self._load_file(py_path, is_user=is_user)
        return self

    def _load_file(self, py_path: Path, is_user: bool) -> None:
        if not is_user:
            mod = importlib.import_module(f"lablive.recipes.{py_path.stem}")
        else:
            mod_name = f"_lablive_recipe_{py_path.stem}_{abs(hash(str(py_path))) & 0xFFFF:x}"
            spec = importlib.util.spec_from_file_location(mod_name, str(py_path))
            if spec is None or spec.loader is None:
                return
            mod = importlib.util.module_from_spec(spec)
            sys.modules[mod_name] = mod
            spec.loader.exec_module(mod)
        for obj in vars(mod).values():
            if isinstance(obj, type) and issubclass(obj, Recipe) and obj is not Recipe and getattr(obj, "name", ""):
                self._recipes[obj.name] = (obj, str(py_path), is_user)

    def list(self) -> list[dict[str, Any]]:
        out = []
        for name, (cls, path, is_user) in sorted(self._recipes.items()):
            out.append(
                {
                    "name": name,
                    "description": getattr(cls, "description", ""),
                    "required_roles": dict(getattr(cls, "required_roles", {})),
                    "optional_roles": dict(getattr(cls, "optional_roles", {})),
                    "params": list(getattr(cls, "params", [])),
                    "output_ports": list(getattr(cls, "output_ports", [])),
                    "path": path,
                    "is_user": is_user,
                }
            )
        return out

    def create(self, name: str) -> Recipe:
        if name not in self._recipes:
            avail = ", ".join(sorted(self._recipes)) or "없음"
            raise KeyError(f"알 수 없는 레시피 '{name}' (사용 가능: {avail})")
        return self._recipes[name][0]()


class RecipeRunner:
    """안전 검증 → 실행 → DB 저장 → 종료/오류 시 모든 장비 자동 safe_off()."""

    def __init__(
        self,
        registry: DriverRegistry,
        store: LabStore,
        limits: LimitsStore,
        bench_path: str | os.PathLike[str],
        log: Callable[[str], None] = print,
    ):
        self.registry = registry
        self.store = store
        self.limits = limits
        self.bench_path = bench_path
        self.log = log
        self._active_lock = threading.Lock()
        self._active_bus_manager: BusManager | None = None
        self._active_devices: dict[str, BaseDriver] = {}
        self._active_abort_event: threading.Event | None = None
        self._estop_active: bool = False
        self._has_completed_run = False
        self._shutdown_lock = threading.Lock()
        self._shutdown_results_by_alias: dict[str, tuple[str, str, str]] = {}
        self.last_shutdown: dict[str, str] = {}

    def latch_emergency_stop(self) -> EstopRequest:
        """현재 실행 중인 버스 워커에 즉시 ESTOP 래치를 적용하고 실행 중단 이벤트를 설정한다."""
        with self._active_lock:
            bm = self._active_bus_manager
            if bm is not None or not self._has_completed_run:
                self._estop_active = True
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
            with self._active_lock:
                if expected is not None and expected is not self._shutdown_results_by_alias:
                    return list(expected.values())
            while True:
                with self._active_lock:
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
                with self._active_lock:
                    devs_to_close = list(self._active_devices.values())
                    bm_to_close = self._active_bus_manager
                    self._active_devices.clear()
                    self._active_bus_manager = None
                    self._has_completed_run = True
                    self._active_abort_event = None
                for d in devs_to_close:
                    try:
                        d.close()
                    except Exception:  # noqa: BLE001
                        pass
                if bm_to_close is not None:
                    bm_to_close.close_all()
                with self._active_lock:
                    self._estop_active = False
            return list(self._shutdown_results_by_alias.values())

    def emergency_stop(self) -> list[tuple[str, str, str]]:
        """실행 중인 레시피의 활성 버스·장비 경로로 버스별 병렬 ESTOP safe_off를 수행한다."""
        return self.latch_emergency_stop().shutdown()

    def execute(
        self,
        recipe: Recipe,
        raw_params: dict[str, Any] | None = None,
        mode: str = "auto",
        bindings: dict[str, str] | None = None,
        operator: str = "",
        note: str = "",
        ack_warnings: bool = False,
        ack_callback: Callable[[list[str]], bool] | None = None,
        sim: bool = False,
        recipe_registry: RecipeRegistry | None = None,
        abort_event: threading.Event | None = None,
        prompt_callback: Callable[[str], bool] | None = None,
        emit_callback: Callable[[str, dict[str, Any]], None] | None = None,
        conditions: dict[str, Any] | None = None,
        parent_run_id: str | None = None,
        step_index: int | None = None,
    ) -> tuple[str, dict[str, Any], str]:
        self.last_shutdown = {}
        params = recipe.resolve_params(raw_params)
        evt = abort_event if abort_event is not None else threading.Event()
        bus_manager = BusManager()
        with self._shutdown_lock, self._active_lock:
            already_estopped = self._estop_active or evt.is_set()
            self._shutdown_results_by_alias = {}
            shutdown_results = self._shutdown_results_by_alias
            self._active_bus_manager = bus_manager
            self._active_abort_event = evt
            if already_estopped:
                self._estop_active = True
        devices: dict[str, BaseDriver] = {}
        run_id = new_run_id(recipe.name)
        status = "failed"
        summary: dict[str, Any] = {}
        run_created = False
        resolving = False

        def _on_device_open(alias: str, dev: BaseDriver) -> None:
            with self._active_lock:
                self._active_devices[alias] = dev

        approved = frozenset()

        def require_approval(report, *, prompt=False):
            nonlocal approved
            requested = warning_limits(report)
            if requested <= approved:
                return
            msgs = [w.message() for w in report.warnings]
            if prompt and (ack_warnings or (ack_callback and ack_callback(msgs))):
                approved = requested
                return
            raise WarningAckRequiredError(
                "경고 기준을 초과했습니다. 실행 전 내용을 숙지하고 확인(--ack-warnings)해야 합니다:\n  - "
                + "\n  - ".join(msgs)
            )

        def check_mapping(preview):
            require_approval(check_recipe(recipe, params, preview, self.limits), prompt=True)

        try:
            if already_estopped:
                bus_manager.emergency_cancel_all(latch=True)
                raise RunAbortedError("중단 요청됨 (실행 전 ESTOP)")
            preview = offline_devices(recipe, self.registry, recipe.preflight_roles(params))
            if preview is not None:
                static = check_recipe(recipe, params, preview, self.limits)
                if not ack_warnings and ack_callback is None:
                    require_approval(static)
            resolving = True
            devices = resolve_devices(
                before_open=check_mapping,
                required_roles=recipe.required_roles,
                optional_roles=recipe.optional_roles,
                registry=self.registry,
                bus_manager=bus_manager,
                bench_path=self.bench_path,
                mode=mode,
                bindings=bindings,
                sim=sim,
                on_open=_on_device_open,
                abort_event=evt,
                abort_exc=RunAbortedError,
                operator=operator,
            )
            resolving = False
            with self._active_lock:
                if evt.is_set() or self._estop_active:
                    raise RunAbortedError("중단 요청됨 (장비 연결 직후 ESTOP)")

            # 2단계 안전 게이트 (절대 상한 차단 / 경고 시 확인 체크)
            report = check_recipe(recipe, params, devices, self.limits)

            ack_records: list[dict[str, Any]] = []
            if report.warnings:
                require_approval(report)
                for w in report.warnings:
                    ack_records.append(
                        {
                            "driver": w.driver,
                            "param": w.param,
                            "value": w.value,
                            "limit": w.limit,
                            "unit": w.unit,
                            "label": w.label,
                            "operator": operator,
                        }
                    )

            inst_meta = {
                alias: {
                    "driver": d.spec.name,
                    "model": d.spec.model,
                    "address": d.address,
                    "physical_id": d.physical_id,
                    "transport": d.transport.transport,
                }
                for alias, d in devices.items()
            }
            self.store.create_run(
                run_id=run_id,
                recipe=recipe.name,
                operator=operator,
                note=note,
                params=params,
                instruments=inst_meta,
                warnings_ack=ack_records,
                parent_run_id=parent_run_id,
                step_index=step_index,
                conditions=conditions,
            )
            run_created = True

            for rec in ack_records:
                self.store.log_audit(
                    event_type="warning_ack",
                    operator=operator or "unknown",
                    target=f"{run_id}:{rec['driver']}.{rec['param']}",
                    old_obj={"limit": rec["limit"], "unit": rec["unit"]},
                    new_obj={"value": rec["value"], "acked": True},
                    reason=rec["label"] or "사용자 경고 숙지 확인",
                )

            ctx = RunContext(
                run_id=run_id,
                summary=summary,
                recipe=recipe,
                devices=devices,
                params=params,
                store=self.store,
                registry=self.registry,
                sim=sim,
                log=self.log,
                abort_event=evt,
                prompt_callback=prompt_callback,
                emit_callback=emit_callback,
                conditions=dict(conditions or {}),
                operator=operator,
                note=note,
                _runner=self,
                _recipe_registry=recipe_registry,
                _approved_limits=warning_limits(report),
            )
            with self._active_lock:
                if evt.is_set() or self._estop_active:
                    raise RunAbortedError("중단 요청됨 (레시피 시작 직전 ESTOP)")
            res = recipe.run(ctx)
            if isinstance(res, dict):
                ctx.summary.update(res)
            summary = ctx.summary
            status = "completed"
            return run_id, summary, status
        except RunAbortedError as e:
            status = "aborted"
            summary["error"] = f"RunAbortedError: {e}"
            raise
        except BusCancelledError as e:
            status = "aborted"
            summary["error"] = f"RunAbortedError: {e}"
            raise RunAbortedError(f"비상 정지로 명령 취소됨: {e}") from e
        except KeyboardInterrupt:
            status = "aborted"
            summary["error"] = "KeyboardInterrupt"
            raise
        except Exception as e:
            summary["error"] = f"{type(e).__name__}: {e}"
            raise
        finally:
            # 어떤 경로로 끝나든 단일 소유 safe_off() 수행 후 연결 및 워커 종료
            with self._active_lock:
                final_reason = "estop" if self._estop_active else status
            self._shutdown_active_devices(reason=final_reason, close_after=True)
            self.last_shutdown = {alias: result[2] for alias, result in shutdown_results.items()}
            with guard_cleanup(run_id, "종료 DB 기록", self.log):
                if resolving and shutdown_results:
                    summary["phase"] = "resolve_devices"
                    self.store.create_run(
                        run_id=run_id, recipe=recipe.name, operator=operator, note=note, params=params,
                        instruments={k: {"driver": v[0], "address": v[1]} for k, v in shutdown_results.items()},
                        parent_run_id=parent_run_id, step_index=step_index, conditions=conditions,
                    )
                    run_created = True
                if run_created:
                    summary["shutdown"] = self.last_shutdown
                    self.store.finish_run(run_id, status, summary, log=self.log)
