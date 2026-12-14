"""T3 门禁：Sheet 集成（存储、依赖、循环、错误传播）。"""
from minisheet import Sheet


def make():
    s = Sheet()
    s.set("A1", "10")
    s.set("A2", "20")
    s.set("A3", "30")
    return s


def test_plain_values():
    s = make()
    assert s.get("A1") == 10.0
    assert s.get("Z9") == 0.0
    s.set("B1", "hello")
    assert s.get("B1") == "hello"


def test_formula_and_dependency_chain():
    s = make()
    s.set("B1", "=A1+A2")
    s.set("B2", "=B1*2")
    assert s.get("B1") == 30.0
    assert s.get("B2") == 60.0
    s.set("A1", "1")  # 改上游，下游跟着变
    assert s.get("B2") == 42.0


def test_ranges_and_functions():
    s = make()
    s.set("B1", "=SUM(A1:A3)")
    s.set("B2", "=AVG(A1:A3)+COUNT(A1:A3)")
    assert s.get("B1") == 60.0
    assert s.get("B2") == 23.0


def test_range_skips_text_and_empty():
    s = make()
    s.set("A2", "text")
    s.set("B1", "=SUM(A1:A3)")
    assert s.get("B1") == 40.0


def test_cycle_direct_and_indirect():
    s = Sheet()
    s.set("A1", "=A1+1")
    assert s.get("A1") == "#CYCLE!"
    s.set("B1", "=C1+1")
    s.set("C1", "=B1+1")
    assert s.get("B1") == "#CYCLE!"
    assert s.get("C1") == "#CYCLE!"


def test_errors():
    s = make()
    s.set("B1", "=1/0")
    assert s.get("B1") == "#DIV/0!"
    s.set("B2", "=A1+Z1:Z3")  # 区间误用（解析期或求值期都应报错）
    assert s.get("B2") in ("#VALUE!", "#NAME?")
    s.set("B3", "=NOPE(1)")
    assert s.get("B3") == "#NAME?"


def test_error_propagation_and_text_arith():
    s = make()
    s.set("B1", "=1/0")
    s.set("B2", "=B1+1")
    assert s.get("B2") == "#DIV/0!"
    s.set("C1", "text")
    s.set("C2", "=C1+1")
    assert s.get("C2") == "#VALUE!"


def test_case_insensitive_refs():
    s = make()
    s.set("b1", "=a1+a2")
    assert s.get("B1") == 30.0
