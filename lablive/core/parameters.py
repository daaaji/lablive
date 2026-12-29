"""Validated numeric bindings evaluated at the boundary before a device batch."""
from __future__ import annotations

import ast
import math
from copy import deepcopy

from .safety import SafetyGate
from .variables import VariableError, inspect_expression, remap_expression

MAX_POINTS = 100_000


def remap_bindings(bindings, mapping):
    for name, spec in list(bindings.items()):
        if isinstance(spec, str):
            bindings[name] = remap_expression(spec, mapping)
        elif isinstance(spec, dict):
            for key, value in spec.items():
                if isinstance(value, str):
                    spec[key] = remap_expression(value, mapping)


def _finite(value, key):
    if type(value) not in (int, float) or not math.isfinite(value):
        raise ValueError(f"{key}: 유한한 수치가 필요합니다.")
    return float(value)


def _check_range(value, spec, name):
    if not spec.get("min", -math.inf) <= value <= spec.get("max", math.inf):
        raise ValueError(f"{name}: 시료 허용 범위 초과 ({value:g})")


def _refs(expr):
    if not isinstance(expr, str):
        _finite(expr, "설정")
        return set()
    refs, names, _ = inspect_expression(expr)
    # Addition/subtraction keep every term in the target unit. Derived quantities
    # must be declared as a separate, unit-bearing Math output.
    allowed = (ast.Expression, ast.BinOp, ast.UnaryOp, ast.Add, ast.Sub, ast.UAdd,
               ast.USub, ast.Name, ast.Load, ast.Attribute, ast.Constant)
    for term in ast.walk(ast.parse(expr.strip(), mode="eval")):
        if not isinstance(term, allowed) or isinstance(term, ast.Constant) and type(term.value) is bool:
            raise ValueError("장비 수식은 node_id.field 및 같은 단위의 덧셈·뺄셈만 허용합니다.")
        if isinstance(term, ast.Constant):
            _finite(term.value, "수식")
    if names or not refs:
        raise ValueError("node_id.field 참조가 필요합니다.")
    return refs


def _mode(node, modes):
    if modes and node.config.get("driver"):
        return modes.get(node.config["driver"], node.config.get("mode"))


def _source_unit(graph, nid, field, modes):
    node = graph.nodes.get(nid)
    if not node:
        raise ValueError(f"선행 노드 없음 ({nid})")
    port = node.output_specs.get(field)
    mode = _mode(node, modes) if node.kind in ("control", "instrument") else None
    physical = node.physical_output(field)
    unit = mode.output_units.get(physical) if mode else None
    if mode and (physical not in mode.outputs or mode.output_types.get(physical, "number") not in ("number", "any")):
        raise ValueError(f"수치 출력 없음 ({nid}.{field})")
    if mode and mode.port_metadata(physical).get("shape", "scalar") != "scalar":
        raise ValueError(f"{nid}.{field}: 스칼라 형태의 출력 필요")
    if node.kind == "control" and node.config.get("mode") == "wait_until" and field == "value":
        params = node.config.get("params") or {}
        sensor = graph.nodes.get(params.get("source_id"))
        if not sensor or sensor.kind != "instrument":
            raise ValueError("Wait Until 센서 누락")
        unit = _source_unit(graph, sensor.id, params.get("field"), modes)
    if port:
        if port.dtype not in ("number", "any") or port.shape != "scalar":
            raise ValueError(f"수치 출력 필요 ({nid}.{field})")
        if unit and port.unit and unit != port.unit:
            raise ValueError(f"{nid}.{field}: 선언 단위와 모드 단위 불일치")
    return (port.unit if port else "") or unit or ""


def _sweep(values, spec):
    start, stop = values["start"], values["stop"]
    if start >= stop:
        raise ValueError("Sweep 시작 전압은 끝 전압보다 작아야 합니다.")
    if "points" in values:
        count = values["points"]
        if not 2 <= count <= MAX_POINTS or int(count) != count:
            raise ValueError(f"Sweep 점 수는 2~{MAX_POINTS} 정수여야 합니다.")
    else:
        step = values["step"]
        if step <= 0:
            raise ValueError("Sweep 간격은 양수여야 합니다.")
        intervals = (stop - start) / step
        if (not math.isfinite(intervals) or not 1 <= round(intervals) < MAX_POINTS
                or abs(intervals - round(intervals)) > 1e-8):
            raise ValueError("Sweep 간격으로 양 끝점을 포함할 수 없거나 점 수 초과")
        count = round(intervals) + 1
    # Check the exact endpoints that the mode will send (9 decimal places).
    lo, hi = round(start, 9), round(stop, 9)
    if round((hi - lo) * 1e9) < count - 1:
        raise ValueError("Sweep 간격이 전압 분해능보다 작습니다.")
    if "step" in values and not math.isclose((hi - lo) / (count - 1), step, rel_tol=1e-9, abs_tol=1e-15):
        raise ValueError("전압 분해능으로 지정한 간격을 표현할 수 없습니다.")
    for v in (lo, hi):
        _check_range(v, spec, "segments")
    return f"{lo:.9f}->{hi:.9f}/{int(count)}"


class ParameterBindings:
    def __init__(self, graph, node, modes):
        cfg = node.config
        bindings = cfg["param_bindings"]
        if not isinstance(bindings, dict) or node.kind != "instrument":
            raise ValueError("동적 설정은 장비 노드의 JSON 객체여야 합니다.")
        mode = _mode(node, modes)
        self.target = (cfg.get("driver"), cfg.get("address"), cfg.get("mode"))
        params = {p.name: p for p in mode.params} if mode else {}
        self.refs = set()
        self.specs = {}
        self.units = {}
        self.base = deepcopy(cfg.get("params") or {})
        for name, raw in bindings.items():
            spec = {"expr": raw} if isinstance(raw, str) else deepcopy(raw)
            if not isinstance(spec, dict) or name == "channel":
                raise ValueError(f"동적 설정 불가 ({name})")
            for key in ("min", "max"):
                if key in spec:
                    _finite(spec[key], key)
            if spec.get("min", -math.inf) > spec.get("max", math.inf):
                raise ValueError(f"{name}: 허용 범위 역전")
            keys = spec.keys() - {"min", "max"}
            if name == "segments":
                if cfg.get("mode") != "voltage_segment_sweep" or keys not in (
                        {"start", "stop", "points"}, {"start", "stop", "step"}):
                    raise ValueError("전압 Sweep은 start, stop과 points 또는 step 중 하나가 필요합니다.")
                fields = {k: ("" if k == "points" else "V") for k in keys}
                if "points" in spec and not isinstance(spec["points"], str):
                    count = _finite(spec["points"], "points")
                    if not count.is_integer() or not 2 <= count <= MAX_POINTS:
                        raise ValueError("Sweep 점 수 오류")
                if "step" in spec and not isinstance(spec["step"], str) and _finite(spec["step"], "step") <= 0:
                    raise ValueError("Sweep 간격은 양수여야 합니다.")
            else:
                p = params.get(name)
                if keys != {"expr"} or mode and (not p or p.type not in (float, int)):
                    raise ValueError(f"지원하지 않는 동적 수치 파라미터 ({name})")
                fields = {"expr": (p.unit or "") if p else None}
            sources = set()
            for part, expected in fields.items():
                for nid, field in _refs(spec[part]):
                    unit = _source_unit(graph, nid, field, modes)
                    self.units[f"{nid}.{field}"] = unit
                    if expected is not None and unit != expected:
                        raise ValueError(f"{name}: 단위 불일치 ({nid}.{field} {unit or '없음'} → {expected or '없음'})")
                    sources.add((nid, field))
            if not sources:
                raise ValueError(f"{name}: 동적 설정에 선행 노드 참조가 필요합니다.")
            self.refs.update(sources)
            self.specs[name] = spec

    def snapshot(self):
        return deepcopy({"params": self.base, "bindings": self.specs, "units": self.units,
                         "target": list(self.target)})

    def resolve(self, scope, raw, mode, driver, driver_spec, limits):
        inputs = {}
        for nid, field in sorted(self.refs):
            row = scope.require(nid)
            if isinstance(row.get(field), bool):
                raise ValueError(f"{nid}.{field}: 불리언은 수치 설정에 사용할 수 없습니다.")
            inputs[f"{nid}.{field}"] = scope.resolve(nid, field)
        types = {p.name: p.type for p in mode.params}
        for name, spec in self.specs.items():
            values = {k: scope.evaluate(v, {}) if isinstance(v, str) else _finite(v, k)
                      for k, v in spec.items() if k not in ("min", "max")}
            if name == "segments":
                raw[name] = _sweep(values, spec)
                continue
            value = values["expr"]
            _check_range(value, spec, name)
            if types[name] is int and not value.is_integer():
                raise ValueError(f"{name}: 정수 필요")
            raw[name] = int(value) if types[name] is int else value
        params = mode.resolve_params(raw)
        _validate_params(params, self.specs)
        checks = mode.safety_checks(params, driver)
        if any(not math.isfinite(c.value) for c in checks):
            raise ValueError("유한한 측정 범위가 필요합니다.")
        for policy in ({"drivers": {driver: driver_spec.limits_defaults}}, limits.data):
            result = SafetyGate.evaluate(checks, policy)
            if result.hard_violations or result.warnings:
                issues = result.hard_violations or result.warnings
                raise VariableError("DYNAMIC_LIMIT", ", ".join(i.message() for i in issues))
        return params, inputs


def _validate_params(params, bound):
    for name, value in params.items():
        if type(value) is float:
            _finite(value, name)
        if name in ("points", "samples", "count") and not 1 <= value <= MAX_POINTS:
            raise ValueError(f"{name}: 점 수 범위 초과")
        if name in ("ilim_a", "compliance_v", "wl_step_nm", "period_us", "width_ns") and value <= 0:
            raise ValueError(f"{name}: 양수 필요")
        if name == "nplc" and value < 0.01:
            raise ValueError("NPLC는 0.01 이상이어야 합니다.")
        if name == "digital_filter" and not 1 <= value <= 10000:
            raise ValueError("digital_filter: 1~10000 범위 필요")
        if name == "grating" and value not in (0, 1, 2, 3):
            raise ValueError("그레이팅 번호는 0~3이어야 합니다.")
        if name.endswith("_slit_um") and value not in (-1, 0) and not 10 <= value <= 2000:
            raise ValueError("슬릿 폭 범위 오류")
        if name.endswith(("_s", "_nm", "_hz")) and isinstance(value, (int, float)) and value < 0:
            raise ValueError(f"{name}: 음수 불가")
    if "wl_step_nm" in params and abs(params["wl_stop_nm"] - params["wl_start_nm"]) / params["wl_step_nm"] > 9999:
        raise ValueError("파장 Sweep 점 수 초과")
    if params.get("freq_segments") and bound.keys() & {"f_start", "f_stop", "points", "step_hz"}:
        raise ValueError("주파수 구간 문자열과 동적 Sweep 설정을 함께 사용할 수 없습니다.")
    if params.get("step_hz", 0) > 0 and "f_start" in params and "f_stop" in params:
        if "points" in bound:
            raise ValueError("주파수 간격과 동적 점 수를 동시에 사용할 수 없습니다.")
        span = abs(params["f_stop"] - params["f_start"])
        tolerance = 1e-9 * max(1, abs(params["f_start"]), abs(params["f_stop"]))
        if span and (span + tolerance) / params["step_hz"] >= MAX_POINTS:
            raise ValueError("주파수 Sweep 점 수 초과")
