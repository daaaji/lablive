"""Restricted numeric expressions and per-run step results shared by workflow consumers."""
from __future__ import annotations

import ast
import math
import operator
from functools import lru_cache, wraps
from threading import RLock
from typing import Any, Callable


class VariableError(RuntimeError):
    def __init__(self, code, detail, *, node_id=None):
        self.code = code
        self.node_id = node_id
        super().__init__(f"{code}: {detail}")


def number(value, key):
    if value is None:
        raise VariableError("MISSING", key)
    if type(value) not in (float, int, bool):
        raise VariableError("ANALYSIS_FAILED", f"{key}: 수치가 필요합니다.")
    if not math.isfinite(value):
        raise VariableError("NAN" if math.isnan(value) else "INFINITE", key)
    return float(value)


def reference(node):
    if (not isinstance(node.value, ast.Name) or node.attr.startswith("_")
            or node.value.id.startswith("__")):
        raise ValueError("node_id.field 형식의 공개 수치 포트만 참조할 수 있습니다.")
    return node.value.id, node.attr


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


@lru_cache(maxsize=256)
def _parse(text, mode):
    return ast.parse(text.strip(), mode=mode)


def eval_math_expr(expr: str, env: dict[str, Any], *, resolve=None, aliases=None) -> float:
    """안전한 AST 수식 평가기 (단일 수식 → float)."""
    return _evaluate(_parse(expr, "eval"), env, resolve, aliases)


def _evaluate(tree, env, resolve, aliases=None):

    def _eval(node):
        return number(_value(node), "수식")

    def _value(node):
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
        if isinstance(node, ast.Attribute):
            source, key = reference(node)
            if resolve is None:
                raise ValueError(f"변수 범위 없음: {source}.{key}")
            return resolve(source, key)
        if isinstance(node, ast.Name):
            if node.id in env:
                val = env[node.id]
                return number(val, node.id)
            if node.id in _SAFE_CONSTS:
                return _SAFE_CONSTS[node.id]
            if aliases and node.id in aliases:
                return resolve(aliases[node.id], node.id)
            raise VariableError("MISSING", node.id)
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

    return _eval(tree)


def statements(text, default_out="y"):
    for line in _parse(text, "exec").body:
        if isinstance(line, ast.Assign) and len(line.targets) == 1 and isinstance(line.targets[0], ast.Name):
            yield line.targets[0].id, line.value
        elif isinstance(line, ast.Expr):
            yield default_out, line.value
        else:
            raise ValueError("수식 또는 단일 이름 대입만 허용합니다.")


def eval_math_block(expr_block, env, default_out="y", *, resolve=None, abort=None):
    local = dict(env)
    computed = {}
    for key, tree in statements(expr_block, default_out):
        if abort is not None and abort.is_set():
            raise VariableError("CANCELLED", key)
        local[key] = computed[key] = _evaluate(tree, local, resolve)
    return computed


def inspect_expression(text, default_out=None):
    """Validate even short-circuited branches without evaluating any user code."""
    refs, names, assigned = set(), set(), set()

    def visit(node):
        if isinstance(node, ast.Attribute):
            refs.add(reference(node))
        elif isinstance(node, ast.Name):
            if node.id not in assigned and node.id not in _SAFE_CONSTS:
                names.add(node.id)
        elif isinstance(node, ast.Call):
            if not isinstance(node.func, ast.Name) or node.func.id not in _SAFE_FUNCS or node.keywords:
                raise ValueError("허용되지 않는 함수 호출")
            for arg in node.args:
                visit(arg)
        elif isinstance(node, ast.Constant) and type(node.value) in (float, int, bool):
            return
        elif isinstance(node, (ast.BinOp, ast.UnaryOp, ast.Compare, ast.BoolOp)):
            for child in ast.iter_child_nodes(node):
                visit(child)
        elif type(node) not in (*_BIN_OPS, *_UNARY_OPS, *_CMP_OPS, ast.And, ast.Or):
            raise ValueError(f"허용되지 않는 수식 요소: {type(node).__name__}")

    if default_out is None:
        visit(_parse(text, "eval").body)
    else:
        for key, tree in statements(text, default_out):
            visit(tree)
            assigned.add(key)
    return refs, names, assigned


def initial_reads(text, aliases):
    """Reads required on entry, before any short-circuit guard can skip them."""
    def reads(node):
        if isinstance(node, ast.Attribute):
            yield reference(node)[0]
        elif isinstance(node, ast.Name) and node.id in aliases:
            yield aliases[node.id]
        elif isinstance(node, ast.BoolOp):
            yield from reads(node.values[0])
        else:
            for child in ast.iter_child_nodes(node):
                yield from reads(child)
    return set(reads(_parse(text, "eval")))


def remap_expression(text, mapping):
    """Replace only AST node identifiers. Keep formatting, comments and local names."""
    if not text:
        return text
    prefix = text[:len(text) - len(text.lstrip())]
    lines = text.lstrip().splitlines(keepends=True)
    try:
        tree = ast.parse(text.lstrip())
    except SyntaxError:
        return text  # Incomplete drafts are checked before execution.
    edits = []
    for term in ast.walk(tree):
        if isinstance(term, ast.Attribute) and isinstance(term.value, ast.Name):
            base = term.value
            if base.id in mapping:
                edits.append((base.lineno - 1, base.col_offset, base.end_col_offset, mapping[base.id]))
    for index, start, end, new in sorted(edits, reverse=True):
        line = lines[index].encode()
        lines[index] = (line[:start] + new.encode() + line[end:]).decode()
    return prefix + "".join(lines)


def state_locked(method):
    """Use one reentrant lock for engine state and its run's expression scope."""
    @wraps(method)
    def locked(self, *args, **kwargs):
        with self._state_lock:
            return method(self, *args, **kwargs)
    return locked


class RunVariables:
    """Only finished step records. A loop owns its subtree, never its ancestors."""

    def __init__(self, lock=None):
        self._state_lock = lock if lock is not None else RLock()
        self.records = {}
        self.errors = {}
        self.pending = {}
        self.pending_errors = {}
        self.stop_code = None

    @state_locked
    def invalidate(self, ids):
        for key in ids:
            self.records.pop(key, None)
            self.errors.pop(key, None)
            self.pending.pop(key, None)
            self.pending_errors.pop(key, None)

    @state_locked
    def stage(self, node_id, record, descendants=()):
        """A new sample supersedes the entire previous row, including derived fields."""
        for key in descendants:
            # A missing final input must also erase a previously committed result.
            self.pending[key] = None
            self.pending_errors.pop(key, None)
        self.pending_errors.pop(node_id, None)
        self.pending[node_id] = dict(record)

    @state_locked
    def stage_error(self, node_id, exc):
        self.pending[node_id] = None
        self.pending_errors[node_id] = getattr(exc, "code", "ANALYSIS_FAILED")

    @state_locked
    def commit_batch(self):
        # Called on the executor thread after all batch workers joined.
        for key, row in self.pending.items():
            self.errors.pop(key, None)
            if row is None:
                self.records.pop(key, None)
            else:
                self.records[key] = row
        self.errors.update(self.pending_errors)
        self.pending.clear()
        self.pending_errors.clear()

    @state_locked
    def stop(self, code):
        self.pending.clear()
        self.pending_errors.clear()
        self.records.clear()
        self.stop_code = code

    @state_locked
    def publish(self, node_id, record):
        self.invalidate((node_id,))
        self.records[node_id] = dict(record)

    @state_locked
    def fail(self, node_id, exc):
        self.invalidate((node_id,))
        self.errors[node_id] = getattr(exc, "code", "ANALYSIS_FAILED")
        return self.errors[node_id]

    @state_locked
    def require(self, node_id):
        if self.stop_code:
            raise VariableError(self.stop_code, node_id)
        if node_id in self.errors or node_id not in self.records:
            raise VariableError(self.errors.get(node_id, "MISSING"), f"선행 분석 미완료 ({node_id})")
        return self.records[node_id].copy()

    def resolve(self, node_id, field):
        return number(self.require(node_id).get(field), f"{node_id}.{field}")

    @state_locked
    def evaluate(self, expr, local, aliases=None):
        try:
            return eval_math_expr(expr, local, resolve=self.resolve, aliases=aliases)
        except (ArithmeticError, ValueError, TypeError) as exc:
            raise VariableError("ANALYSIS_FAILED", str(exc)) from exc

    @state_locked
    def calculate(self, expr, local, default_out="y"):
        return eval_math_block(expr, local, default_out, resolve=self.resolve)
