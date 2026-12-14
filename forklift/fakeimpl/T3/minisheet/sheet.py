"""minisheet 网格：单元格存储、依赖求值、循环检测、错误传播（SPEC §4）。"""
import re

from .errors import FormulaError
from .evaluator import evaluate
from .parser import parse

_REF_RE = re.compile(r"^([A-Z]+)([0-9]+)$")


def _col_to_idx(col: str) -> int:
    idx = 0
    for ch in col:
        idx = idx * 26 + (ord(ch) - ord("A") + 1)
    return idx


def _idx_to_col(idx: int) -> str:
    out = ""
    while idx > 0:
        idx, rem = divmod(idx - 1, 26)
        out = chr(ord("A") + rem) + out
    return out


def _split_ref(ref: str):
    m = _REF_RE.match(ref)
    if not m:
        raise FormulaError("#NAME?", f"bad cell ref {ref!r}")
    return _col_to_idx(m.group(1)), int(m.group(2))


class Sheet:
    def __init__(self):
        # ref -> ("num", float) | ("text", str) | ("formula", node) | ("error", code)
        self._cells = {}

    # ---- 写入 ----
    def set(self, ref: str, raw: str):
        ref = ref.upper()
        raw = raw.strip()
        if raw.startswith("="):
            try:
                node = parse(raw[1:])
            except FormulaError as e:
                self._cells[ref] = ("error", e.code)
                return
            self._cells[ref] = ("formula", node)
            return
        try:
            self._cells[ref] = ("num", float(raw))
        except ValueError:
            self._cells[ref] = ("text", raw)

    # ---- 读取 ----
    def get(self, ref: str):
        return self._cell_value(ref.upper(), memo={}, visiting=set())

    def _cell_value(self, ref, memo, visiting):
        if ref in memo:
            return memo[ref]
        cell = self._cells.get(ref)
        if cell is None:
            return 0.0
        kind, payload = cell
        if kind in ("num", "text", "error"):
            memo[ref] = payload
            return payload
        # formula
        if ref in visiting:
            raise FormulaError("#CYCLE!", f"circular reference at {ref}")
        visiting.add(ref)
        try:
            val = evaluate(
                payload,
                lambda name: self._resolve_ref(name, memo, visiting),
                lambda s, e: self._resolve_range(s, e, memo, visiting),
            )
        except FormulaError as e:
            val = e.code
        finally:
            visiting.discard(ref)
        memo[ref] = val
        return val

    def _resolve_ref(self, name, memo, visiting):
        val = self._cell_value(name, memo, visiting)
        if isinstance(val, str):
            if val.startswith("#"):
                raise FormulaError(val)  # 错误传播
            raise FormulaError("#VALUE!", f"{name} holds text")
        return val

    def _resolve_range(self, start, end, memo, visiting):
        c1, r1 = _split_ref(start)
        c2, r2 = _split_ref(end)
        values = []
        for row in range(min(r1, r2), max(r1, r2) + 1):
            for col in range(min(c1, c2), max(c1, c2) + 1):
                ref = f"{_idx_to_col(col)}{row}"
                if ref not in self._cells:
                    continue  # 空单元格不计入
                val = self._cell_value(ref, memo, visiting)
                if isinstance(val, float):
                    values.append(val)
        return values
