"""候选 A：递归下降解析器（紧凑游标实现）。

与基线同文法（SPEC §2），但用显式游标 + 局部绑定减少属性查找，
长公式下为线性时间。
"""
from . import ast as A
from .errors import FormulaError
from .lexer import tokenize


def parse(text: str):
    toks = tokenize(text)
    if not toks:
        raise FormulaError("#NAME?", "empty formula")
    pos = 0
    n = len(toks)

    def peek():
        return toks[pos] if pos < n else None

    def expr():
        nonlocal pos
        node = term()
        while pos < n:
            t = toks[pos]
            if t.kind == "OP" and t.value in "+-":
                pos += 1
                node = A.BinOp(t.value, node, term())
            else:
                break
        return node

    def term():
        nonlocal pos
        node = factor()
        while pos < n:
            t = toks[pos]
            if t.kind == "OP" and t.value in "*/":
                pos += 1
                node = A.BinOp(t.value, node, factor())
            else:
                break
        return node

    def factor():
        nonlocal pos
        node = unary()
        t = peek()
        if t is not None and t.kind == "OP" and t.value == "^":
            pos += 1
            node = A.BinOp("^", node, factor())
        return node

    def unary():
        nonlocal pos
        t = peek()
        if t is not None and t.kind == "OP" and t.value == "-":
            pos += 1
            return A.Unary("-", unary())
        return primary()

    def primary():
        nonlocal pos
        t = peek()
        if t is None:
            raise FormulaError("#NAME?", "unexpected end of formula")
        pos += 1
        if t.kind == "NUMBER":
            return A.Num(t.value)
        if t.kind == "REF":
            nxt = peek()
            if nxt is not None and nxt.kind == "COLON":
                pos += 1
                end = peek()
                if end is None or end.kind != "REF":
                    raise FormulaError("#NAME?", "range end must be a ref")
                pos += 1
                return A.Range(t.value, end.value)
            return A.Ref(t.value)
        if t.kind == "FUNC":
            if peek() is None or peek().kind != "LPAREN":
                raise FormulaError("#NAME?", "function must be followed by (")
            pos += 1
            args = []
            nxt = peek()
            if nxt is not None and nxt.kind != "RPAREN":
                args.append(expr())
                while peek() is not None and peek().kind == "COMMA":
                    pos += 1
                    args.append(expr())
            if peek() is None or peek().kind != "RPAREN":
                raise FormulaError("#NAME?", "missing )")
            pos += 1
            return A.Call(t.value, args)
        if t.kind == "LPAREN":
            node = expr()
            if peek() is None or peek().kind != "RPAREN":
                raise FormulaError("#NAME?", "missing )")
            pos += 1
            return node
        raise FormulaError("#NAME?", f"unexpected token {t.kind} at {t.pos}")

    node = expr()
    if pos != n:
        raise FormulaError("#NAME?", f"trailing tokens at {pos}")
    return node
