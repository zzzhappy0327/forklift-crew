class FormulaError(Exception):
    """An error raised while parsing or evaluating a formula."""

    def __init__(self, code: str):
        self.code = code
        super().__init__(code)
