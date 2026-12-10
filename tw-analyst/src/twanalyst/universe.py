"""全市場篩選用的資料：哪些股票參與篩選、它們的歷史股價，以及哪些代號需要完整（可還原）的資料。

兩層資料：
  1. 篩選名單（universe 表，member=1）：上市櫃公司依近期平均成交金額取前 N 檔。每天的收盤價與成交金額來自
     證交所／櫃買中心 OpenAPI 的全市場快照（一個請求就有全部），歷史則向 FinMind 逐檔補（每檔一個請求）。
     存在 universe_prices，是未還原的收盤價：FinMind 的還原股價與「一次抓全市場」都要付費等級。
  2. 追蹤標的（tracked_codes）：觀察清單、持股、還沒到期驗證的判斷。這些走原本的完整流程
     （prices + price_events，除權息還原後算報酬與基準率）。
"""

from __future__ import annotations

from datetime import date, timedelta

import pandas as pd

from twanalyst import store
from twanalyst.config import Config
from twanalyst.context import Context
from twanalyst.sources import PartialFailure
from twanalyst.store import Connection

RANK_DAYS = 20     # 用最近幾個交易日的平均成交金額排名
STALE_DAYS = 10    # 成員最後一筆收盤價落後市場超過這麼多天，就向 FinMind 補中間缺的
KEEP_FACTOR = 1.5  # 已經補過歷史的成員，排名掉到 size × 這個倍數以內仍留在名單（避免在門檻附近進進出出）
KEEP_DAYS = 60     # 名單以外的公司只留最近這麼多天的每日行情（排名用），更早的刪掉，資料庫才不會一直變大


def tracked_codes(conn: Connection, cfg: Config) -> set[str]:
    """需要完整資料的代號：觀察清單、持股、還沒到期驗證的判斷（含之前推薦過的標的）。"""
    codes = set(cfg.target_codes()) | {h.code for h in cfg.holdings}
    # 進了候選但沒被推薦的（role='passed'）不追蹤：它們用全市場的收盤價驗證就夠了，省下 FinMind 請求
    codes |= {r["code"] for r in conn.execute(
        "SELECT DISTINCT code FROM predictions WHERE scored_at IS NULL AND (role IS NULL OR role<>'passed')").fetchall()}
    return codes


PRICE_KEYS = ("code", "date", "open", "high", "low", "close", "volume", "ref_next", "source")


def store_quotes(conn: Connection, cfg: Config, rows: list[dict], market: str) -> int:
    """證交所／櫃買一次回傳的全市場當日行情：追蹤標的存進 prices（完整欄位），
    上市櫃公司存進 universe_prices（收盤價、成交股數、成交金額）。回傳寫入筆數。"""
    tracked = tracked_codes(conn, cfg)
    comp = store.company_codes(conn, market)
    mine = [r for r in rows if r["code"] in tracked]
    n = store.upsert_prices(conn, [{k: r.get(k) for k in PRICE_KEYS} for r in mine])
    store.upsert_securities(conn, [{"code": r["code"], "name": r.get("name"), "market": market} for r in mine])
    n += store.upsert_universe_prices(conn, [{"code": r["code"], "date": r["date"], "close": r["close"],
                                              "volume": r.get("volume"), "value": r.get("value")}
                                             for r in rows if r["code"] in comp])
    return n


def store_valuation(conn: Connection, cfg: Config, rows: list[dict], source: str) -> int:
    """本益比、殖利率、股價淨值比：追蹤標的每天都留（看歷史），其他公司只留最新一天（給候選股評估用，避免資料庫一直變大）。"""
    tracked = tracked_codes(conn, cfg)
    comp = store.company_codes(conn)
    keep = [r for r in rows if r["code"] in tracked or r["code"] in comp]
    if not keep:
        return 0
    n = store.upsert_valuation(conn, keep)
    latest = max(r["date"] for r in keep)
    sql, params = "DELETE FROM valuation WHERE source=? AND date<?", [source, latest]
    if tracked:
        sql += f" AND code NOT IN ({','.join('?' * len(tracked))})"
        params += sorted(tracked)
    conn.execute(sql, params)
    return n


def companies(conn: Connection) -> dict[str, dict]:
    """上市櫃公司的名稱、市場別、產業別：取每家公司最新一期的月營收申報（月營收彙總表涵蓋全部公司，不含 ETF）。"""
    rows = conn.execute(
        "SELECT r.code, r.name, r.market, r.industry FROM revenue r "
        "JOIN (SELECT code, MAX(ym) AS ym FROM revenue GROUP BY code) m ON r.code=m.code AND r.ym=m.ym").fetchall()
    return {r["code"]: {"name": r["name"], "market": r["market"], "industry": r["industry"]} for r in rows}


def lookup(conn: Connection, code: str) -> dict | None:
    """代號 → 名稱、市場別、種類、產業別。公司查月營收表，其他（ETF 等）查 securities 表。查不到回傳 None。"""
    r = conn.execute("SELECT name, market, industry FROM revenue WHERE code=? ORDER BY ym DESC LIMIT 1", (code,)).fetchone()
    if r:
        return {"name": r["name"], "market": r["market"], "kind": "stock", "industry": r["industry"]}
    r = conn.execute("SELECT name, market FROM securities WHERE code=?", (code,)).fetchone()
    if r:
        # 證交所與櫃買中心的 ETF 代號都以 00 開頭（2026-12 兩邊的行情表都是如此）；其餘（特別股、存託憑證等）當一般股票處理
        return {"name": r["name"], "market": r["market"], "kind": "etf" if code.startswith("00") else "stock",
                "industry": None}
    return None


def refresh(conn: Connection, cfg: Config) -> dict:
    """依最近 RANK_DAYS 個交易日的平均成交金額重排名次、更新篩選名單。不連網。"""
    size = int(cfg.s("universe", "size", default=500))
    dates = [r["date"] for r in conn.execute(
        "SELECT DISTINCT date FROM universe_prices ORDER BY date DESC LIMIT ?", (RANK_DAYS,)).fetchall()]
    if not dates:
        return {"ranked": 0, "members": 0, "dates": 0}
    comp = companies(conn)
    rows = conn.execute("SELECT code, AVG(value) AS v FROM universe_prices WHERE date>=? AND value>0 GROUP BY code",
                        (dates[-1],)).fetchall()
    ranked = sorted(((float(r["v"]), r["code"]) for r in rows if r["code"] in comp and r["v"]), reverse=True)
    had = {r["code"] for r in conn.execute("SELECT code FROM universe WHERE history_from IS NOT NULL").fetchall()}
    now = store.utcnow()
    data = []
    for i, (v, code) in enumerate(ranked, 1):
        member = i <= size or (code in had and i <= size * KEEP_FACTOR)
        data.append({"code": code, **comp[code], "avg_value": v, "value_rank": i, "member": int(member), "updated": now})
    conn.execute("UPDATE universe SET member=0, value_rank=NULL")
    conn.executemany(
        """INSERT INTO universe(code, name, market, industry, avg_value, value_rank, member, updated)
           VALUES (:code,:name,:market,:industry,:avg_value,:value_rank,:member,:updated)
           ON CONFLICT(code) DO UPDATE SET name=excluded.name, market=excluded.market, industry=excluded.industry,
             avg_value=excluded.avg_value, value_rank=excluded.value_rank, member=excluded.member,
             updated=excluded.updated""", data)
    # 名單以外的公司：刪掉太舊的每日行情；之後若回到名單，歷史要重新補，所以把「已補過」的記號拿掉
    cutoff = (date.fromisoformat(dates[0]) - timedelta(days=KEEP_DAYS)).isoformat()
    conn.execute("DELETE FROM universe_prices WHERE date<? AND code NOT IN (SELECT code FROM universe WHERE member=1)",
                 (cutoff,))
    conn.execute("UPDATE universe SET history_from=NULL WHERE member=0 AND history_from IS NOT NULL")
    conn.commit()
    return {"ranked": len(data), "members": sum(d["member"] for d in data), "dates": len(dates)}


def parse_history(rows: list[dict]) -> list[dict]:
    """FinMind TaiwanStockPrice → universe_prices 的欄位。收盤價 0 代表當天沒有成交價，略過。"""
    out = []
    for r in rows:
        close = r.get("close")
        if close is None or float(close) <= 0:
            continue
        out.append({"code": str(r["stock_id"]), "date": r["date"], "close": float(close),
                    "volume": r.get("Trading_Volume"), "value": r.get("Trading_money")})
    return out


def backfill(ctx: Context) -> tuple[int, int, list[str]]:
    """向 FinMind 補篩選名單成員的歷史股價，成交金額大的先補。回傳（寫入筆數, 還沒補的檔數, 錯誤）。"""
    from twanalyst.sources import finmind

    conn, cfg = ctx.conn, ctx.cfg
    weeks = int(cfg.s("universe", "history_weeks", default=170))
    cap = int(cfg.s("universe", "max_requests_per_run", default=0) or 0)
    start = (ctx.today - timedelta(weeks=weeks)).isoformat()
    slack = (ctx.today - timedelta(weeks=weeks) + timedelta(days=30)).isoformat()
    today = ctx.today.isoformat()
    members = conn.execute("SELECT code, history_from FROM universe WHERE member=1 ORDER BY value_rank").fetchall()
    last = {r["code"]: r["d"] for r in conn.execute(
        "SELECT code, MAX(date) AS d FROM universe_prices GROUP BY code").fetchall()}
    market_last = max(last.values(), default=None)

    todo: list[tuple[str, str, bool]] = []  # (代號, 從哪天開始抓, 是不是整段歷史)
    for m in members:
        code, hist = m["code"], m["history_from"]
        if hist is None or hist > slack:
            todo.append((code, start, True))
        elif market_last and (code not in last or
                              (date.fromisoformat(market_last) - date.fromisoformat(last[code])).days > STALE_DAYS):
            todo.append((code, (date.fromisoformat(last[code]) + timedelta(days=1)).isoformat() if code in last else start,
                         False))
    if not todo:
        return 0, 0, []

    client = finmind.Client(ctx)
    ctx.log(f"  全市場歷史：{len(todo)} 檔要補（每檔一個 FinMind 請求，每小時上限設為 {client.limit} 次"
            + ("" if client.token else "；沒有 token，用未註冊的額度") + "）")
    total = done = 0
    errors: list[str] = []
    retries = 0
    i = 0
    while i < len(todo):
        if cap and done >= cap:
            break
        code, since, full = todo[i]
        try:
            rows = parse_history(client.get("TaiwanStockPrice", data_id=code, start_date=since, end_date=today))
        except finmind.QuotaExceeded as e:
            # 伺服器回 402（同一個 IP 的額度被用完）而且指定要等：隔 10 分鐘再試，最多等一小時
            if ctx.wait_for_quota and "402" in str(e) and retries < 6:
                retries += 1
                ctx.log(f"  FinMind 回應額度用完，10 分鐘後再試（第 {retries} 次）")
                ctx.http.sleep(600)
                continue
            errors.append(str(e))
            break
        except Exception as e:
            errors.append(f"{code}: {e}")
            i += 1
            if len(errors) >= 10:  # 連續出錯多半是網路或服務有狀況，不要一直送請求
                errors.append("錯誤太多，停止這次補資料")
                break
            continue
        retries = 0
        total += store.upsert_universe_prices(conn, rows)
        if full:
            conn.execute("UPDATE universe SET history_from=? WHERE code=?", (start, code))
        conn.commit()
        done += 1
        i += 1
        if done % 50 == 0:
            ctx.log(f"  全市場歷史：已補 {done}/{len(todo)} 檔")
    return total, len(todo) - done, errors


def collect(ctx: Context) -> int:
    st = refresh(ctx.conn, ctx.cfg)
    if not st["ranked"]:
        raise RuntimeError("還沒有全市場的每日行情：請先收集 twse、tpex（它們會存下全部上市櫃公司當天的收盤價與成交金額）")
    ctx.log(f"  篩選名單：{st['ranked']} 家公司有成交資料，取成交金額前 {st['members']} 檔（依最近 {st['dates']} 個交易日平均）")
    total, left, errors = backfill(ctx)
    if left:
        errors.append(f"還有 {left} 檔的歷史股價沒補完，下次收集會接著補")
    if errors:
        raise PartialFailure(total, errors)
    return total


def status(conn: Connection) -> dict:
    r = conn.execute("SELECT COUNT(*) AS n, SUM(member) AS m, "
                     "SUM(CASE WHEN member=1 AND history_from IS NOT NULL THEN 1 ELSE 0 END) AS h FROM universe").fetchone()
    return {"ranked": int(r["n"] or 0), "members": int(r["m"] or 0), "with_history": int(r["h"] or 0)}


def member_rows(conn: Connection) -> list[dict]:
    return [dict(r) for r in conn.execute(
        "SELECT code, name, market, industry, avg_value, value_rank, history_from FROM universe "
        "WHERE member=1 ORDER BY value_rank").fetchall()]


def closes(conn: Connection, codes: list[str] | None = None, since: str | None = None) -> pd.DataFrame:
    """每日收盤價（列＝日期、欄＝代號）。codes=None 取篩選名單全部成員。"""
    where, params = ["close>0"], []
    if since:
        where.append("date>=?")
        params.append(since)
    if codes is not None:
        if not codes:
            return pd.DataFrame()
        where.append(f"code IN ({','.join('?' * len(codes))})")
        params += list(codes)
    else:
        where.append("code IN (SELECT code FROM universe WHERE member=1)")
    df = store.read_df(conn, f"SELECT code, date, close FROM universe_prices WHERE {' AND '.join(where)}", params)
    if df.empty:
        return pd.DataFrame()
    df["date"] = pd.to_datetime(df["date"])
    return df.pivot(index="date", columns="code", values="close").sort_index()


def series_bulk(conn: Connection, codes: list[str]) -> dict:
    """多檔一次查：日線（prices 表優先、其餘用 universe_prices）與除權息事件，再逐檔還原成 PriceSeries。
    結果和逐檔呼叫 prices.price_series 相同，但 500 檔只要幾個查詢。"""
    from twanalyst.prices import compute_series, indexed, merge_prices

    codes = list(dict.fromkeys(codes))
    full: dict[str, pd.DataFrame] = {}
    compact: dict[str, pd.DataFrame] = {}
    events: dict[str, list[dict]] = {}
    for i in range(0, len(codes), 400):
        chunk = codes[i:i + 400]
        ph = ",".join("?" * len(chunk))
        df = store.read_df(conn, f"SELECT code, date, close, ref_next, source FROM prices WHERE close>0 AND code IN ({ph}) "
                                 "ORDER BY code, date", chunk)
        for code, g in df.groupby("code", sort=False):
            full[code] = g.drop(columns="code")
        df = store.read_df(conn, f"SELECT code, date, close FROM universe_prices WHERE close>0 AND code IN ({ph}) "
                                 "ORDER BY code, date", chunk)
        for code, g in df.groupby("code", sort=False):
            compact[code] = g.drop(columns="code")
        for r in conn.execute(f"SELECT * FROM price_events WHERE code IN ({ph}) ORDER BY code, date, kind, source",
                              chunk).fetchall():
            events.setdefault(r["code"], []).append(dict(r))
    no_full = pd.DataFrame(columns=["date", "close", "ref_next", "source"])
    no_compact = pd.DataFrame(columns=["date", "close"])
    open_days = {r["date"] for r in conn.execute("SELECT DISTINCT date FROM universe_prices").fetchall()}
    listed = store.listing_dates(conn, codes)
    return {code: compute_series(code, indexed(merge_prices(full.get(code, no_full), compact.get(code, no_compact))),
                                 events.get(code, []), is_open=lambda d: d.strftime("%Y-%m-%d") in open_days,
                                 listed=listed.get(code))
            for code in codes}


def latest_revenue_all(conn: Connection) -> dict[str, dict]:
    """每家公司最新一期月營收（代號 → 資料列）。"""
    rows = conn.execute(
        "SELECT r.code, r.ym, r.industry, r.revenue, r.last_year_revenue, r.yoy, r.cum_yoy FROM revenue r "
        "JOIN (SELECT code, MAX(ym) AS ym FROM revenue GROUP BY code) m ON r.code=m.code AND r.ym=m.ym").fetchall()
    return {r["code"]: dict(r) for r in rows}
