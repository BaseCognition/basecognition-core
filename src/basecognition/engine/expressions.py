"""Restricted CEL expression dialect ``cel-subset/1`` (see docs/adr/0002).

Expressions are compiled once, statically checked against limits and allowlists, then evaluated
against an immutable activation built from typed inputs and normalized evidence. There is no
clock, network, file or Python access inside a predicate. ``eval``/``exec`` are never used.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

import celpy
from celpy import celtypes
from celpy.celparser import CELParseError
from celpy.evaluation import CELEvalError
from lark import Token, Tree

# celpy logs every evaluation error at INFO/WARNING with full activations; keep it quiet so
# evidence content never leaks into logs.
logging.getLogger("celpy").setLevel(logging.CRITICAL)
logging.getLogger("Evaluator").setLevel(logging.CRITICAL)

MAX_SOURCE_LENGTH = 4096
MAX_NODES = 4000
MAX_DEPTH = 600
MAX_LIST_LEN = 100_000

ALLOWED_ROOTS = frozenset({"inputs", "evidence", "baseline", "policy", "task", "now"})

#: Global functions callable as ``f(x)``.
ALLOWED_FUNCTIONS = frozenset(
    {
        "size",
        "has",
        "timestamp",
        "duration",
        "int",
        "string",
        "bool",
        # BaseCognition extension functions (pure, bounded):
        "sum_of",
        "distinct",
        "abs_diff",
        "within",
        "count_where_eq",
        "missing_keys",
        "changed_keys",
    }
)
#: Methods callable as ``x.f(...)``. ``matches`` (regex) is excluded: ReDoS risk.
ALLOWED_METHODS = frozenset(
    {
        "size",
        "startsWith",
        "endsWith",
        "contains",
        "all",
        "exists",
        "exists_one",
        "map",
        "filter",
    }
)
MACROS = frozenset({"all", "exists", "exists_one", "map", "filter"})


class ExpressionError(ValueError):
    """An expression failed static validation (it can never be approved)."""


class EvalOutcome(StrEnum):
    TRUE = "true"
    FALSE = "false"
    MISSING = "missing"  # a referenced field/evidence/input does not exist
    TYPE_ERROR = "type_error"  # no overload / type mismatch / null comparison
    NON_BOOLEAN = "non_boolean_result"
    EVAL_ERROR = "eval_error"  # e.g. division by zero, invalid timestamp literal


@dataclass(frozen=True)
class EvalResult:
    outcome: EvalOutcome
    detail: str = ""


@dataclass(frozen=True)
class CompiledExpression:
    source: str
    referenced_inputs: frozenset[str]
    referenced_evidence: frozenset[str]
    referenced_baseline: frozenset[str]
    _program: Any = field(repr=False, compare=False)

    def evaluate(self, activation: Mapping[str, Any]) -> EvalResult:
        try:
            result = self._program.evaluate(to_cel(activation))
        except CELEvalError as exc:
            return _classify_error(exc)
        except RecursionError:
            return EvalResult(EvalOutcome.EVAL_ERROR, "recursion limit")
        if isinstance(result, CELEvalError):
            return _classify_error(result)
        if isinstance(result, celtypes.BoolType):
            return EvalResult(EvalOutcome.TRUE if bool(result) else EvalOutcome.FALSE)
        return EvalResult(EvalOutcome.NON_BOOLEAN, type(result).__name__)

    def observe(self, activation: Mapping[str, Any]) -> Any:
        """Evaluate for display only (any JSON-like type); errors yield None."""
        try:
            result = self._program.evaluate(to_cel(activation))
        except (CELEvalError, RecursionError, ActivationError):
            return None
        if isinstance(result, CELEvalError):
            return None
        return from_cel(result)


def from_cel(value: Any) -> Any:
    if value is None:
        return None
    if isinstance(value, celtypes.BoolType):
        return bool(value)
    if isinstance(value, celtypes.IntType | celtypes.UintType):
        return int(value)
    if isinstance(value, celtypes.StringType):
        return str(value)
    if isinstance(value, celtypes.ListType | list):
        return [from_cel(v) for v in value][:100]
    if isinstance(value, celtypes.MapType | dict):
        return {str(k): from_cel(v) for k, v in list(value.items())[:100]}
    if isinstance(value, celtypes.TimestampType):
        return value.isoformat().replace("+00:00", "Z")
    return str(value)


def _classify_error(exc: BaseException) -> EvalResult:
    args: tuple[Any, ...] = tuple(getattr(exc, "args", ()))
    kind = args[1] if len(args) > 1 else None
    text = str(args[0]) if args else str(exc)
    if kind is KeyError or "no such member" in text or "no such key" in text:
        return EvalResult(EvalOutcome.MISSING, _short(text))
    if kind is TypeError or "no matching overload" in text:
        return EvalResult(EvalOutcome.TYPE_ERROR, _short(text))
    return EvalResult(EvalOutcome.EVAL_ERROR, _short(text))


def _short(text: str) -> str:
    # Never echo activation contents: keep only the head of the message.
    return text.split(" (in activation", 1)[0][:200]


# ----------------------------------------------------------------------------- extension funcs


def _ints(values: Any) -> list[int]:
    out: list[int] = []
    for v in values:
        if isinstance(v, celtypes.BoolType) or not isinstance(v, celtypes.IntType | int):
            raise TypeError("sum_of() requires a list of integers")
        out.append(int(v))
    return out


def _sum_of(values: Any) -> celtypes.IntType:
    return celtypes.IntType(sum(_ints(values)))


def _distinct(values: Any) -> celtypes.BoolType:
    items = [_hashable(v) for v in values]
    return celtypes.BoolType(len(items) == len(set(items)))


def _hashable(value: Any) -> Any:
    if isinstance(value, Mapping):
        return tuple(sorted((str(k), _hashable(v)) for k, v in value.items()))
    if isinstance(value, list | tuple):
        return tuple(_hashable(v) for v in value)
    return value


def _abs_diff(a: Any, b: Any) -> celtypes.IntType:
    (x, y) = _ints([a, b])
    return celtypes.IntType(abs(x - y))


def _within(a: Any, b: Any, tolerance: Any) -> celtypes.BoolType:
    (x, y, tol) = _ints([a, b, tolerance])
    if tol < 0:
        raise TypeError("within() tolerance must be non-negative")
    return celtypes.BoolType(abs(x - y) <= tol)


def _count_where_eq(values: Any, key: Any, expected: Any) -> celtypes.IntType:
    count = 0
    for item in values:
        if not isinstance(item, Mapping):
            raise TypeError("count_where_eq() requires a list of maps")
        if key in item and item[key] == expected:
            count += 1
    return celtypes.IntType(count)


def _require_map(value: Any, fn: str) -> Mapping[Any, Any]:
    if not isinstance(value, Mapping):
        raise TypeError(f"{fn}() requires maps")
    return value


def _missing_keys(a: Any, b: Any) -> celtypes.ListType:
    """Keys present in map ``a`` but absent from map ``b`` (sorted, bounded)."""
    ma, mb = _require_map(a, "missing_keys"), _require_map(b, "missing_keys")
    return celtypes.ListType(sorted((k for k in ma if k not in mb), key=str)[:1000])


def _changed_keys(a: Any, b: Any) -> celtypes.ListType:
    """Keys present in both maps whose values differ (sorted, bounded)."""
    ma, mb = _require_map(a, "changed_keys"), _require_map(b, "changed_keys")
    return celtypes.ListType(sorted((k for k in ma if k in mb and ma[k] != mb[k]), key=str)[:1000])


EXTENSION_FUNCTIONS: dict[str, Any] = {
    "missing_keys": _missing_keys,
    "changed_keys": _changed_keys,
    "sum_of": _sum_of,
    "distinct": _distinct,
    "abs_diff": _abs_diff,
    "within": _within,
    "count_where_eq": _count_where_eq,
}

_ENV = celpy.Environment()


# ----------------------------------------------------------------------------- compile / check


def compile_expression(source: str) -> CompiledExpression:
    if not isinstance(source, str) or not source.strip():
        raise ExpressionError("expression must be a non-empty string")
    if len(source) > MAX_SOURCE_LENGTH:
        raise ExpressionError(f"expression exceeds {MAX_SOURCE_LENGTH} characters")
    try:
        ast = _ENV.compile(source)
    except CELParseError as exc:
        raise ExpressionError(f"syntax error: {str(exc).splitlines()[0][:200]}") from exc
    except RecursionError as exc:
        raise ExpressionError("expression nesting too deep") from exc
    inputs, evidence, baseline = _check_tree(ast)
    program = _ENV.program(ast, functions=EXTENSION_FUNCTIONS)
    return CompiledExpression(
        source=source,
        referenced_inputs=frozenset(inputs),
        referenced_evidence=frozenset(evidence),
        referenced_baseline=frozenset(baseline),
        _program=program,
    )


def _check_tree(ast: Tree[Any]) -> tuple[set[str], set[str], set[str]]:
    nodes = 0
    bound_vars: set[str] = set()
    roots: list[tuple[str, Tree[Any]]] = []
    inputs: set[str] = set()
    evidence: set[str] = set()
    baseline: set[str] = set()

    # Iterative walk with explicit depth to bound resource use.
    stack: list[tuple[Tree[Any], int]] = [(ast, 0)]
    while stack:
        node, depth = stack.pop()
        nodes += 1
        if nodes > MAX_NODES:
            raise ExpressionError("expression too large")
        if depth > MAX_DEPTH:
            raise ExpressionError("expression nesting too deep")
        data = node.data
        if data == "ident_arg":
            name = _token_value(node.children[0])
            if name not in ALLOWED_FUNCTIONS:
                raise ExpressionError(f"function {name!r} is not allowed")
        elif data == "member_dot_arg":
            name = _token_value(node.children[1])
            if name not in ALLOWED_METHODS:
                raise ExpressionError(f"method {name!r} is not allowed")
            if name in MACROS:
                var = _macro_var(node)
                if var is not None:
                    bound_vars.add(var)
        elif data in ("ident", "dot_ident", "dot_ident_arg"):
            if data != "ident":
                raise ExpressionError("leading-dot identifiers are not allowed")
            roots.append((_token_value(node.children[0]), node))
        for child in node.children:
            if isinstance(child, Tree):
                stack.append((child, depth + 1))

    for name, _ in roots:
        if name in ALLOWED_ROOTS or name in bound_vars:
            continue
        raise ExpressionError(f"identifier {name!r} is not an allowed root")

    for path in _member_paths(ast):
        if len(path) >= 2 and path[0] == "inputs":
            inputs.add(path[1])
        if len(path) >= 2 and path[0] == "evidence":
            evidence.add(path[1])
        if len(path) >= 2 and path[0] == "baseline":
            baseline.add(path[1])
    return inputs, evidence, baseline


def _token_value(child: Any) -> str:
    if isinstance(child, Token):
        return str(child.value)
    if isinstance(child, Tree):  # pragma: no cover - defensive
        return _token_value(child.children[0])
    return str(child)


def _macro_var(node: Tree[Any]) -> str | None:
    # member_dot_arg: [member, name, exprlist]; the first expr of exprlist is the bound variable.
    if len(node.children) < 3 or not isinstance(node.children[2], Tree):
        return None
    exprlist = node.children[2]
    if not exprlist.children:
        return None
    first = exprlist.children[0]
    if not isinstance(first, Tree):
        return None
    idents = [t for t in first.iter_subtrees() if t.data == "ident"]
    if len(idents) == 1:
        return _token_value(idents[0].children[0])
    return None


def _member_paths(ast: Tree[Any]) -> list[list[str]]:
    """Return dotted paths like ``['inputs', 'payment_id']`` for every member_dot chain."""
    paths: list[list[str]] = []
    for sub in ast.iter_subtrees():
        if sub.data != "member_dot":
            continue
        path = _flatten_member(sub)
        if path:
            paths.append(path)
    return paths


def _flatten_member(node: Tree[Any]) -> list[str] | None:
    if node.data == "member_dot":
        base = node.children[0]
        name = _token_value(node.children[1])
        if isinstance(base, Tree):
            inner = _flatten_member(base)
            if inner is not None:
                return [*inner, name]
        return None
    if node.data in ("member", "primary") and len(node.children) == 1:
        child = node.children[0]
        return _flatten_member(child) if isinstance(child, Tree) else None
    if node.data == "ident":
        return [_token_value(node.children[0])]
    return None


# ----------------------------------------------------------------------------- activation


class ActivationError(ValueError):
    pass


def to_cel(value: Any) -> Any:
    """Convert normalized Python data to CEL values. Floats are rejected (use integers)."""
    if value is None:
        return None
    if isinstance(value, celtypes.BoolType | celtypes.IntType | celtypes.StringType):
        return value
    if isinstance(value, bool):
        return celtypes.BoolType(value)
    if isinstance(value, int):
        return celtypes.IntType(value)
    if isinstance(value, float):
        raise ActivationError(
            "floating point values are not allowed in evidence or inputs; use integers"
        )
    if isinstance(value, str):
        return celtypes.StringType(value)
    if isinstance(value, datetime):
        if value.tzinfo is None:
            raise ActivationError("naive datetime in activation")
        return celtypes.TimestampType(value.astimezone(UTC))
    if isinstance(value, Mapping):
        return celtypes.MapType({celtypes.StringType(str(k)): to_cel(v) for k, v in value.items()})
    if isinstance(value, Sequence) and not isinstance(value, bytes | bytearray):
        if len(value) > MAX_LIST_LEN:
            raise ActivationError("list too large for evaluation")
        return celtypes.ListType([to_cel(v) for v in value])
    raise ActivationError(f"unsupported activation type {type(value).__name__}")
