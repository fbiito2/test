"""各資料來源的收集器。每個模組提供純解析函式（方便測試）與 collect(ctx) -> 寫入筆數。"""


from datetime import date, timedelta


class PartialFailure(RuntimeError):
    """部分項目失敗：rows 為已寫入筆數，errors 為失敗項目說明。"""

    def __init__(self, rows: int, errors: list[str]):
        super().__init__("；".join(errors))
        self.rows = rows
        self.errors = errors


def resume_from(conn, source: str, series_id: str, start: str, overlap_days: int = 14) -> str:
    """可以指定起始日的來源，這次要從哪一天收起：資料庫裡還沒有這個序列就從 start；有的話從最後一筆往前 overlap_days 天
    （來源事後更正最近幾天的數字時跟著更新），但不早於 start。"""
    from twanalyst import store

    last = store.max_date(conn, "series_obs", "source=? AND series_id=?", (source, series_id))
    if not last:
        return start
    return max(start, (date.fromisoformat(str(last)[:10]) - timedelta(days=overlap_days)).isoformat())
