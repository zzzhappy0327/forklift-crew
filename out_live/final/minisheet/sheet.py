from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Union

from .ast import Node
from .errors import FormulaError
from .evaluator import evaluate
from .parser import parse


_REF_RE = re.compile(r"[A-Za-z]+[0-9]+\Z")


@dataclass(frozen=True)
class _Cell:
    kind: str
    value: Union[float, str, Node]


class Sheet:
    """A small in-memory spreadsheet with formula dependency evaluation."""

    def __init__(self) -> None:
        self._cells: dict[str, _Cell] = {}

    @staticmethod
    def _normalize_ref(ref: str) -> str:
        if not isinstance(ref, str) or _REF_RE.fullmatch(ref) is None:
            raise ValueError(f"Invalid cell reference: {ref!r}")
        return ref.upper()

    def set(self, ref: str, raw: str) -> None:
        """Store a number, text value, or formula in a cell."""
        name = self._normalize_ref(ref)
        if not isinstance(raw, str):
            raise TypeError("Cell contents must be a string")

        if raw.startswith("="):
            try:
                node = parse(raw[1:])
            except FormulaError as error:
                self._cells[name] = _Cell("error", error.code)
            else:
                self._cells[name] = _Cell("formula", node)
            return

        try:
            number = float(raw)
        except ValueError:
            self._cells[name] = _Cell("text", raw)
        else:
            self._cells[name] = _Cell("number", number)

    def get(self, ref: str) -> float | str:
        """Return a cell's value, evaluating formulas and their dependencies."""
        name = self._normalize_ref(ref)
        memo: dict[str, float | str] = {}

        def resolve(cell_name: str, path: frozenset[str]) -> float | str:
            cell_name = self._normalize_ref(cell_name)
            if cell_name in path:
                raise FormulaError("#CYCLE!")
            if cell_name in memo:
                return memo[cell_name]

            cell = self._cells.get(cell_name)
            if cell is None:
                return 0.0
            if cell.kind == "number" or cell.kind == "text" or cell.kind == "error":
                memo[cell_name] = cell.value  # type: ignore[assignment]
                return memo[cell_name]

            next_path = path | {cell_name}

            def resolve_ref(target: str) -> float | str:
                return resolve(target, next_path)

            def resolve_range(start: str, end: str) -> list[float]:
                start_col, start_row = self._split_ref(start)
                end_col, end_row = self._split_ref(end)
                left, right = sorted((start_col, end_col))
                top, bottom = sorted((start_row, end_row))
                values: list[float] = []
                for row in range(top, bottom + 1):
                    for col in range(left, right + 1):
                        target = f"{self._column_name(col)}{row}"
                        value = resolve(target, next_path)
                        if isinstance(value, (int, float)):
                            values.append(float(value))
                return values

            try:
                value = evaluate(cell.value, resolve_ref, resolve_range)  # type: ignore[arg-type]
            except FormulaError as error:
                value = error.code
            memo[cell_name] = value
            return value

        return resolve(name, frozenset())

    @staticmethod
    def _split_ref(ref: str) -> tuple[int, int]:
        match = _REF_RE.fullmatch(ref)
        if match is None:
            raise FormulaError("#NAME?")
        letters_match = re.match(r"[A-Za-z]+", ref)
        assert letters_match is not None
        col = 0
        for char in letters_match.group(0).upper():
            col = col * 26 + ord(char) - ord("A") + 1
        row = int(ref[letters_match.end():])
        return col, row

    @staticmethod
    def _column_name(column: int) -> str:
        chars: list[str] = []
        while column:
            column, remainder = divmod(column - 1, 26)
            chars.append(chr(ord("A") + remainder))
        return "".join(reversed(chars))
