"""측정 레시피 엔진: 파라미터 선언, 동적 플러그인 로더, 안전 게이트 및 자동 safe_off() 실행 컨텍스트."""
from __future__ import annotations

import importlib
import importlib.util
import os
import sys
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from .bench import resolve_devices
from .bus import BusManager
from .driver import BaseDriver, DriverRegistry
from .safety import HardLimitError, LimitsStore, SafetyCheck, SafetyGate, WarningAckRequiredError
from .store import LabStore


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
        if spec.required:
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
    if spec.choices and val not in spec.choices:
        raise ValueError(f"파라미터 '{spec.name}' 값은 {spec.choices} 중 하나여야 함 (입력: {val!r})")
    return val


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

    def add_series(self, name: str, columns: list[str], rows: list[list[Any]]) -> int:
        return self.store.add_series(self.run_id, name, columns, rows)

    def add_waveform(
        self,
        name: str,
        x: list[float],
        y: list[float],
        x_label: str = "x",
        y_label: str = "y",
        meta: dict[str, Any] | None = None,
    ) -> int:
        return self.store.add_waveform(self.run_id, name, x, y, x_label=x_label, y_label=y_label, meta=meta)


class Recipe:
    """모든 측정 레시피의 베이스 클래스."""

    name: str = ""
    description: str = ""
    required_roles: dict[str, str] = {}
    optional_roles: dict[str, str] = {}
    params: list[Param] = []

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
    ) -> tuple[str, dict[str, Any], str]:
        params = recipe.resolve_params(raw_params)
        bus_manager = BusManager()
        devices: dict[str, BaseDriver] = {}
        run_id = datetime.now().strftime("%Y%m%d_%H%M%S_%f")[:19] + f"_{recipe.name}"
        status = "failed"
        summary: dict[str, Any] = {}
        run_created = False

        try:
            devices = resolve_devices(
                required_roles=recipe.required_roles,
                optional_roles=recipe.optional_roles,
                registry=self.registry,
                bus_manager=bus_manager,
                bench_path=self.bench_path,
                mode=mode,
                bindings=bindings,
                sim=sim,
            )

            # 2단계 안전 게이트 (절대 상한 차단 / 경고 시 확인 체크)
            checks = recipe.safety_checks(params, devices)
            report = SafetyGate.evaluate(checks, self.limits.data)
            if report.hard_violations:
                msgs = [v.message() for v in report.hard_violations]
                raise HardLimitError("절대 상한 초과로 실행이 차단됨:\n  - " + "\n  - ".join(msgs))

            ack_records: list[dict[str, Any]] = []
            if report.warnings:
                msgs = [w.message() for w in report.warnings]
                confirmed = bool(ack_warnings)
                if not confirmed and ack_callback is not None:
                    confirmed = bool(ack_callback(msgs))
                if not confirmed:
                    raise WarningAckRequiredError(
                        "경고 기준을 초과했습니다. 실행 전 내용을 숙지하고 확인(--ack-warnings)해야 합니다:\n  - "
                        + "\n  - ".join(msgs)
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
                            "operator": operator,
                        }
                    )

            inst_meta = {
                alias: {
                    "driver": d.spec.name,
                    "model": d.spec.model,
                    "address": d.address,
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
                recipe=recipe,
                devices=devices,
                params=params,
                store=self.store,
                registry=self.registry,
                sim=sim,
                log=self.log,
            )
            res = recipe.run(ctx)
            if isinstance(res, dict):
                ctx.summary.update(res)
            summary = ctx.summary
            status = "completed"
            return run_id, summary, status
        except KeyboardInterrupt:
            status = "aborted"
            summary = {"error": "KeyboardInterrupt"}
            raise
        except Exception as e:
            if not summary:
                summary = {"error": f"{type(e).__name__}: {e}"}
            raise
        finally:
            # 어떤 경로로 끝나든 모든 장비에 EMERGENCY safe_off() 수행
            for alias, d in devices.items():
                try:
                    ok = d.safe_off()
                    if not ok:
                        self.log(f"!! [{alias}] safe_off() 확인 실패 — 장비 전면 패널 확인 필요 !!")
                except Exception as e:  # noqa: BLE001
                    self.log(f"!! [{alias}] safe_off() 오류: {e} !!")
            for d in devices.values():
                try:
                    d.close()
                except Exception:  # noqa: BLE001
                    pass
            bus_manager.close_all()
            if run_created:
                try:
                    self.store.finish_run(run_id, status, summary)
                except Exception:  # noqa: BLE001
                    pass
