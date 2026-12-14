from dataclasses import dataclass
import re

from .errors import FormulaError


@dataclass(frozen=True)
class Token:
    kind: str
    value: str | float
    pos: int


_NUMBER_RE = re.compile(r"[0-9]+(?:\.[0-9]+)?")
_REF_RE = re.compile(r"[A-Za-z]+[0-9]+")
_IDENT_RE = re.compile(r"[A-Za-z]+")
_OPERATORS = set("+-*/^")
_PUNCTUATION = {
    "(": "LPAREN",
    ")": "RPAREN",
    ",": "COMMA",
    ":": "COLON",
}


def tokenize(text: str) -> list[Token]:
    """Convert formula text into tokens, omitting whitespace."""
    tokens: list[Token] = []
    pos = 0
    while pos < len(text):
        char = text[pos]
        if char.isspace():
            pos += 1
            continue

        number_match = _NUMBER_RE.match(text, pos)
        if number_match is not None:
            value = float(number_match.group(0))
            tokens.append(Token("NUMBER", value, pos))
            pos = number_match.end()
            continue

        ref_match = _REF_RE.match(text, pos)
        if ref_match is not None:
            value = ref_match.group(0)
            tokens.append(Token("REF", value.upper(), pos))
            pos = ref_match.end()
            continue

        ident_match = _IDENT_RE.match(text, pos)
        if ident_match is not None:
            value = ident_match.group(0).upper()
            tokens.append(Token("FUNC", value, pos))
            pos = ident_match.end()
            continue

        if char in _OPERATORS:
            tokens.append(Token("OP", char, pos))
            pos += 1
            continue

        punctuation_kind = _PUNCTUATION.get(char)
        if punctuation_kind is not None:
            tokens.append(Token(punctuation_kind, char, pos))
            pos += 1
            continue

        raise FormulaError("#NAME?")

    return tokens
