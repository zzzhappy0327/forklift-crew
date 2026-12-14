"""minisheet 语法分析：递归下降，按 SPEC §2 文法产出 ast 节点。

文法：
  expr    := term (('+'|'-') term)*
  term    := factor (('*'|'/') factor)*
  factor  := unary ('^' factor)?      # ^ 右结合；一元负号先于 ^
  unary   := '-' unary | primary
  primary := NUMBER | REF (':' REF)? | FUNC '(' args ')' | '(' expr ')'
"""
from . import ast as A
from .errors import FormulaError
from .lexer import tokenize


class _Parser:
    def __init__(self, toks):
        self.toks = toks
        self.i = 0

    def peek(self):
        return self.toks[self.i] if self.i < len(self.toks) else None

    def next(self):
        tok = self.peek()
        self.i += 1
        return tok

    def expect(self, kind):
        tok = self.peek()
        if tok is None or tok.kind != kind:
            raise FormulaError("#NAME?", f"expected {kind}, got {tok}")
        return self.next()

    def parse_expr(self):
        node = self.parse_term()
        while True:
            tok = self.peek()
            if tok and tok.kind == "OP" and tok.value in "+-":
                self.next()
                node = A.BinOp(tok.value, node, self.parse_term())
            else:
                return node

    def parse_term(self):
        node = self.parse_factor()
        while True:
            tok = self.peek()
            if tok and tok.kind == "OP" and tok.value in "*/":
                self.next()
                node = A.BinOp(tok.value, node, self.parse_factor())
            else:
                return node

    def parse_factor(self):
        node = self.parse_unary()
        tok = self.peek()
        if tok and tok.kind == "OP" and tok.value == "^":
            self.next()
            node = A.BinOp("^", node, self.parse_factor())  # 右结合
        return node

    def parse_unary(self):
        tok = self.peek()
        if tok and tok.kind == "OP" and tok.value == "-":
            self.next()
            return A.Unary("-", self.parse_unary())
        return self.parse_primary()

    def parse_primary(self):
        tok = self.next()
        if tok is None:
            raise FormulaError("#NAME?", "unexpected end of formula")
        if tok.kind == "NUMBER":
            return A.Num(tok.value)
        if tok.kind == "REF":
            nxt = self.peek()
            if nxt and nxt.kind == "COLON":
                self.next()
                end = self.expect("REF")
                return A.Range(tok.value, end.value)
            return A.Ref(tok.value)
        if tok.kind == "FUNC":
            self.expect("LPAREN")
            args = []
            nxt = self.peek()
            if not (nxt and nxt.kind == "RPAREN"):
                args.append(self.parse_expr())
                while True:
                    nxt = self.peek()
                    if nxt and nxt.kind == "COMMA":
                        self.next()
                        args.append(self.parse_expr())
                    else:
                        break
            self.expect("RPAREN")
            return A.Call(tok.value, args)
        if tok.kind == "LPAREN":
            node = self.parse_expr()
            self.expect("RPAREN")
            return node
        raise FormulaError("#NAME?", f"unexpected token {tok.kind} at {tok.pos}")


def parse(text: str):
    toks = tokenize(text)
    if not toks:
        raise FormulaError("#NAME?", "empty formula")
    parser = _Parser(toks)
    node = parser.parse_expr()
    if parser.i != len(toks):
        raise FormulaError("#NAME?", f"trailing tokens at {parser.i}")
    return node
