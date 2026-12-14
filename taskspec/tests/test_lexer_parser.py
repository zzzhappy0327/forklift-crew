"""T1 门禁：lexer + parser。"""
import pytest

from minisheet.lexer import tokenize
from minisheet.parser import parse
from minisheet import ast as A
from minisheet.errors import FormulaError


def kinds(text):
    return [t.kind for t in tokenize(text)]


def test_tokenize_numbers_refs_ops():
    toks = tokenize("A1+2.5*BC12")
    assert [t.kind for t in toks] == ["REF", "OP", "NUMBER", "OP", "REF"]
    assert toks[0].value == "A1"
    assert toks[2].value == 2.5
    assert toks[4].value == "BC12"


def test_tokenize_range_and_func():
    assert kinds("SUM(A1:B3)") == ["FUNC", "LPAREN", "REF", "COLON", "REF", "RPAREN"]


def test_tokenize_ignores_whitespace_and_case():
    toks = tokenize("  sum( a1 ) ")
    assert toks[0].kind == "FUNC" and toks[0].value == "SUM"
    assert toks[2].value == "A1"


def test_tokenize_bad_char_raises_name_error():
    with pytest.raises(FormulaError) as e:
        tokenize("1 $ 2")
    assert e.value.code == "#NAME?"


def test_parse_precedence():
    node = parse("1+2*3")
    assert isinstance(node, A.BinOp) and node.op == "+"
    assert isinstance(node.right, A.BinOp) and node.right.op == "*"


def test_parse_power_right_assoc():
    node = parse("2^3^2")
    assert isinstance(node, A.BinOp) and node.op == "^"
    assert isinstance(node.right, A.BinOp) and node.right.op == "^"
    assert isinstance(node.left, A.Num)


def test_parse_unary_binds_before_power():
    # SPEC §3: -2^2 == (-2)^2
    node = parse("-2^2")
    assert isinstance(node, A.BinOp) and node.op == "^"
    assert isinstance(node.left, A.Unary) and node.left.op == "-"


def test_parse_range_only_as_call_arg():
    node = parse("SUM(A1:B3, 5)")
    assert isinstance(node, A.Call) and node.name == "SUM"
    assert isinstance(node.args[0], A.Range)
    assert node.args[0].start == "A1" and node.args[0].end == "B3"
    assert isinstance(node.args[1], A.Num)


def test_parse_parens_and_ref():
    node = parse("(A1+1)*2")
    assert isinstance(node, A.BinOp) and node.op == "*"
    assert isinstance(node.left, A.BinOp)


def test_parse_syntax_error_raises():
    with pytest.raises(FormulaError):
        parse("1+*2")
    with pytest.raises(FormulaError):
        parse("(1+2")
