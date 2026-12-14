"""minisheet 词法分析：公式字符串 -> Token 列表（SPEC §2）。"""
import re
from dataclasses import dataclass

from .errors import FormulaError

_NUMBER = re.compile(r"[0-9]+(?:\.[0-9]+)?")
_REF = re.compile(r"[A-Za-z]+[0-9]+")
_WORD = re.compile(r"[A-Za-z]+")
_OPS = set("+-*/^")


@dataclass
class Token:
    kind: str    # NUMBER / REF / FUNC / OP / LPAREN / RPAREN / COMMA / COLON
    value: object
    pos: int


def tokenize(text: str) -> list:
    toks = []
    i, n = 0, len(text)
    while i < n:
        ch = text[i]
        if ch.isspace():
            i += 1
            continue
        m = _NUMBER.match(text, i)
        if m:
            toks.append(Token("NUMBER", float(m.group()), i))
            i = m.end()
            continue
        m = _REF.match(text, i)
        if m:
            toks.append(Token("REF", m.group().upper(), i))
            i = m.end()
            continue
        m = _WORD.match(text, i)
        if m:
            # 纯字母后跟 '(' 才算函数名；其余纯字母不是合法记号
            j = m.end()
            k = j
            while k < n and text[k].isspace():
                k += 1
            if k < n and text[k] == "(":
                toks.append(Token("FUNC", m.group().upper(), i))
                i = j
                continue
            raise FormulaError("#NAME?", f"bad name at {i}: {m.group()!r}")
        if ch in _OPS:
            toks.append(Token("OP", ch, i))
            i += 1
            continue
        if ch == "(":
            toks.append(Token("LPAREN", ch, i))
        elif ch == ")":
            toks.append(Token("RPAREN", ch, i))
        elif ch == ",":
            toks.append(Token("COMMA", ch, i))
        elif ch == ":":
            toks.append(Token("COLON", ch, i))
        else:
            raise FormulaError("#NAME?", f"unexpected char at {i}: {ch!r}")
        i += 1
    return toks
