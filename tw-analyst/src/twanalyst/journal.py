"""判斷日誌：記錄每次報告的機率判斷，期滿後用還原報酬驗證，算 Brier 分數並與基準率比較。

Brier = (p − y)²，y = 1 表示 4 週後還原報酬 > 0。越低越好。
基準 Brier 用判斷當時同一檔標的的基準率（最近最多 3 年的 4 週上漲比例）當作機率；當時還算不出基準率（歷史不足）則用 0.5。
技能分數 = 1 − Brier / 基準 Brier（> 0 代表勝過基準）。"""

from __future__ import annotations

from datetime import date, timedelta

from twanalyst import store
from twanalyst.store import Connection
from twanalyst.prices import price_series


def label_for(prob: float, band: tuple[float, float]) -> str:
    lo, hi = band
    if prob >= hi:
        return "偏多"
    if prob <= lo:
        return "偏空"
    return "中性"


ROLES = ("pick", "passed", "holding", "watch")
ROLE_LABELS = {"pick": "推薦", "passed": "候選但沒推薦", "holding": "持股", "watch": "固定追蹤"}


def record_predictions(conn: Connection, report_id: int, preds: list[dict], horizon_weeks: int) -> int:
    """preds：[{code, prob_up, base_rate, start_date, role}]；start_date 為報告時該標的最後一個收盤日。
    role：pick（推薦）、passed（進了候選但沒推薦）、holding（持股）、watch（固定追蹤）；舊資料沒有這一欄。"""
    n = 0
    for p in preds:
        if not p.get("start_date"):
            continue
        # 同一份報告重記時整列換新（和 INSERT OR REPLACE 相同：驗證欄位清空），兩種資料庫都支援這個寫法
        conn.execute("INSERT INTO predictions(report_id, code, prob_up, base_rate, start_date, horizon_days, role) "
                     "VALUES (?,?,?,?,?,?,?) ON CONFLICT(report_id, code) DO UPDATE SET "
                     "prob_up=excluded.prob_up, base_rate=excluded.base_rate, start_date=excluded.start_date, "
                     "horizon_days=excluded.horizon_days, role=excluded.role, end_date=NULL, outcome_return=NULL, "
                     "outcome_up=NULL, brier=NULL, base_brier=NULL, scored_at=NULL",
                     (report_id, p["code"], float(p["prob_up"]), p.get("base_rate"), p["start_date"],
                      int(horizon_weeks) * 7, p.get("role")))
        n += 1
    conn.commit()
    return n


def score_pending(conn: Connection, today: date | None = None) -> list[dict]:
    rows = conn.execute("SELECT * FROM predictions WHERE scored_at IS NULL ORDER BY start_date, report_id, code").fetchall()
    cache = {}
    scored = []
    for r in rows:
        start = date.fromisoformat(r["start_date"])
        end = start + timedelta(days=int(r["horizon_days"]))
        if r["code"] not in cache:
            cache[r["code"]] = price_series(conn, r["code"])
        ps = cache[r["code"]]
        if ps.last_date is None or ps.last_date < end:
            continue  # 尚未到期或資料還沒更新到期滿日
        ret = ps.ret_between(start, end)
        if ret is None:
            continue
        y = 1 if ret > 0 else 0
        p = float(r["prob_up"])
        b = r["base_rate"] if r["base_rate"] is not None else 0.5
        brier, base_brier = (p - y) ** 2, (b - y) ** 2
        conn.execute("UPDATE predictions SET end_date=?, outcome_return=?, outcome_up=?, brier=?, base_brier=?, scored_at=? "
                     "WHERE report_id=? AND code=?",
                     (end.isoformat(), ret, y, brier, base_brier, store.utcnow(), r["report_id"], r["code"]))
        scored.append({"report_id": r["report_id"], "code": r["code"], "prob_up": p, "return": ret, "up": y,
                       "brier": brier, "base_brier": base_brier})
    conn.commit()
    return scored


def next_due(conn: Connection) -> str | None:
    """待驗證判斷中最早的期滿日（起算日 + 驗證天數）。日期運算在 Python 做，兩種資料庫的 SQL 寫法不同。"""
    rows = conn.execute("SELECT start_date, horizon_days FROM predictions WHERE scored_at IS NULL").fetchall()
    due = [date.fromisoformat(str(r["start_date"])[:10]) + timedelta(days=int(r["horizon_days"])) for r in rows]
    return min(due).isoformat() if due else None


def _summary(rows: list, band: tuple[float, float]) -> dict:
    n = len(rows)
    if n == 0:
        return {"n": 0}
    brier = sum(r["brier"] for r in rows) / n
    base = sum(r["base_brier"] for r in rows) / n
    calls = [r for r in rows if label_for(r["prob_up"], band) != "中性"]
    hits = sum(1 for r in calls if (r["prob_up"] > 0.5) == bool(r["outcome_up"]))
    avg_p = sum(r["prob_up"] for r in rows) / n
    up_rate = sum(r["outcome_up"] for r in rows) / n
    rets = [r["outcome_return"] for r in rows if r["outcome_return"] is not None]
    return {"n": n, "brier": brier, "base_brier": base, "skill": (1 - brier / base) if base > 0 else None,
            "calls": len(calls), "hits": hits, "avg_prob": avg_p, "up_rate": up_rate,
            "avg_return": sum(rets) / len(rets) if rets else None,
            "n_vs_half": sum(1 for r in rows if r["base_rate"] is None)}  # 當時沒有基準率、改和 0.5 比較的筆數


def track_record(conn: Connection, band: tuple[float, float]) -> dict:
    """overall／by_code 只算「有逐檔評估」的判斷（推薦、持股、固定追蹤，以及舊資料）；
    進了候選但沒推薦的另外放在 by_role["passed"]，用來和推薦的比較，不混進整體分數。"""
    rows = conn.execute("SELECT * FROM predictions WHERE scored_at IS NOT NULL").fetchall()
    main = [r for r in rows if r["role"] != "passed"]
    out = {"overall": _summary(main, band), "by_code": {}, "by_role": {}}
    for code in sorted({r["code"] for r in main}):
        out["by_code"][code] = _summary([r for r in main if r["code"] == code], band)
    for role in ROLES:
        sub = [r for r in rows if r["role"] == role]
        if sub:
            out["by_role"][role] = _summary(sub, band)
    out["pending"] = conn.execute("SELECT COUNT(*) AS n FROM predictions WHERE scored_at IS NULL").fetchone()["n"]
    return out


def recent_scored(conn: Connection, limit: int = 20) -> list[dict]:
    rows = conn.execute("SELECT p.*, r.as_of FROM predictions p JOIN reports r ON r.id=p.report_id "
                        "WHERE p.scored_at IS NOT NULL ORDER BY p.end_date DESC, p.report_id DESC, p.code LIMIT ?", (limit,)).fetchall()
    return [dict(r) for r in rows]
