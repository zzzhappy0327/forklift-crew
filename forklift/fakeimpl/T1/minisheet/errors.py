"""minisheet 错误类型：内部流转用异常，携带电子表格错误码。"""


class FormulaError(Exception):
    """公式相关错误。.code 是电子表格错误码，如 '#DIV/0!'。"""

    def __init__(self, code: str, message: str = ""):
        super().__init__(message or code)
        self.code = code
