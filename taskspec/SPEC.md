# minisheet — 迷你电子表格公式引擎 · 规格全文

版本 1.0。演示任务：Forklift Crew 小队要协作交付的真实产物。一个带测试的
小型电子表格公式引擎库，纯 Python、零依赖。

## 1. 公开 API

```python
from minisheet import Sheet, FormulaError

s = Sheet()
s.set("A1", "42")          # 数字以字符串写入，按数值存储
s.set("A2", "hello")       # 非数字、非公式 → 文本
s.set("A3", "=A1*2+1")     # 以 = 开头 → 公式
s.get("A1")                # -> 42.0
s.get("A3")                # -> 85.0
s.get("Z9")                # 未设置的单元格 -> 0.0
```

- 单元格引用格式：`[A-Z]+[0-9]+`（列字母 + 行号，如 `A1`、`BC12`），大小写不敏感，内部统一大写。
- `set(ref, raw)`：raw 为字符串。`=` 开头解析为公式（解析失败时该单元格的值为 `#NAME?` 或 `#VALUE!` 错误串，见 §5）；能解析为数字的存为 float；其余存为文本。
- `get(ref)`：返回 float（数值）、str（文本或错误码）。公式单元格返回求值结果。

## 2. 公式语法

```
formula := expr
expr    := term (('+' | '-') term)*
term    := factor (('*' | '/') factor)*
factor  := unary ('^' factor)?            # ^ 右结合
unary   := '-' unary | primary
primary := NUMBER
         | REF                            # 单元格引用
         | FUNC '(' args ')'              # 函数调用
         | '(' expr ')'
args    := arg (',' arg)*
arg     := RANGE | expr
RANGE   := REF ':' REF                    # 仅允许作为函数参数出现
NUMBER  := [0-9]+ ('.' [0-9]+)?
FUNC    := SUM | AVG | MIN | MAX | COUNT  # 大小写不敏感
```

空白在词法阶段忽略。AST 节点类型固定为：`Num(value)`、`Ref(name)`、
`Range(start, end)`、`BinOp(op, left, right)`、`Unary(op, operand)`、
`Call(name, args)`，定义在 `minisheet/ast.py`，所有解析器实现必须产出这套节点。

## 3. 求值语义

- 四则与幂：`+ - * / ^`，`^` 右结合，优先级 `^` > 一元负号？否：一元负号作用于
  primary 之后、幂之前，即 `-2^2 = -(2^2) = -4`？**本规格定：一元负号先于幂**，
  即 `-2^2 = (-2)^2 = 4`。理由：grammar 中 factor 先取 unary 再处理 ^。
  （测试以此为准。）
- 引用空单元格 → 0.0；引用文本单元格参与算术 → `#VALUE!`。
- 除以 0 → `#DIV/0!`。
- 函数对参数求值：标量参数直接参与；区间参数展开为矩形区域内所有单元格，
  **只取数值单元格**（跳过空与文本）。`COUNT` 计数值单元格个数；
  `SUM` 求和；`AVG` 求平均（无数值时 `#DIV/0!`）；`MIN`/`MAX` 取最小/大
  （无数值时 `#VALUE!`）。
- 区间出现在函数参数之外 → `#VALUE!`。
- 未知函数名 → `#NAME?`；词法/语法错误 → `#NAME?`（set 时捕获）。

## 4. 依赖与循环引用

- 公式单元格求值时递归解析其引用的单元格（带本次求值的备忘录）。
- 若求值路径上出现回到自身（直接或间接），涉及的单元格 `get` 返回 `#CYCLE!`。
- 错误传播：公式引用的单元格若为错误值，该公式的结果为同一个错误码
  （文本值参与算术按 §3 给 `#VALUE!`，错误码不算文本，直接传播）。

## 5. 错误码一览

| 错误码 | 含义 |
|---|---|
| `#DIV/0!` | 除以 0；AVG 无数值 |
| `#VALUE!` | 类型不合（文本参与算术、区间误用、MIN/MAX 无数值） |
| `#NAME?` | 未知函数、词法/语法错误 |
| `#CYCLE!` | 循环引用 |

错误以字符串形式作为单元格值返回，不抛到 `get` 之外；
`FormulaError` 异常仅供库内部流转（携带 `.code` 属性）。

## 6. 模块划分（交付边界）

| 模块 | 职责 |
|---|---|
| `minisheet/errors.py` | `FormulaError` 异常（`.code`） |
| `minisheet/ast.py` | 六种 AST 节点（dataclass，字段如 §2） |
| `minisheet/lexer.py` | `tokenize(text) -> list[Token]`；Token 至少含 `.kind`、`.value`、`.pos` |
| `minisheet/parser.py` | `parse(text) -> Node`；内部先调 lexer |
| `minisheet/evaluator.py` | `evaluate(node, resolve_ref, resolve_range)`；resolve_ref(name)->float，resolve_range(start,end)->list[float]（已过滤为数值） |
| `minisheet/sheet.py` | `Sheet` 类：set/get、依赖求值、循环检测、错误传播 |
| `minisheet/__init__.py` | 导出 `Sheet`、`FormulaError` |

## 7. 验收

每个子任务的门禁 = 文件完整性检查 + 对应 pytest 测试全绿；
最终验收 = 全部测试在组装后的完整包上全绿。
