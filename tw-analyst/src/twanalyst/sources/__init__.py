"""各資料來源的收集器。每個模組提供純解析函式（方便測試）與 collect(ctx) -> 寫入筆數。"""


class PartialFailure(RuntimeError):
    """部分項目失敗：rows 為已寫入筆數，errors 為失敗項目說明。"""

    def __init__(self, rows: int, errors: list[str]):
        super().__init__("；".join(errors))
        self.rows = rows
        self.errors = errors
