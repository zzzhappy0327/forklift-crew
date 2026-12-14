"""minisheet 求值器：遍历 AST 求值（SPEC §3）。

evaluate(node, resolve_ref, resolve_range)
  resolve_ref(name) -> float
  resolve_range(start, end) -> list[float]（已过滤为数值单元格）
"""
from . import ast as A
from .errors import FormulaError

_FUNCTIONS = {"SUM", "AVG", "MIN", "MAX", "COUNT"}


def evaluate(node, resolve_ref, resolve_range):
    if isinstance(node, A.Num):
        return node.value
    if isinstance(node, A.Ref):
        return float(resolve_ref(node.name))
    if isinstance(node, A.Range):
        raise FormulaError("#VALUE!", "range used outside a function call")
    if isinstance(node, A.Unary):
        val = evaluate(node.operand, resolve_ref, resolve_range)
        return -val if node.op == "-" else val
    if isinstance(node, A.BinOp):
        left = evaluate(node.left, resolve_ref, resolve_range)
        right = evaluate(node.right, resolve_ref, resolve_range)
        if node.op == "+":
            return left + right
        if node.op == "-":
            return left - right
        if node.op == "*":
            return left * right
        if node.op == "/":
            if right == 0:
                raise FormulaError("#DIV/0!", "division by zero")
            return left / right
        if node.op == "^":
            return left ** right
        raise FormulaError("#NAME?", f"unknown operator {node.op!r}")
    if isinstance(node, A.Call):
        return _call(node, resolve_ref, resolve_range)
    raise FormulaError("#VALUE!", f"cannot evaluate {node!r}")


def _call(node, resolve_ref, resolve_range):
    name = node.name.upper()
    if name not in _FUNCTIONS:
        raise FormulaError("#NAME?", f"unknown function {node.name!r}")
    values = []
    for arg in node.args:
        if isinstance(arg, A.Range):
            values.extend(float(v) for v in resolve_range(arg.start, arg.end))
        else:
            values.append(evaluate(arg, resolve_ref, resolve_range))
    if name == "COUNT":
        return float(len(values))
    if name == "SUM":
        return float(sum(values))
    if name == "AVG":
        if not values:
            raise FormulaError("#DIV/0!", "AVG of no values")
        return float(sum(values)) / len(values)
    if name == "MIN":
        if not values:
            raise FormulaError("#VALUE!", "MIN of no values")
        return float(min(values))
    if name == "MAX":
        if not values:
            raise FormulaError("#VALUE!", "MAX of no values")
        return float(max(values))
    raise FormulaError("#NAME?", f"unknown function {node.name!r}")
