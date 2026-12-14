from .ast import BinOp, Call, Node, Num, Range, Ref, Unary
from .errors import FormulaError


def _as_number(value: object) -> float:
    """Return a numeric value, translating cell error codes into exceptions."""
    if isinstance(value, str) and value.startswith("#"):
        raise FormulaError(value)
    if isinstance(value, (int, float)):
        return float(value)
    raise FormulaError("#VALUE!")


def evaluate(node: Node, resolve_ref, resolve_range) -> float:
    """Evaluate an AST node using the supplied cell and range resolvers.

    ``resolve_ref`` returns the value of a referenced cell. ``resolve_range``
    returns the numeric values in a rectangular range, with empty and text
    cells already omitted.
    """
    if isinstance(node, Num):
        return float(node.value)

    if isinstance(node, Ref):
        return _as_number(resolve_ref(node.name))

    if isinstance(node, Range):
        raise FormulaError("#VALUE!")

    if isinstance(node, Unary):
        operand = _as_number(evaluate(node.operand, resolve_ref, resolve_range))
        if node.op == "-":
            return -operand
        raise FormulaError("#NAME?")

    if isinstance(node, BinOp):
        left = _as_number(evaluate(node.left, resolve_ref, resolve_range))
        right = _as_number(evaluate(node.right, resolve_ref, resolve_range))
        if node.op == "+":
            return left + right
        if node.op == "-":
            return left - right
        if node.op == "*":
            return left * right
        if node.op == "/":
            if right == 0:
                raise FormulaError("#DIV/0!")
            return left / right
        if node.op == "^":
            try:
                return left**right
            except (OverflowError, ValueError) as exc:
                raise FormulaError("#VALUE!") from exc
        raise FormulaError("#NAME?")

    if isinstance(node, Call):
        name = node.name.upper()
        if name not in {"SUM", "AVG", "MIN", "MAX", "COUNT"}:
            raise FormulaError("#NAME?")

        values: list[float] = []
        for argument in node.args:
            if isinstance(argument, Range):
                values.extend(
                    _as_number(value)
                    for value in resolve_range(argument.start, argument.end)
                )
            else:
                values.append(_as_number(evaluate(argument, resolve_ref, resolve_range)))

        if name == "COUNT":
            return float(len(values))
        if name == "SUM":
            return sum(values)
        if name == "AVG":
            if not values:
                raise FormulaError("#DIV/0!")
            return sum(values) / len(values)
        if name == "MIN":
            if not values:
                raise FormulaError("#VALUE!")
            return min(values)
        if not values:
            raise FormulaError("#VALUE!")
        return max(values)

    raise FormulaError("#NAME?")
