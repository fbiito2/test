"""權重檢討（2026-12-11 加入）：每份正式週報把整份篩選（每檔的五項分數與總分）存進 screen_scores 表；
期滿後算每一項「分數高的那一群，之後幾週的報酬是不是真的比較好」，累積到門檻就在週報出一節「權重檢討」。
只提示，不會自動改權重（權重在 settings 的 screen.weights，要改由使用者決定）。

- 為什麼要另外存：報告的事實包只留篩選前 30 名，以及候選、持股、追蹤標的的分數；要看出哪一項有用，
  要全部股票的分數和之後的報酬。
- 沒有回測的問題：每一週的分數都是當週用當週的資料算的（不是事後重算），AI 判斷的三項（總經、產業、新聞）
  也是當時的判斷。所以要從開始存的那一週往後累積，沒存到的週事後補不回來。
- 期滿後要盡快算：名單以外的公司只留最近 60 天的每日行情（universe.KEEP_DAYS），掉出名單的股票太晚算就沒有價格了。
  每份週報、twanalyst score 與 twanalyst weights 都會先把到期的算好。
- 只用正式週報（dry-run 不存）；同一週（同一個最後收盤日）有好幾份時用最後一份；已經刪掉的報告不算。
"""

from __future__ import annotations

import math
from datetime import date, timedelta

import pandas as pd

from twanalyst import screen, store, universe
from twanalyst.config import Config
from twanalyst.store import Connection

PARTS = (*screen.PARTS, "score")
LABELS = {**screen.PART_LABELS, "score": "總分"}
JUDGED = screen.JUDGED      # 產業傾向、個股新聞：AI 表態才有值，大多數股票是 0
MIN_STOCKS = 25             # 一週裡同時有分數與報酬的股票少於這個數，那一項那週不算（分五組時每組至少 5 檔）
MIN_GROUP = 2               # 產業傾向、個股新聞：看好或看壞的那一群至少要有幾檔才拿來比
END_TOLERANCE_DAYS = 10     # 期滿日遇到連假時，往前找最近一個交易日最多找幾天（農曆年休市可能超過一週）
LONG_WEEKS = 52             # 累積這麼多週還看不出效果，就提示檢討
T_STRONG, T_WEAK = 2.0, 1.0


def save(conn: Connection, report_id: int, scr: dict | None, horizon_days: int) -> int:
    """scr：{"market_last": 篩選時最後一個收盤日, "all": [{code, rank, score, macro, industry, news, momentum, revenue}]}。"""
    rows = (scr or {}).get("all") or []
    start = (scr or {}).get("market_last")
    if not rows or not start:
        return 0
    conn.executemany(
        "INSERT INTO screen_scores(report_id, code, start_date, horizon_days, rank, score, macro, industry, news, "
        "momentum, revenue) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        [(report_id, r["code"], start, int(horizon_days), r.get("rank"), r.get("score"),
          *(r.get(p) for p in screen.PARTS)) for r in rows])
    conn.commit()
    return len(rows)


def score_pending(conn: Connection) -> int:
    """期滿、而且全市場的行情已經收到期滿日的那幾週：算每檔從篩選當時到期滿日的還原報酬。回傳算了幾筆。
    個別股票沒有價格（停牌、資料缺）時存空值，不再重算。"""
    pend = conn.execute("SELECT DISTINCT report_id, start_date, horizon_days FROM screen_scores "
                        "WHERE scored_at IS NULL").fetchall()
    last = conn.execute("SELECT MAX(date) AS d FROM universe_prices").fetchone()["d"] if pend else None
    if not last:
        return 0
    last_day = date.fromisoformat(str(last)[:10])
    due = []
    for r in pend:
        start = date.fromisoformat(str(r["start_date"])[:10])
        end = start + timedelta(days=int(r["horizon_days"]))
        if end <= last_day:
            due.append((r["report_id"], start, end))
    if not due:
        return 0
    ids = [d[0] for d in due]
    rows = conn.execute(f"SELECT report_id, code FROM screen_scores WHERE scored_at IS NULL "
                        f"AND report_id IN ({','.join('?' * len(ids))})", ids).fetchall()
    series = universe.series_bulk(conn, sorted({r["code"] for r in rows}))
    window = {rid: (start, end) for rid, start, end in due}
    now = store.utcnow()
    for r in rows:
        start, end = window[r["report_id"]]
        ps = series.get(r["code"])
        ret = ps.ret_between(start, end, END_TOLERANCE_DAYS) if ps is not None and not ps.empty else None
        if ret is not None and not math.isfinite(ret):
            ret = None
        conn.execute("UPDATE screen_scores SET outcome_return=?, scored_at=? WHERE report_id=? AND code=?",
                     (ret, now, r["report_id"], r["code"]))
    conn.commit()
    return len(rows)


def _weeks(conn: Connection) -> list[dict]:
    """正式週報存的每一週（同一個最後收盤日只取最後一份報告），依日期排序。"""
    rows = conn.execute(
        "SELECT s.report_id, s.start_date, s.horizon_days, MAX(s.scored_at) AS scored FROM screen_scores s "
        "JOIN reports r ON r.id = s.report_id WHERE r.dry_run = 0 "
        "GROUP BY s.report_id, s.start_date, s.horizon_days").fetchall()
    by_start: dict[str, dict] = {}
    for r in rows:
        key = str(r["start_date"])[:10]
        if key not in by_start or r["report_id"] > by_start[key]["report_id"]:
            by_start[key] = {"report_id": r["report_id"], "start": key, "horizon_days": int(r["horizon_days"]),
                             "scored": r["scored"] is not None}
    return sorted(by_start.values(), key=lambda w: w["start"])


def matured_by(weeks: list[dict], d: date) -> int:
    """到 d 為止已經期滿的週數。"""
    return sum(1 for w in weeks if date.fromisoformat(w["start"]) + timedelta(days=w["horizon_days"]) <= d)


def is_due(now: int, prev: int, min_weeks: int, every: int) -> bool:
    """這份週報要不要出完整的權重檢討：期滿週數到了門檻，而且從上一份正式週報到現在，跨過了 every 的倍數。"""
    return now >= min_weeks and now // every > prev // every


def week_stats(df: pd.DataFrame, part: str) -> tuple[float | None, float | None]:
    """一週裡某一項的（高分組 − 低分組 的平均報酬, 分數與報酬的排名相關）。資料不夠時是 None。"""
    d = df[[part, "outcome_return"]].dropna()
    spread = None
    if part in JUDGED:
        hi = d.loc[d[part] > 0, "outcome_return"]
        lo = d.loc[d[part] < 0, "outcome_return"]
        mid = d.loc[d[part] == 0, "outcome_return"]
        if len(hi) >= MIN_GROUP and len(lo) >= MIN_GROUP:
            spread = hi.mean() - lo.mean()
        elif len(hi) >= MIN_GROUP and len(mid) >= MIN_GROUP:
            spread = hi.mean() - mid.mean()
        elif len(lo) >= MIN_GROUP and len(mid) >= MIN_GROUP:
            spread = mid.mean() - lo.mean()
    elif len(d) >= MIN_STOCKS:
        k = len(d) // 5
        s = d.sort_values(part, kind="mergesort")["outcome_return"]
        spread = s.iloc[-k:].mean() - s.iloc[:k].mean()
    ic = None
    if len(d) >= MIN_STOCKS and d[part].nunique() > 1:
        c = d[part].rank().corr(d["outcome_return"].rank())
        ic = float(c) if math.isfinite(c) else None
    return (float(spread) if spread is not None and math.isfinite(spread) else None), ic


def verdict(weeks: int, t: float | None, min_weeks: int) -> str:
    if weeks < min_weeks:
        return "樣本還不夠"
    if t is None:
        return "還看不出來"
    if t >= T_STRONG:
        return "有效"
    if t <= -T_STRONG:
        return "反向，建議檢討"
    if weeks >= LONG_WEEKS and abs(t) < T_WEAK:
        return "一年看不出效果，建議檢討"
    return "還看不出來"


def part_summary(conn: Connection, weeks: list[dict], weights: dict[str, float], min_weeks: int) -> list[dict]:
    scored = [w for w in weeks if w["scored"]]
    if not scored:
        return []
    ids = [w["report_id"] for w in scored]
    df = store.read_df(conn, f"SELECT report_id, score, {', '.join(screen.PARTS)}, outcome_return FROM screen_scores "
                             f"WHERE outcome_return IS NOT NULL AND report_id IN ({','.join('?' * len(ids))})", ids)
    for c in (*PARTS, "outcome_return"):   # PostgreSQL 讀回來有空值的欄可能是 object：一律轉成數字
        df[c] = pd.to_numeric(df[c], errors="coerce")
    horizon = scored[-1]["horizon_days"]
    out = []
    for p in PARTS:
        spreads, ics = [], []
        for rid in ids:
            sp, ic = week_stats(df[df["report_id"] == rid], p)
            if sp is not None:
                spreads.append(sp)
            if ic is not None:
                ics.append(ic)
        n = len(spreads)
        mean = sum(spreads) / n if n else None
        t = None
        if n >= 2:
            sd = pd.Series(spreads).std(ddof=1)
            n_eff = n * 7 / horizon   # 每週一份、每份看 horizon 天：期間互相重疊，獨立的樣本大約少這麼多倍
            if sd > 0:
                t = float(mean / (sd / math.sqrt(n_eff)))
        out.append({"part": p, "label": LABELS[p], "weight": None if p == "score" else weights.get(p),
                    "weeks": n, "spread": mean, "hit": (sum(1 for s in spreads if s > 0) / n) if n else None,
                    "ic": (sum(ics) / len(ics)) if ics else None, "t": t, "verdict": verdict(n, t, min_weeks)})
    return out


def review(conn: Connection, cfg: Config, today: date, extra_saved: int = 0, full: bool = False) -> dict:
    """週報用的權重檢討狀態。extra_saved：這份週報還沒存進資料庫、等一下會存的週數（0 或 1）。
    due＝這份週報要出完整的一節；full＝不管到期沒有都算出各項成績（twanalyst weights 用）。"""
    min_weeks = int(cfg.s("weight_review", "min_weeks", default=13))
    every = int(cfg.s("weight_review", "every_weeks", default=13))
    weights = {**screen.DEFAULT_WEIGHTS, **(cfg.s("screen", "weights", default={}) or {})}
    weeks = _weeks(conn)
    prev = conn.execute("SELECT MAX(as_of) AS d FROM reports WHERE dry_run = 0 AND as_of < ?",
                        (today.isoformat(),)).fetchone()["d"]
    now_m = matured_by(weeks, today)
    prev_m = matured_by(weeks, date.fromisoformat(str(prev)[:10])) if prev else 0
    due = is_due(now_m, prev_m, min_weeks, every)
    scored = [w for w in weeks if w["scored"]]
    horizon = weeks[-1]["horizon_days"] if weeks else int(cfg.s("horizon_weeks", default=4)) * 7
    return {"saved": len(weeks) + extra_saved, "matured": now_m, "scored": len(scored), "due": due,
            "min_weeks": min_weeks, "every": every, "horizon_days": horizon,
            "first": weeks[0]["start"] if weeks else None, "last_scored": scored[-1]["start"] if scored else None,
            "parts": part_summary(conn, weeks, weights, min_weeks) if (due or full) else None}
