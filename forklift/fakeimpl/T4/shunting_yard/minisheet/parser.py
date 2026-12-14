"""候选 B：调度场（shunting-yard）解析器。

先把中缀记号流转成 RPN，再由 RPN 建 AST。实现走直白路线：
输出队列与算符栈用列表拼接/切片维护（长公式下是平方级开销）。
文法与 SPEC §2 一致；注意本规格一元负号先于 ^（-2^2 = (-2)^2），
故 NEG 的优先级设为高于 ^。
"""
from . import ast as A
from .errors import FormulaError
from .lexer import tokenize

_PREC = {"+": 1, "-": 1, "*": 2, "/": 2, "^": 3, "NEG": 4, ":": 5}
_RIGHT_ASSOC = {"^", "NEG"}


def _to_rpn(toks):
    out = []       # RPN 项：AST 叶子 | ("BIN",op) | ("NEG",) | ("RANGE",) | ("CALL",name,argc)
    stack = []     # 算符栈：("BIN",op) | ("NEG",) | ("COLON",) | ("FUNC",name) | ("LP", is_call)
    argc_stack = []  # 与 call 左括号对应的参数计数
    prev = None    # 上一个记号 kind，用于判定一元负号

    def push_op(item, sym):
        nonlocal out, stack
        prec = _PREC[sym]
        while stack and stack[-1][0] in ("BIN", "NEG", "COLON"):
            top = stack[-1]
            tsym = ":" if top[0] == "COLON" else (top[1] if top[0] == "BIN" else "NEG")
            tprec = _PREC[tsym]
            if tprec > prec or (tprec == prec and sym not in _RIGHT_ASSOC):
                out = out + [stack[-1]]
                stack = stack[:-1]
            else:
                break
        stack = stack + [item]

    for tok in toks:
        kind = tok.kind
        if kind == "NUMBER":
            out = out + [A.Num(tok.value)]
        elif kind == "REF":
            out = out + [A.Ref(tok.value)]
        elif kind == "FUNC":
            stack = stack + [("FUNC", tok.value)]
        elif kind == "COLON":
            push_op(("COLON",), ":")
        elif kind == "OP":
            unary_ctx = prev in (None, "OP", "LPAREN", "COMMA", "COLON")
            if tok.value == "-" and unary_ctx:
                push_op(("NEG",), "NEG")
            else:
                push_op(("BIN", tok.value), tok.value)
        elif kind == "LPAREN":
            is_call = bool(stack and stack[-1][0] == "FUNC")
            stack = stack + [("LP", is_call)]
            if is_call:
                argc_stack = argc_stack + [1]
        elif kind == "COMMA":
            while stack and stack[-1][0] != "LP":
                out = out + [stack[-1]]
                stack = stack[:-1]
            if not stack:
                raise FormulaError("#NAME?", "comma outside parentheses")
            if not argc_stack:
                raise FormulaError("#NAME?", "comma outside function call")
            argc_stack = argc_stack[:-1] + [argc_stack[-1] + 1]
        elif kind == "RPAREN":
            while stack and stack[-1][0] != "LP":
                out = out + [stack[-1]]
                stack = stack[:-1]
            if not stack:
                raise FormulaError("#NAME?", "unbalanced )")
            is_call = stack[-1][1]
            stack = stack[:-1]
            if is_call:
                argc = argc_stack[-1]
                argc_stack = argc_stack[:-1]
                if not stack or stack[-1][0] != "FUNC":
                    raise FormulaError("#NAME?", "function call mismatch")
                name = stack[-1][1]
                stack = stack[:-1]
                out = out + [("CALL", name, argc)]
        else:  # pragma: no cover
            raise FormulaError("#NAME?", f"unexpected token {kind}")
        prev = kind
    while stack:
        top = stack[-1]
        if top[0] == "LP":
            raise FormulaError("#NAME?", "unbalanced (")
        out = out + [top]
        stack = stack[:-1]
    return out


def _build(rpn):
    vals = []
    for item in rpn:
        if isinstance(item, tuple):
            tag = item[0]
            if tag == "BIN":
                if len(vals) < 2:
                    raise FormulaError("#NAME?", "missing operand")
                right = vals.pop()
                left = vals.pop()
                vals.append(A.BinOp(item[1], left, right))
            elif tag == "NEG":
                if not vals:
                    raise FormulaError("#NAME?", "missing operand")
                vals.append(A.Unary("-", vals.pop()))
            elif tag == "COLON":
                if len(vals) < 2:
                    raise FormulaError("#NAME?", "bad range")
                end = vals.pop()
                start = vals.pop()
                if not (isinstance(start, A.Ref) and isinstance(end, A.Ref)):
                    raise FormulaError("#NAME?", "range needs two refs")
                vals.append(A.Range(start.name, end.name))
            elif tag == "CALL":
                argc = item[2]
                if len(vals) < argc:
                    raise FormulaError("#NAME?", "missing call args")
                args = vals[len(vals) - argc:] if argc else []
                if argc:
                    del vals[len(vals) - argc:]
                vals.append(A.Call(item[1], list(args)))
            else:  # pragma: no cover
                raise FormulaError("#NAME?", f"bad rpn item {item!r}")
        else:
            vals.append(item)
    if len(vals) != 1:
        raise FormulaError("#NAME?", "malformed formula")
    return vals[0]


def parse(text: str):
    toks = tokenize(text)
    if not toks:
        raise FormulaError("#NAME?", "empty formula")
    return _build(_to_rpn(toks))
