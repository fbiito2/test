"""儲存層。預設用 SQLite，資料存在 data/twanalyst.db（不進 git）；
設定 TWANALYST_DATABASE_URL（postgresql://...）則改用 PostgreSQL，見 pg.py。

series_obs 是通用時間序列表，source / series_id 命名規則：
  finmind／nyfed／bls／epu／frb  總經序列（settings.yaml 的 macro_series）：series_id 是自己取的 id，例：finmind US10Y、
             nyfed EFFR、bls US_CPI、epu US_EPU、frb USD_BROAD（月資料的日期記在當月 1 日；見 sources/macro.py）。
             資料庫裡 source＝fred 的列是 2026-12-21 以前向 FRED 收的，程式已經不讀
  gpr       GPRD、GPRD_ACT、GPRD_THREAT（日）；GPR、GPRT、GPRA、GPRC_TWN、GPRC_CHN、GPRC_USA（月，日期為月初）
  gdelt      <主題>:count、<主題>:norm、<主題>:tone
  polymarket <market id>                        值為 Yes 機率（每次收集存一筆，用來算週變化）
  twse       TAIEX、TradeValue
  tpex       TPEX_INDEX、inst:<法人別>:net
  finmind    TRI:TAIEX、TRI:TPEx、inst:<name>:net、margin:<name>:TodayBalance
  ptt        posts、mention:<代號>、bull:<代號>、bear:<代號>（只存每日計數；bull／bear 是標題寫「[標的]…多／空」的篇數）
  ndc        國發會景氣指標（月，日期為「資料月份後第二個月的 1 日」，見 sources/ndc.py）：leading、leading_cyc、
             coincident、lagging、score、export_orders
  noaa       ONI（聖嬰指數，三個月移動平均；日期為「季的最後一個月的下個月 1 日」，見 sources/noaa.py）

新聞與公告：
  articles       GDELT 主題標題（theme＝主題代號）與中央社 RSS（theme＝cna，category＝RSS 分類，summary＝導言）
  announcements  上市櫃公司重大訊息（證交所／櫃買 OpenAPI，每天只給最近一天，要每天收）

收集紀錄：
  fetch_log      一個請求成功收到的時間（2026-12-21 起，目前只有 GDELT 用：unit＝<主題>:volraw／artlist／tone，每成功一次加一列）。
                 series_obs 沒有記「什麼時候收的」，而 GDELT 有時一整天都不給前一天的資料：用這張表判斷今天收過了沒有，
                 也用 run_at＋attempt 看「成功之後緊接著送的那個請求過了沒有」（見 sources/gdelt.py）

權重檢討：
  screen_scores  每份正式週報的整份篩選（每檔五項分數與總分），期滿後補上之後的還原報酬（見 weights.py）

全市場篩選用的表：
  universe_prices  上市櫃公司的每日收盤價與成交金額（未還原；只給篩選用，資料量大所以欄位精簡）
  universe         篩選名單：依近期平均成交金額排名，member=1 的才補歷史、才參與篩選
  disposals        處置股票（證交所／櫃買公布的處置期間）：處置中的股票不列入推薦
  listings         上市櫃公司在目前市場的上市／上櫃日期（官方公司基本資料表）：這一天之前（興櫃）與之後的前五個交易日
                   沒有漲跌幅限制，還原股價時用來判斷「超過漲跌停」的規則從哪一天起適用
  securities       追蹤中的代號（觀察清單、持股、推薦過的標的）的名稱與市場別，以及除權息資料上次向 FinMind 查到哪一天
                   （月營收表查不到 ETF 的名稱，所以另外存）
"""

from __future__ import annotations

import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Sequence

from twanalyst import pg

# sqlite3.Connection 或 pg.PgConnection（用法相同）
Connection = Any

# 兩種資料庫共用的欄位定義（SQLite 語法）；PostgreSQL 版由 pg_schema() 轉換。
SCHEMA = """
CREATE TABLE IF NOT EXISTS series_obs (
  source TEXT NOT NULL, series_id TEXT NOT NULL, date TEXT NOT NULL, value REAL,
  PRIMARY KEY (source, series_id, date));

CREATE TABLE IF NOT EXISTS prices (
  code TEXT NOT NULL, date TEXT NOT NULL,
  open REAL, high REAL, low REAL, close REAL, volume REAL,
  ref_next REAL,              -- 櫃買 OpenAPI 的「次日參考價」，無 FinMind 時用來還原除權息
  source TEXT NOT NULL,       -- finmind | twse_openapi | tpex_openapi
  PRIMARY KEY (code, date));

CREATE TABLE IF NOT EXISTS price_events (
  code TEXT NOT NULL, date TEXT NOT NULL, kind TEXT NOT NULL, source TEXT NOT NULL,
  before_price REAL, ref_price REAL, cash_amount REAL, note TEXT,
  PRIMARY KEY (code, date, kind, source));

CREATE TABLE IF NOT EXISTS revenue (
  code TEXT NOT NULL, ym TEXT NOT NULL, market TEXT, name TEXT, industry TEXT,
  revenue REAL, last_year_revenue REAL, mom REAL, yoy REAL,
  cum_revenue REAL, cum_last_year REAL, cum_yoy REAL, note TEXT, published TEXT,
  PRIMARY KEY (code, ym));

CREATE TABLE IF NOT EXISTS valuation (
  code TEXT NOT NULL, date TEXT NOT NULL, pe REAL, dividend_yield REAL, pb REAL, source TEXT,
  PRIMARY KEY (code, date));

CREATE TABLE IF NOT EXISTS articles (
  theme TEXT NOT NULL, url TEXT NOT NULL, title TEXT, seendate TEXT, domain TEXT,
  language TEXT, sourcecountry TEXT, fetched_at TEXT,
  PRIMARY KEY (theme, url));

CREATE TABLE IF NOT EXISTS pm_markets (
  market_id TEXT PRIMARY KEY, event_slug TEXT, event_title TEXT, question TEXT, end_date TEXT,
  volume REAL, prob_yes REAL, one_week_change REAL, updated_at TEXT, query TEXT, active INTEGER);

CREATE TABLE IF NOT EXISTS runs (
  id INTEGER PRIMARY KEY AUTOINCREMENT, started_at TEXT, finished_at TEXT, source TEXT,
  status TEXT, rows INTEGER, message TEXT);

CREATE TABLE IF NOT EXISTS reports (
  id INTEGER PRIMARY KEY AUTOINCREMENT, created_at TEXT, as_of TEXT, model TEXT, served_model TEXT,
  fallback_ran INTEGER, input_tokens INTEGER, output_tokens INTEGER, cost_usd REAL,
  factpack_json TEXT, output_json TEXT, markdown_path TEXT, dry_run INTEGER);

CREATE TABLE IF NOT EXISTS predictions (
  report_id INTEGER NOT NULL, code TEXT NOT NULL, prob_up REAL NOT NULL, base_rate REAL,
  start_date TEXT NOT NULL, horizon_days INTEGER NOT NULL, end_date TEXT,
  outcome_return REAL, outcome_up INTEGER, brier REAL, base_brier REAL, scored_at TEXT,
  role TEXT,                  -- pick（推薦）| passed（進了候選但沒推薦）| holding（持股）| watch（觀察清單）；舊資料為 NULL
  PRIMARY KEY (report_id, code));

CREATE TABLE IF NOT EXISTS universe_prices (
  code TEXT NOT NULL, date TEXT NOT NULL, close REAL, volume REAL, value REAL,
  PRIMARY KEY (code, date)) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS universe (
  code TEXT PRIMARY KEY, name TEXT, market TEXT, industry TEXT,
  avg_value REAL, value_rank INTEGER, member INTEGER,
  history_from TEXT,          -- 已經向 FinMind 補過從這一天起的歷史；NULL 表示還沒補
  updated TEXT);

CREATE TABLE IF NOT EXISTS disposals (
  code TEXT NOT NULL, start_date TEXT NOT NULL, end_date TEXT NOT NULL, name TEXT, measure TEXT, source TEXT,
  PRIMARY KEY (code, start_date));

CREATE TABLE IF NOT EXISTS securities (
  code TEXT PRIMARY KEY, name TEXT, market TEXT,
  events_checked TEXT,        -- 上次向 FinMind 查這個代號除權息／減資資料的日期；NULL 表示沒查過
  updated TEXT);

CREATE TABLE IF NOT EXISTS listings (
  code TEXT PRIMARY KEY, market TEXT,
  listed TEXT,                -- 在目前這個市場（上市或上櫃）的掛牌日期
  updated TEXT);

CREATE TABLE IF NOT EXISTS announcements (
  code TEXT NOT NULL, ann_date TEXT NOT NULL, ann_time TEXT NOT NULL, subject TEXT NOT NULL,
  name TEXT, market TEXT, clause TEXT, fact_date TEXT, body TEXT, fetched_at TEXT,
  PRIMARY KEY (code, ann_date, ann_time, subject));

CREATE TABLE IF NOT EXISTS screen_scores (
  report_id INTEGER NOT NULL, code TEXT NOT NULL,
  start_date TEXT NOT NULL,   -- 篩選時最後一個收盤日（報酬從這天起算）
  horizon_days INTEGER NOT NULL,
  rank INTEGER, score REAL, macro REAL, industry REAL, news REAL, momentum REAL, revenue REAL,
  outcome_return REAL, scored_at TEXT,
  PRIMARY KEY (report_id, code));

CREATE TABLE IF NOT EXISTS fetch_log (
  source TEXT NOT NULL, unit TEXT NOT NULL,
  fetched_at TEXT NOT NULL,   -- 收到回應的時間（UTC）
  run_at TEXT,                -- 那一輪收集開始的時間（UTC），同一輪的列這一欄相同
  attempt INTEGER,            -- 那一輪的第幾次請求（被擋的也算一次，所以連號＝成功之後緊接著的那個也過了）
  rows INTEGER,
  PRIMARY KEY (source, unit, fetched_at));

CREATE TABLE IF NOT EXISTS stock_news (
  code TEXT NOT NULL,
  published TEXT NOT NULL,    -- 媒體發布的時間（UTC，YYYY-MM-DD HH:MM:SS）
  title TEXT NOT NULL,        -- 原樣存（後面可能帶媒體名稱）；整理在 stocknews.py
  source TEXT, link TEXT, fetched_at TEXT,
  PRIMARY KEY (code, published, title));
"""

# 表已經存在時 CREATE TABLE IF NOT EXISTS 不會補新欄位：舊資料庫缺的欄位在連線時補上（表, 欄位, SQLite 型別）
ADDED_COLUMNS = [("predictions", "role", "TEXT"), ("articles", "category", "TEXT"), ("articles", "summary", "TEXT")]


TABLES = ["series_obs", "prices", "price_events", "revenue", "valuation", "articles", "pm_markets",
          "runs", "reports", "predictions", "universe_prices", "universe", "disposals", "securities", "listings",
          "announcements", "screen_scores", "fetch_log", "stock_news"]
IDENTITY_TABLES = ["runs", "reports"]  # id 自動編號的表


def utcnow() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def pg_schema() -> str:
    """REAL 改成 DOUBLE PRECISION（PostgreSQL 的 REAL 只有單精度）、INTEGER 改成 BIGINT、自動編號改成 IDENTITY。"""
    s = SCHEMA.replace("INTEGER PRIMARY KEY AUTOINCREMENT", "BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY")
    s = s.replace(" WITHOUT ROWID", "")  # SQLite 專用（省掉一份索引）；PostgreSQL 沒有這個寫法
    s = re.sub(r"\bREAL\b", "DOUBLE PRECISION", s)
    return re.sub(r"\bINTEGER\b", "BIGINT", s)


def describe(target: Path | str) -> str:
    t = str(target)
    return pg.describe(t) if pg.is_url(t) else f"SQLite {t}"


def same_target(a: Path | str, b: Path | str) -> bool:
    """兩個 connect() 目標是否為同一個資料庫（PostgreSQL 比 帳號@主機:埠/資料庫；SQLite 比實際路徑）。"""
    a, b = str(a), str(b)
    if pg.is_url(a) or pg.is_url(b):
        return describe(a) == describe(b)
    if ":memory:" in (a, b):
        return False
    return Path(a).resolve() == Path(b).resolve()


def is_postgres(conn: Connection) -> bool:
    return getattr(conn, "dialect", "") == "postgresql"


def connect(target: Path | str) -> Connection:
    """target 是 SQLite 檔案路徑（或 :memory:），或 postgresql:// 開頭的連線網址。"""
    t = str(target)
    if pg.is_url(t):
        conn = pg.connect(t, pg_schema())
        migrate(conn)
        return conn
    if t != ":memory:":
        Path(t).parent.mkdir(parents=True, exist_ok=True)
    # timeout：另一個程序（例如排程中的 collect）正在寫入時，最多等 30 秒再放棄。
    conn = sqlite3.connect(t, timeout=30)
    conn.row_factory = sqlite3.Row
    if t != ":memory:":
        conn.execute("PRAGMA journal_mode=WAL")
    conn.executescript(SCHEMA)
    migrate(conn)
    return conn


def migrate(conn: Connection) -> None:
    """補上舊資料庫缺少的欄位（兩種資料庫的 ALTER TABLE … ADD COLUMN 寫法相同）。"""
    for table, column, sql_type in ADDED_COLUMNS:
        if column not in table_columns(conn, table):
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {sql_type}")
    conn.commit()


def read_df(conn: Connection, sql: str, params: Sequence = ()):
    """查詢結果轉成 DataFrame。SQLite 照舊用 pandas.read_sql_query；pandas 不支援其他 DBAPI 連線，PostgreSQL 自己組。"""
    import pandas as pd

    if isinstance(conn, sqlite3.Connection):
        return pd.read_sql_query(sql, conn, params=params)
    cur = conn.execute(sql, params)
    cols = [d.name for d in cur.description]
    return pd.DataFrame.from_records([tuple(r) for r in cur.fetchall()], columns=cols, coerce_float=True)


def insert_returning_id(conn: Connection, sql: str, params: Sequence) -> int:
    """執行 INSERT 並回傳新列的 id（SQLite 用 lastrowid；PostgreSQL 沒有 lastrowid，用 RETURNING）。"""
    if is_postgres(conn):
        return int(conn.execute(sql + " RETURNING id", params).fetchone()[0])
    return int(conn.execute(sql, params).lastrowid)


def table_columns(conn: Connection, table: str) -> list[str]:
    cur = conn.execute(f"SELECT * FROM {table} LIMIT 0")
    return [d[0] for d in cur.description]


def copy_all(src: Connection, dst: Connection, batch: int = 1000) -> dict[str, int]:
    """把 src 的所有資料表複製到 dst（兩邊可以是不同種類的資料庫）。dst 必須是空的，避免覆蓋或重複。"""
    nonempty = [t for t in TABLES if dst.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]]
    if nonempty:
        raise ValueError(f"目的資料庫已經有資料（{', '.join(nonempty)}），為避免覆蓋或重複，請改用空的資料庫")
    counts: dict[str, int] = {}
    for t in TABLES:
        dst_cols = set(table_columns(dst, t))
        cols = [c for c in table_columns(src, t) if c in dst_cols]
        sql = f"INSERT INTO {t}({','.join(cols)}) VALUES ({','.join('?' * len(cols))})"
        cur = src.execute(f"SELECT {','.join(cols)} FROM {t}")
        n = 0
        while rows := cur.fetchmany(batch):
            dst.executemany(sql, [tuple(r) for r in rows])
            n += len(rows)
        counts[t] = n
    if is_postgres(dst):
        # 明確寫入 id 不會推進 IDENTITY 的序號，要手動對齊，之後新增的列才不會撞號
        for t in IDENTITY_TABLES:
            dst.execute(f"SELECT setval(pg_get_serial_sequence('{t}', 'id'), "
                        f"COALESCE((SELECT MAX(id) FROM {t}), 0) + 1, false)")
    dst.commit()
    return counts


def upsert_series(conn: Connection, source: str, series_id: str,
                  rows: Iterable[tuple[str, float | None]]) -> int:
    data = [(source, series_id, d, v) for d, v in rows]
    conn.executemany(
        "INSERT INTO series_obs(source, series_id, date, value) VALUES (?,?,?,?) "
        "ON CONFLICT(source, series_id, date) DO UPDATE SET value=excluded.value", data)
    return len(data)


def upsert_prices(conn: Connection, rows: Sequence[dict]) -> int:
    """FinMind 的資料優先：OpenAPI 快照不會覆蓋已存在的 FinMind 列（但會補上 ref_next）。"""
    data = [{"ref_next": None, "open": None, "high": None, "low": None, "volume": None, **r} for r in rows]
    conn.executemany(
        """INSERT INTO prices(code, date, open, high, low, close, volume, ref_next, source)
           VALUES (:code,:date,:open,:high,:low,:close,:volume,:ref_next,:source)
           ON CONFLICT(code, date) DO UPDATE SET
             open=CASE WHEN excluded.source='finmind' OR prices.source!='finmind' THEN excluded.open ELSE prices.open END,
             high=CASE WHEN excluded.source='finmind' OR prices.source!='finmind' THEN excluded.high ELSE prices.high END,
             low=CASE WHEN excluded.source='finmind' OR prices.source!='finmind' THEN excluded.low ELSE prices.low END,
             close=CASE WHEN excluded.source='finmind' OR prices.source!='finmind' THEN excluded.close ELSE prices.close END,
             volume=CASE WHEN excluded.source='finmind' OR prices.source!='finmind' THEN excluded.volume ELSE prices.volume END,
             ref_next=COALESCE(excluded.ref_next, prices.ref_next),
             source=CASE WHEN excluded.source='finmind' OR prices.source!='finmind' THEN excluded.source ELSE prices.source END""",
        data)
    return len(data)


def upsert_events(conn: Connection, rows: Sequence[dict]) -> int:
    conn.executemany(
        """INSERT INTO price_events(code, date, kind, source, before_price, ref_price, cash_amount, note)
           VALUES (:code,:date,:kind,:source,:before_price,:ref_price,:cash_amount,:note)
           ON CONFLICT(code, date, kind, source) DO UPDATE SET
             before_price=excluded.before_price, ref_price=excluded.ref_price,
             cash_amount=excluded.cash_amount, note=excluded.note""",
        [{"before_price": None, "ref_price": None, "cash_amount": None, "note": None, **r} for r in rows])
    return len(rows)


def upsert_revenue(conn: Connection, rows: Sequence[dict]) -> int:
    cols = ["code", "ym", "market", "name", "industry", "revenue", "last_year_revenue", "mom", "yoy",
            "cum_revenue", "cum_last_year", "cum_yoy", "note", "published"]
    sql = (f"INSERT INTO revenue({','.join(cols)}) VALUES ({','.join(':' + c for c in cols)}) "
           f"ON CONFLICT(code, ym) DO UPDATE SET " + ",".join(f"{c}=excluded.{c}" for c in cols[2:]))
    conn.executemany(sql, [{c: r.get(c) for c in cols} for r in rows])
    return len(rows)


def upsert_valuation(conn: Connection, rows: Sequence[dict]) -> int:
    conn.executemany(
        """INSERT INTO valuation(code, date, pe, dividend_yield, pb, source) VALUES (:code,:date,:pe,:dividend_yield,:pb,:source)
           ON CONFLICT(code, date) DO UPDATE SET pe=excluded.pe, dividend_yield=excluded.dividend_yield,
             pb=excluded.pb, source=excluded.source""", rows)
    return len(rows)


def upsert_articles(conn: Connection, rows: Sequence[dict]) -> int:
    conn.executemany(
        """INSERT INTO articles(theme, url, title, seendate, domain, language, sourcecountry, fetched_at, category, summary)
           VALUES (:theme,:url,:title,:seendate,:domain,:language,:sourcecountry,:fetched_at,:category,:summary)
           ON CONFLICT(theme, url) DO UPDATE SET title=excluded.title, seendate=excluded.seendate,
             fetched_at=excluded.fetched_at, category=COALESCE(excluded.category, articles.category),
             summary=COALESCE(excluded.summary, articles.summary)""",
        [{"category": None, "summary": None, **r} for r in rows])
    return len(rows)


def log_fetch(conn: Connection, source: str, unit: str, run_at: str, attempt: int, rows: int,
              fetched_at: str | None = None) -> None:
    """記下一個請求成功收到的時間（fetch_log；fetched_at 不給就是現在）。"""
    conn.execute(
        "INSERT INTO fetch_log(source, unit, fetched_at, run_at, attempt, rows) VALUES (?,?,?,?,?,?) "
        "ON CONFLICT(source, unit, fetched_at) DO UPDATE SET run_at=excluded.run_at, attempt=excluded.attempt, "
        "rows=excluded.rows", (source, unit, fetched_at or utcnow(), run_at, attempt, rows))


def last_fetches(conn: Connection, source: str) -> dict[str, str]:
    """每個 unit 最後一次成功收到的時間（UTC，ISO 格式）；沒收到過的不在裡面。"""
    return {r["unit"]: str(r["t"]) for r in conn.execute(
        "SELECT unit, MAX(fetched_at) AS t FROM fetch_log WHERE source=? GROUP BY unit", (source,)).fetchall()}


def upsert_stock_news(conn: Connection, rows: Sequence[dict]) -> int:
    conn.executemany(
        """INSERT INTO stock_news(code, published, title, source, link, fetched_at)
           VALUES (:code,:published,:title,:source,:link,:fetched_at)
           ON CONFLICT(code, published, title) DO UPDATE SET source=excluded.source, link=excluded.link""", rows)
    return len(rows)


def upsert_announcements(conn: Connection, rows: Sequence[dict]) -> int:
    cols = ["code", "ann_date", "ann_time", "subject", "name", "market", "clause", "fact_date", "body", "fetched_at"]
    sql = (f"INSERT INTO announcements({','.join(cols)}) VALUES ({','.join(':' + c for c in cols)}) "
           f"ON CONFLICT(code, ann_date, ann_time, subject) DO UPDATE SET "
           + ",".join(f"{c}=excluded.{c}" for c in cols[4:]))
    conn.executemany(sql, [{c: r.get(c) for c in cols} for r in rows])
    return len(rows)


def upsert_pm_markets(conn: Connection, rows: Sequence[dict]) -> int:
    cols = ["market_id", "event_slug", "event_title", "question", "end_date", "volume", "prob_yes",
            "one_week_change", "updated_at", "query", "active"]
    sql = (f"INSERT INTO pm_markets({','.join(cols)}) VALUES ({','.join(':' + c for c in cols)}) "
           f"ON CONFLICT(market_id) DO UPDATE SET " + ",".join(f"{c}=excluded.{c}" for c in cols[1:]))
    conn.executemany(sql, rows)
    return len(rows)


def upsert_universe_prices(conn: Connection, rows: Sequence[dict]) -> int:
    conn.executemany(
        """INSERT INTO universe_prices(code, date, close, volume, value) VALUES (:code,:date,:close,:volume,:value)
           ON CONFLICT(code, date) DO UPDATE SET close=excluded.close, volume=excluded.volume, value=excluded.value""",
        [{"volume": None, "value": None, **r} for r in rows])
    return len(rows)


def upsert_securities(conn: Connection, rows: Sequence[dict]) -> int:
    """名稱與市場別；不動 events_checked。"""
    now = utcnow()
    conn.executemany(
        """INSERT INTO securities(code, name, market, updated) VALUES (:code,:name,:market,:updated)
           ON CONFLICT(code) DO UPDATE SET name=excluded.name, market=excluded.market, updated=excluded.updated""",
        [{"code": r["code"], "name": r.get("name"), "market": r.get("market"), "updated": now} for r in rows])
    return len(rows)


def mark_events_checked(conn: Connection, code: str, day: str) -> None:
    conn.execute(
        """INSERT INTO securities(code, events_checked, updated) VALUES (?,?,?)
           ON CONFLICT(code) DO UPDATE SET events_checked=excluded.events_checked""", (code, day, utcnow()))


def events_checked(conn: Connection) -> dict[str, str]:
    return {r["code"]: r["events_checked"] for r in conn.execute(
        "SELECT code, events_checked FROM securities WHERE events_checked IS NOT NULL").fetchall()}


def upsert_disposals(conn: Connection, rows: Sequence[dict]) -> int:
    conn.executemany(
        """INSERT INTO disposals(code, start_date, end_date, name, measure, source)
           VALUES (:code,:start_date,:end_date,:name,:measure,:source)
           ON CONFLICT(code, start_date) DO UPDATE SET end_date=excluded.end_date, name=excluded.name,
             measure=excluded.measure, source=excluded.source""", rows)
    return len(rows)


def active_disposals(conn: Connection, day: str) -> dict[str, dict]:
    """day 當天在處置期間內的代號 → {start_date, end_date, measure}。"""
    rows = conn.execute("SELECT code, start_date, end_date, measure FROM disposals WHERE start_date<=? AND end_date>=? "
                        "ORDER BY code, start_date", (day, day)).fetchall()
    return {r["code"]: dict(r) for r in rows}


def upsert_listings(conn: Connection, rows: Sequence[dict]) -> int:
    now = utcnow()
    conn.executemany(
        """INSERT INTO listings(code, market, listed, updated) VALUES (:code,:market,:listed,:updated)
           ON CONFLICT(code) DO UPDATE SET market=excluded.market, listed=excluded.listed, updated=excluded.updated""",
        [{**r, "updated": now} for r in rows])
    return len(rows)


def listing_dates(conn: Connection, codes: Sequence[str] | None = None) -> dict[str, str]:
    """代號 → 上市／上櫃日期（YYYY-MM-DD）。codes 不給就回傳全部；查不到的代號不在結果裡。"""
    if codes is None:
        rows = conn.execute("SELECT code, listed FROM listings WHERE listed IS NOT NULL").fetchall()
        return {r["code"]: r["listed"] for r in rows}
    out: dict[str, str] = {}
    codes = list(codes)
    for i in range(0, len(codes), 400):
        chunk = codes[i:i + 400]
        rows = conn.execute(f"SELECT code, listed FROM listings WHERE listed IS NOT NULL AND code IN ({','.join('?' * len(chunk))})",
                            chunk).fetchall()
        out.update({r["code"]: r["listed"] for r in rows})
    return out


def company_codes(conn: Connection, market: str | None = None) -> set[str]:
    """申報過月營收的上市櫃公司代號（月營收彙總表涵蓋全部公司，不含 ETF、權證）。"""
    sql = "SELECT DISTINCT code FROM revenue" + (" WHERE market=?" if market else "")
    return {r["code"] for r in conn.execute(sql, (market,) if market else ()).fetchall()}


def max_date(conn: Connection, table: str, where: str = "", params: tuple = ()) -> str | None:
    row = conn.execute(f"SELECT MAX(date) AS d FROM {table} {('WHERE ' + where) if where else ''}", params).fetchone()
    return row["d"] if row else None


def record_run(conn: Connection, source: str, started_at: str, status: str, rows: int, message: str = "") -> None:
    conn.execute("INSERT INTO runs(started_at, finished_at, source, status, rows, message) VALUES (?,?,?,?,?,?)",
                 (started_at, utcnow(), source, status, rows, message[:2000]))
    conn.commit()
