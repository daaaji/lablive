"""Registry-only checks. No transport discovery or device calls."""
from __future__ import annotations

import math
from dataclasses import dataclass, field, replace
from typing import Any

from .flow_graph import FlowNode, PortSpec, _apply_loop_vars, _parse_for_values, node_device_key
from .recipe import check_recipe, offline_devices
from .safety import HardLimitError, SafetyGate


@dataclass
class BindingReport:
    errors: dict[str, str] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    warning_scopes: list[dict[str, Any]] = field(default_factory=list)
    deferred_recipes: list[tuple] = field(default_factory=list)
    bindings: dict[str, dict[str, Any]] = field(default_factory=dict)
    required_roles: dict[str, str] = field(default_factory=dict)
    users: dict[str, list[FlowNode]] = field(default_factory=dict)
    hard_limit: bool = False
    positions: dict[str, int] = field(default_factory=dict)
    writers: dict[str, list[tuple[str, int | None, bool]]] = field(default_factory=dict)

    def add_warning(self, node, params, warning, **operation):
        scope = dict(node_id=node.id, params=params, **operation, **vars(warning))
        if scope not in self.warning_scopes:
            self.warning_scopes.append(scope)
            message = f"{node.id}: {warning.message()}"
            if message not in self.warnings:
                self.warnings.append(message)

    def check_source(self, node, recipe, params, preview, limits):
        for warning in check_recipe(recipe, params, preview, limits).warnings:
            self.add_warning(node, params, warning, recipe=recipe.name)

    def claim(self, graph, node, key, channel=None, *, hold=False):
        writers = self.writers.setdefault(key, [])
        for other, previous, held in writers:
            if channel is not None and previous is not None and channel != previous:
                continue
            before, now = self.positions[other], self.positions[node.id]
            if before == now:
                reason = "같은 스텝에 두 쓰기 작업이 있습니다."
            elif (held and before < now) or (hold and now < before):
                reason = "Hold가 유지되는 동안 다른 노드가 같은 장비에 씁니다."
            elif (held or hold) and _shared_loop(graph, node, graph.nodes[other]):
                reason = "다음 반복에서 이전 Hold와 쓰기가 겹칠 수 있습니다."
            else:
                continue
            msg = f"제어 충돌: {key} ({other}, {node.id}) — {reason}"
            self.errors[other] = self.errors[node.id] = msg
        writers.append((node.id, channel, hold))


def _shared_loop(graph, first, second):
    def loops(node):
        group = graph.groups.get(node.group_id)
        while group:
            if group.iteration_limit > 1:
                yield group.id
            group = graph.groups.get(group.parent_group_id)

    return bool(set(loops(first)).intersection(loops(second)))


def _variants(graph, node):
    """Expand enclosing For values in the same outer-to-inner order as execution."""
    scopes = []
    group = graph.groups.get(node.group_id)
    while group:
        if group.loop_kind == "for":
            values = _parse_for_values(group.for_values)
            if not values:
                raise ValueError(f"{group.id}: For 값 누락")
            scopes.append((str(group.for_var or "x").strip(), values))
        group = graph.groups.get(group.parent_group_id)
    bound = node.config.get("param_bindings") or {}
    raw = {k: v for k, v in (node.config.get("params") or {}).items() if k not in bound}

    def expand(index, env):
        if index < 0:
            yield _apply_loop_vars(raw, env)
            return
        key, values = scopes[index]
        for value in values:
            yield from expand(index - 1, {**env, key: value})

    yield from expand(len(scopes) - 1, {})


def mode_port(mode, key):
    dtype = mode.output_types.get(key, "number" if key in mode.output_units else "any")
    return PortSpec(dtype, mode.output_units.get(key, ""), **mode.port_metadata(key))


def role_specs(node, mode):
    """Keep the original device's port semantics when changing a legacy binding."""
    specs = dict(node.output_specs)
    for port in node.output_keys():
        if port == "record" or mode is None:
            continue
        key = node.physical_output(port)
        if key not in mode.outputs:
            continue
        old = specs.get(port, PortSpec())
        actual = mode_port(mode, key)
        specs[port] = replace(old, dtype=actual.dtype if old.dtype == "any" else old.dtype,
                              quantity=old.quantity or actual.quantity, unit=old.unit or actual.unit,
                              value_kind=old.value_kind or actual.value_kind,
                              shape=old.shape if port in specs else actual.shape)
    return specs


def output_errors(node, mode, mapping):
    ports = [p for p in node.output_keys() if p != "record"]
    if not isinstance(mapping, dict) or any(k not in ports or not isinstance(v, str)
                                            for k, v in mapping.items()):
        return ["출력 매핑 형식 또는 포트 이름 오류"]
    errors, used = [], set()
    for port in ports:
        key = mapping.get(port, port)
        if key == "record" or key not in mode.outputs:
            errors.append(f"{mode.name} 출력 누락: {port} ← {key}")
            continue
        if key in used:
            errors.append(f"{port}: 장비 출력 중복 연결 ({key})")
        used.add(key)
        contract = node.output_specs.get(port, PortSpec())
        try:
            actual = mode_port(mode, key)
            errors.extend(f"{port} ← {key}: {msg}" for msg in contract.mismatches(actual))
        except ValueError as exc:
            errors.append(str(exc))
    return errors


def check_mode(mode, params, driver, spec, limits):
    configured = limits.data.get("drivers", {}).get(driver, {})
    bounds = {**(spec.limits_defaults if spec else {}), **configured}
    checks = mode.safety_checks(params, driver)
    if any(not math.isfinite(c.value) for c in checks):
        raise ValueError("유한한 측정 범위가 필요합니다.")
    return SafetyGate.evaluate(checks, {"drivers": {driver: bounds}})


def _check_node(graph, node, drivers, modes, limits, sim, result):
    key, driver, address = node_device_key(node)
    cfg = node.config
    operation = cfg.get("mode", "")
    role = cfg.get("required_role")
    spec = None
    if node.kind == "instrument":
        if not str(cfg.get("driver") or "").strip():
            raise ValueError(f"장비 미연결 · {role or '?'} / {operation}")
        spec = drivers.get(driver)
        if spec.transports == ["sim"]:
            if not sim:
                raise ValueError(f"{driver}: 모의 장비는 --sim 전용입니다.")
            address = address or spec.defaults.get("address", "")
        role = role or next(iter(spec.roles), None)
        if role not in spec.roles:
            raise ValueError(f"{driver}에서 역할 {role} 미지원")
        if "required_role" in cfg and not address and not sim:
            raise ValueError(f"{role} 장비 주소 미지정")
    mode = modes.get(driver, operation)
    if "required_role" in cfg:
        errors = output_errors(node, mode, cfg.get("output_map", {}))
        if errors:
            raise ValueError(" / ".join(errors))
    elif "output_map" in cfg:
        raise ValueError("출력 매핑은 역할 노드에만 적용할 수 있습니다.")
    channel_values = set()
    for raw in _variants(graph, node):
        if "required_role" in cfg:
            unknown = raw.keys() - {p.name for p in mode.params}
            if unknown:
                raise ValueError(f"지원하지 않는 파라미터: {sorted(unknown)}")
        if "channel" in raw and (type(raw["channel"]) is not int or raw["channel"] <= 0):
            raise ValueError("채널은 양의 정수여야 합니다.")
        params = mode.resolve_params(raw)
        if node.kind == "control" and operation == "wait_until":
            source = graph.nodes.get(params["source_id"])
            if (not source or source.kind != "instrument"
                    or result.positions.get(source.id, math.inf) >= result.positions[node.id]):
                raise ValueError("이전 스텝의 활성 Hold 센서를 선택하세요.")
            sensor = modes.get(source.config.get("driver"), source.config.get("mode"))
            if not sensor.hold:
                raise ValueError(f"{source.id}: Hold 모드가 필요합니다.")
            if not sensor.supports_poll:
                raise ValueError(f"{source.id}: 폴링을 지원하지 않는 Hold 모드입니다.")
            if sensor.stability_fields and source.physical_output(params["field"]) not in sensor.stability_fields:
                raise ValueError(f"{source.id}: 안정화 감시는 측정값 {', '.join(sensor.stability_fields)}을 사용하세요.")
            if source.physical_output(params["field"]) not in sensor.outputs or not source.has_output(params["field"]):
                raise ValueError(f"{source.id}: 센서 출력 없음 ({params['field']})")
        if "channel" in raw and "channel" not in params:
            raise ValueError(f"{operation} 채널 지정 미지원")
        if "channel" in params and (type(params["channel"]) is not int or params["channel"] <= 0):
            raise ValueError("채널은 양의 정수여야 합니다.")
        channel_values.add(params.get("channel"))
        if any(isinstance(v, float) and not math.isfinite(v) for v in params.values()):
            raise ValueError("유한한 설정값이 필요합니다.")
        # A bound amplitude has no fixed setpoint yet. Check the independent
        # compliance limits here, then the complete values before batch launch.
        for name, neutral in mode.unresolved_setpoints.items():
            if name in (cfg.get("param_bindings") or {}):
                params[name] = neutral
        report = check_mode(mode, params, driver, spec, limits)
        if report.hard_violations:
            result.hard_limit = True
            raise ValueError("절대 상한 초과: " + ", ".join(v.message() for v in report.hard_violations))
        for warning in report.warnings:
            result.add_warning(node, params, warning, mode=operation)
    if spec is None:
        return
    if len(channel_values) != 1:
        raise ValueError("채널은 실행 전에 고정해야 합니다.")
    channel = channel_values.pop()
    result.bindings[node.id] = dict(role=role, driver=driver, mode=operation,
                                    address=address, channel=channel)
    if cfg.get("output_map"):
        result.bindings[node.id]["output_map"] = dict(cfg["output_map"])
    result.required_roles.setdefault(key, role)
    result.users.setdefault(key, []).append(node)
    if not mode.read_only:
        result.claim(graph, node, key, channel if spec.independent_channels else None, hold=mode.hold)


def check_bindings(graph, plan, drivers, modes, limits, *, sim: bool, recipe_registry=None) -> BindingReport:
    result = BindingReport()
    optional = []
    sources = []
    position = 0
    for block in plan.blocks:
        for _, batch in block.batches():
            position += 1
            for node in batch:
                result.positions[node.id] = position
                try:
                    if node.id in plan.references.parameter_errors:
                        raise ValueError(plan.references.parameter_errors[node.id])
                    if node.kind in ("instrument", "control"):
                        _check_node(graph, node, drivers, modes, limits, sim, result)
                    elif node.kind == "source" and recipe_registry is not None:
                        recipe = recipe_registry.create(str(node.config.get("recipe") or ""))
                        if node.config.get("param_bindings"):
                            raise ValueError("레시피 노드는 동적 포트 바인딩을 지원하지 않습니다.")
                        sources.append((node, recipe))
                        for alias, role in recipe.required_roles.items():
                            result.required_roles.setdefault(alias, role)
                            result.users.setdefault(alias, []).append(node)
                            result.claim(graph, node, alias)
                        optional.extend((node, alias) for alias in recipe.optional_roles
                                        if alias not in recipe.required_roles)
                except (KeyError, ValueError, TypeError, OverflowError) as exc:
                    result.errors[node.id] = str(exc)
    # Recipes can also write optional devices supplied by other nodes.
    for node, alias in optional:
        if alias in result.required_roles:
            result.users.setdefault(alias, []).append(node)
            result.claim(graph, node, alias)
    for node, recipe in sources:
        try:
            preview = offline_devices(recipe, drivers, result.required_roles)
            for raw in _variants(graph, node):
                params = recipe.resolve_params(raw)
                if preview is None:
                    result.deferred_recipes.append((node, recipe, params))
                else:
                    result.check_source(node, recipe, params, preview, limits)
        except HardLimitError as exc:
            result.hard_limit = True
            result.errors[node.id] = str(exc)
        except (KeyError, ValueError, TypeError, OverflowError) as exc:
            result.errors.setdefault(node.id, str(exc))
    return result
