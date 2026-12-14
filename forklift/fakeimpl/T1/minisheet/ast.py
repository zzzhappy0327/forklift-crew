"""minisheet AST 节点。所有解析器实现都必须产出这套节点（SPEC §2）。"""
from dataclasses import dataclass


@dataclass
class Num:
    value: float


@dataclass
class Ref:
    name: str  # 统一大写，如 "A1"、"BC12"


@dataclass
class Range:
    start: str  # 左上引用，如 "A1"
    end: str    # 右下引用，如 "B3"


@dataclass
class BinOp:
    op: str  # '+', '-', '*', '/', '^'
    left: object
    right: object


@dataclass
class Unary:
    op: str  # '-'
    operand: object


@dataclass
class Call:
    name: str  # 统一大写函数名
    args: list
