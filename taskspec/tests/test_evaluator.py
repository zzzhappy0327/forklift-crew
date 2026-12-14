"""T2 门禁：evaluator。用固定 resolver 喂值，不依赖 Sheet。"""
import pytest

from minisheet.parser import parse
from minisheet.evaluator import evaluate
from minisheet.errors import FormulaError

VALUES = {"A1": 10.0, "A2": 20.0, "A3": 30.0, "B1": 5.0}
RANGES = {("A1", "A3"): [10.0, 20.0, 30.0], ("A1", "B1"): [10.0, 5.0]}


def ev(text):
    return evaluate(parse(text),
                    lambda ref: VALUES.get(ref, 0.0),
                    lambda s, e: RANGES.get((s, e), []))


def test_arith_precedence():
    assert ev("1+2*3") == 7.0
    assert ev("(1+2)*3") == 9.0
    assert ev("10/4") == 2.5


def test_power_right_assoc_and_unary():
    assert ev("2^3^2") == 512.0
    assert ev("-2^2") == 4.0
    assert ev("3*-2") == -6.0


def test_refs():
    assert ev("A1+B1*2") == 20.0
    assert ev("Z9+1") == 1.0  # 空引用按 0


def test_functions_over_ranges():
    assert ev("SUM(A1:A3)") == 60.0
    assert ev("AVG(A1:A3)") == 20.0
    assert ev("MIN(A1:A3)") == 10.0
    assert ev("MAX(A1:B1)") == 10.0
    assert ev("COUNT(A1:A3)") == 3.0


def test_functions_mixed_args():
    assert ev("SUM(A1:A3, 5, B1)") == 70.0
    assert ev("AVG(10, 20)") == 15.0


def test_div_by_zero():
    with pytest.raises(FormulaError) as e:
        ev("1/0")
    assert e.value.code == "#DIV/0!"
    with pytest.raises(FormulaError) as e:
        ev("AVG(Z1:Z3)")  # 空区间
    assert e.value.code == "#DIV/0!"


def test_range_outside_call_is_value_error():
    with pytest.raises(FormulaError) as e:
        ev("A1:A3")
    assert e.value.code == "#VALUE!"


def test_unknown_function():
    with pytest.raises(FormulaError) as e:
        ev("NOPE(1)")
    assert e.value.code == "#NAME?"
