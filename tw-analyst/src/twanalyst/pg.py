"""PostgreSQL 連線：包成和 sqlite3.Connection 相同的用法，其他模組不必分兩套寫法。

對應 sqlite3 的行為：
- 佔位符：`?` 與 `:name` 會換成 psycopg 的 `%s` 與 `%(name)s`。
- 資料列：row[0]、row["欄位"]（不分大小寫）、for v in row、dict(row)；找不到欄位時丟 IndexError。
- 參數：bool 存成 0/1、NaN 存成 NULL、date/datetime 存成 ISO 字串（和 sqlite3 預設相同）。
- 交易：每個指令各自 commit（autocommit），一筆失敗不會讓後面的指令跟著失敗；
  executemany 包在同一個交易裡，整批成功或整批取消。commit()/rollback() 因此沒有作用。
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from datetime import date, datetime
from typing import Any
from urllib.parse import unquote, urlsplit

# 建表時用的 advisory lock 代號（任意固定數字），避免兩個程序同時建表互相衝突。
_SCHEMA_LOCK = 7_464_103_001


def is_url(target: str) -> bool:
    return target.startswith(("postgresql://", "postgres://"))


def describe(url: str) -> str:
    """顯示用：主機、埠、帳號、資料庫，不含密碼。"""
    u = urlsplit(url)
    who = f"{unquote(u.username)}@" if u.username else ""
    port = f":{u.port}" if u.port else ""
    return f"PostgreSQL {who}{u.hostname or 'localhost'}{port}{u.path or ''}"


def convert(sql: str, named: bool) -> str:
    """把 sqlite3 的佔位符換成 psycopg 的；引號、註解內不動。% 一律寫成 %%（psycopg 會整段解析）。"""
    out: list[str] = []
    i, n = 0, len(sql)
    while i < n:
        ch = sql[i]
        if ch in ("'", '"'):
            j = i + 1
            while j < n:
                if sql[j] == ch:
                    if j + 1 < n and sql[j + 1] == ch:  # '' 或 "" 是跳脫
                        j += 2
                        continue
                    break
                j += 1
            out.append(sql[i:j + 1].replace("%", "%%"))
            i = j + 1
        elif sql.startswith("--", i):
            j = sql.find("\n", i)
            j = n if j < 0 else j
            out.append(sql[i:j].replace("%", "%%"))
            i = j
        elif sql.startswith("/*", i):
            j = sql.find("*/", i + 2)
            j = n if j < 0 else j + 2
            out.append(sql[i:j].replace("%", "%%"))
            i = j
        elif ch == "%":
            out.append("%%")
            i += 1
        elif ch == "?":
            if named:
                raise ValueError("參數是 dict 時，SQL 要用 :名稱 佔位符，不能用 ?")
            out.append("%s")
            i += 1
        elif ch == ":" and sql.startswith("::", i):
            out.append("::")
            i += 2
        elif ch == ":" and i + 1 < n and (sql[i + 1].isalpha() or sql[i + 1] == "_"):
            j = i + 1
            while j < n and (sql[j].isalnum() or sql[j] == "_"):
                j += 1
            if not named:
                raise ValueError("SQL 用 :名稱 佔位符時，參數要是 dict")
            out.append(f"%({sql[i + 1:j]})s")
            i = j
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def adapt(v: Any) -> Any:
    if type(v).__module__ == "numpy" and hasattr(v, "item"):
        v = v.item()
    if isinstance(v, bool):
        return int(v)
    if isinstance(v, float) and math.isnan(v):
        return None
    if isinstance(v, datetime):
        return v.isoformat(" ")
    if isinstance(v, date):
        return v.isoformat()
    return v


def adapt_params(params: Any) -> Any:
    if isinstance(params, Mapping):
        return {k: adapt(v) for k, v in params.items()}
    return tuple(adapt(v) for v in params)


def prepare(sql: str, params: Any) -> tuple[str, Any]:
    if params is None or len(params) == 0:
        return sql, None  # 沒有參數時 psycopg 不解析佔位符，SQL 原樣送出
    return convert(sql, isinstance(params, Mapping)), adapt_params(params)


class _Columns:
    __slots__ = ("names", "index")

    def __init__(self, names: tuple[str, ...]):
        self.names = names
        self.index: dict[str, int] = {}
        for i, name in enumerate(names):
            self.index.setdefault(name.lower(), i)


class Row:
    """和 sqlite3.Row 相同的用法。"""

    __slots__ = ("_cols", "_values")

    def __init__(self, cols: _Columns, values: Sequence[Any]):
        self._cols = cols
        self._values = tuple(values)

    def keys(self) -> list[str]:
        return list(self._cols.names)

    def __getitem__(self, key: Any) -> Any:
        if isinstance(key, (int, slice)):
            return self._values[key]
        i = self._cols.index.get(str(key).lower())
        if i is None:
            raise IndexError("No item with that key")
        return self._values[i]

    def __iter__(self):
        return iter(self._values)

    def __len__(self) -> int:
        return len(self._values)

    def __eq__(self, other: object) -> bool:
        return isinstance(other, Row) and self._cols.names == other._cols.names and self._values == other._values

    def __hash__(self) -> int:
        return hash((self._cols.names, self._values))

    def __repr__(self) -> str:
        return f"Row({dict(zip(self._cols.names, self._values))!r})"


def row_factory(cursor):
    cols = _Columns(tuple(d.name for d in cursor.description or ()))
    return lambda values: Row(cols, values)


class PgConnection:
    dialect = "postgresql"

    def __init__(self, raw, url: str):
        self.raw = raw
        self.url = url

    def cursor(self):
        return self.raw.cursor(row_factory=row_factory)

    def execute(self, sql: str, params: Any = None):
        cur = self.cursor()
        cur.execute(*prepare(sql, params))
        return cur

    def executemany(self, sql: str, seq_of_params):
        rows = list(seq_of_params)
        cur = self.cursor()
        if not rows:
            return cur
        query = convert(sql, isinstance(rows[0], Mapping))
        with self.raw.transaction():
            cur.executemany(query, [adapt_params(r) for r in rows])
        return cur

    def executescript(self, script: str) -> None:
        for stmt in script.split(";"):
            if stmt.strip():
                self.execute(stmt)

    def commit(self) -> None:
        self.raw.commit()

    def rollback(self) -> None:
        self.raw.rollback()

    def close(self) -> None:
        self.raw.close()


def connect(url: str, schema: str) -> PgConnection:
    try:
        import psycopg
    except ImportError as e:
        raise RuntimeError('要使用 PostgreSQL，請先安裝驅動：pip install -e ".[postgres]"') from e
    raw = psycopg.connect(url, autocommit=True, connect_timeout=15)
    conn = PgConnection(raw, url)
    conn.execute("SELECT pg_advisory_lock(%s)" % _SCHEMA_LOCK)
    try:
        conn.executescript(schema)
    finally:
        conn.execute("SELECT pg_advisory_unlock(%s)" % _SCHEMA_LOCK)
    return conn
