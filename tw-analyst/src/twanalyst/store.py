"""SQLite 儲存層。所有收集到的資料都存在 data/twanalyst.db（不進 git）。

series_obs 是通用時間序列表，source / series_id 命名規則：
  fred       <FRED 代號>                       例：DGS10
  gpr        GPRD、GPRD_ACT、GPRD_THREAT（日）；GPR、GPRT、GPRA、GPRC_TWN、GPRC_CHN、GPRC_USA（月，日期為月初）
  gdelt      <主題>:count、<主題>:norm、<主題>:tone
  polymarket <market id>                        值為 Yes 機率（每次收集存一筆，用來算週變化）
  twse       TAIEX、TradeValue
  tpex       TPEX_INDEX、inst:<法人別>:net
  finmind    TRI:TAIEX、TRI:TPEx、inst:<name>:net、margin:<name>:TodayBalance
  ptt        posts、mention:<代號>（只存每日計數）
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable, Sequence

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
  PRIMARY KEY (report_id, code));
"""


def utcnow() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def connect(path: Path | str) -> sqlite3.Connection:
    if str(path) != ":memory:":
        Path(path).parent.mkdir(parents=True, exist_ok=True)
    # timeout：另一個程序（例如排程中的 collect）正在寫入時，最多等 30 秒再放棄。
    conn = sqlite3.connect(str(path), timeout=30)
    conn.row_factory = sqlite3.Row
    if str(path) != ":memory:":
        conn.execute("PRAGMA journal_mode=WAL")
    conn.executescript(SCHEMA)
    return conn


def upsert_series(conn: sqlite3.Connection, source: str, series_id: str,
                  rows: Iterable[tuple[str, float | None]]) -> int:
    data = [(source, series_id, d, v) for d, v in rows]
    conn.executemany(
        "INSERT INTO series_obs(source, series_id, date, value) VALUES (?,?,?,?) "
        "ON CONFLICT(source, series_id, date) DO UPDATE SET value=excluded.value", data)
    return len(data)


def upsert_prices(conn: sqlite3.Connection, rows: Sequence[dict]) -> int:
    """FinMind 的資料優先：OpenAPI 快照不會覆蓋已存在的 FinMind 列（但會補上 ref_next）。"""
    n = 0
    for r in rows:
        conn.execute(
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
            {"ref_next": None, "open": None, "high": None, "low": None, "volume": None, **r})
        n += 1
    return n


def upsert_events(conn: sqlite3.Connection, rows: Sequence[dict]) -> int:
    for r in rows:
        conn.execute(
            """INSERT INTO price_events(code, date, kind, source, before_price, ref_price, cash_amount, note)
               VALUES (:code,:date,:kind,:source,:before_price,:ref_price,:cash_amount,:note)
               ON CONFLICT(code, date, kind, source) DO UPDATE SET
                 before_price=excluded.before_price, ref_price=excluded.ref_price,
                 cash_amount=excluded.cash_amount, note=excluded.note""",
            {"before_price": None, "ref_price": None, "cash_amount": None, "note": None, **r})
    return len(rows)


def upsert_revenue(conn: sqlite3.Connection, rows: Sequence[dict]) -> int:
    cols = ["code", "ym", "market", "name", "industry", "revenue", "last_year_revenue", "mom", "yoy",
            "cum_revenue", "cum_last_year", "cum_yoy", "note", "published"]
    sql = (f"INSERT INTO revenue({','.join(cols)}) VALUES ({','.join(':' + c for c in cols)}) "
           f"ON CONFLICT(code, ym) DO UPDATE SET " + ",".join(f"{c}=excluded.{c}" for c in cols[2:]))
    conn.executemany(sql, [{c: r.get(c) for c in cols} for r in rows])
    return len(rows)


def upsert_valuation(conn: sqlite3.Connection, rows: Sequence[dict]) -> int:
    conn.executemany(
        """INSERT INTO valuation(code, date, pe, dividend_yield, pb, source) VALUES (:code,:date,:pe,:dividend_yield,:pb,:source)
           ON CONFLICT(code, date) DO UPDATE SET pe=excluded.pe, dividend_yield=excluded.dividend_yield,
             pb=excluded.pb, source=excluded.source""", rows)
    return len(rows)


def upsert_articles(conn: sqlite3.Connection, rows: Sequence[dict]) -> int:
    conn.executemany(
        """INSERT INTO articles(theme, url, title, seendate, domain, language, sourcecountry, fetched_at)
           VALUES (:theme,:url,:title,:seendate,:domain,:language,:sourcecountry,:fetched_at)
           ON CONFLICT(theme, url) DO UPDATE SET title=excluded.title, seendate=excluded.seendate,
             fetched_at=excluded.fetched_at""", rows)
    return len(rows)


def upsert_pm_markets(conn: sqlite3.Connection, rows: Sequence[dict]) -> int:
    cols = ["market_id", "event_slug", "event_title", "question", "end_date", "volume", "prob_yes",
            "one_week_change", "updated_at", "query", "active"]
    sql = (f"INSERT INTO pm_markets({','.join(cols)}) VALUES ({','.join(':' + c for c in cols)}) "
           f"ON CONFLICT(market_id) DO UPDATE SET " + ",".join(f"{c}=excluded.{c}" for c in cols[1:]))
    conn.executemany(sql, rows)
    return len(rows)


def max_date(conn: sqlite3.Connection, table: str, where: str = "", params: tuple = ()) -> str | None:
    row = conn.execute(f"SELECT MAX(date) AS d FROM {table} {('WHERE ' + where) if where else ''}", params).fetchone()
    return row["d"] if row else None


def record_run(conn: sqlite3.Connection, source: str, started_at: str, status: str, rows: int, message: str = "") -> None:
    conn.execute("INSERT INTO runs(started_at, finished_at, source, status, rows, message) VALUES (?,?,?,?,?,?)",
                 (started_at, utcnow(), source, status, rows, message[:2000]))
    conn.commit()
