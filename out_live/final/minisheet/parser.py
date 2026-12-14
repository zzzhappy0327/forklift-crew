from __future__ import annotations

from .ast import BinOp, Call, Num, Range, Ref, Unary
from .errors import FormulaError
from .lexer import tokenize


_FUNCTIONS = {"SUM", "AVG", "MIN", "MAX", "COUNT"}


class _Parser:
    def __init__(self, text: str) -> None:
        self.tokens = list(tokenize(text))
        self.position = 0

    def _current(self):
        if self.position >= len(self.tokens):
            return None
        return self.tokens[self.position]

    @staticmethod
    def _kind(token) -> str:
        if token is None:
            return "EOF"
        return str(token.kind).upper()

    @staticmethod
    def _value(token) -> str:
        if token is None:
            return ""
        return str(token.value)

    def _is(self, value: str) -> bool:
        token = self._current()
        return token is not None and self._value(token) == value

    def _take(self):
        token = self._current()
        if token is None:
            raise FormulaError("#NAME?")
        self.position += 1
        return token

    def _accept(self, value: str) -> bool:
        if self._is(value):
            self.position += 1
            return True
        return False

    def _expect(self, value: str) -> None:
        if not self._accept(value):
            raise FormulaError("#NAME?")

    def parse(self):
        node = self._expr()
        if self._current() is not None:
            raise FormulaError("#NAME?")
        return node

    def _expr(self):
        node = self._term()
        while self._is("+") or self._is("-"):
            op = self._value(self._take())
            node = BinOp(op, node, self._term())
        return node

    def _term(self):
        node = self._factor()
        while self._is("*") or self._is("/"):
            op = self._value(self._take())
            node = BinOp(op, node, self._factor())
        return node

    def _factor(self):
        node = self._unary()
        if self._accept("^"):
            node = BinOp("^", node, self._factor())
        return node

    def _unary(self):
        if self._accept("-"):
            return Unary("-", self._unary())
        return self._primary()

    def _primary(self):
        token = self._current()
        if token is None:
            raise FormulaError("#NAME?")

        kind = self._kind(token)
        value = self._value(token)

        if kind in {"NUMBER", "NUM"}:
            self._take()
            try:
                return Num(float(value))
            except (TypeError, ValueError):
                raise FormulaError("#NAME?") from None

        if value == "(":
            self._take()
            node = self._expr()
            self._expect(")")
            return node

        if kind in {"REF", "CELL"}:
            self._take()
            name = value.upper()
            # Preserve a standalone range as an AST node so evaluation can
            # report #VALUE! when it appears outside a function argument.
            if self._accept(":"):
                end = self._current()
                if end is None or self._kind(end) not in {"REF", "CELL"}:
                    raise FormulaError("#NAME?")
                return Range(name, self._value(self._take()).upper())
            return Ref(name)

        # Accept identifier tokens (including unknown function names) so that
        # unknown functions can be represented as Call nodes for evaluation.
        if kind in {"FUNC", "IDENT", "NAME", "IDENTIFIER"} or (
            value and value[0].isalpha() and kind not in {"OP", "PUNCT", "EOF"}
        ):
            name = value.upper()
            self._take()
            self._expect("(")
            args = self._args()
            self._expect(")")
            return Call(name, args)

        raise FormulaError("#NAME?")

    def _args(self):
        args = []
        if self._is(")"):
            return args

        while True:
            token = self._current()
            if token is None:
                raise FormulaError("#NAME?")

            # Ranges are only legal as function arguments. Detect them before
            # parsing an expression so the colon does not get mistaken for a
            # trailing token.
            if self._kind(token) in {"REF", "CELL"} and self.position + 1 < len(self.tokens):
                next_token = self.tokens[self.position + 1]
                if self._value(next_token) == ":":
                    start = self._value(self._take()).upper()
                    self._take()  # colon
                    end_token = self._current()
                    if end_token is None or self._kind(end_token) not in {"REF", "CELL"}:
                        raise FormulaError("#NAME?")
                    end = self._value(self._take()).upper()
                    args.append(Range(start, end))
                else:
                    args.append(self._expr())
            else:
                args.append(self._expr())

            if not self._accept(","):
                break

        return args


def parse(text: str):
    """Parse a formula expression into the minisheet AST."""
    try:
        return _Parser(text).parse()
    except FormulaError:
        raise
    except (IndexError, TypeError, ValueError) as exc:
        raise FormulaError("#NAME?") from exc
