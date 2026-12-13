"""全市場篩選：把「對全球情勢的判斷」換成每一檔股票的分數，挑出候選交給 AI 逐檔評估。

五項分數（權重在 settings 的 screen.weights）：
  macro     總經契合度。每檔股票的週報酬對所有因子的週變化做多元迴歸（同週、最近最多 lookback_weeks 週，
            因子先標準化），再代入 AI 判斷的情境（每個因子：方向 × 信心，單位是一個標準差），得到「情境成真時
            這檔股票同週報酬平均差多少」；估計不準的（t 值小）往 0 收縮：預估值 × t²／(1＋t²)。
            因子包含國發會景氣指標與聖嬰指數（月資料，每月變一次，其餘週數變化為 0）。
  industry  產業傾向：AI 看好（+）或看壞（−）的產業 × 信心，範圍 −1～+1。
  news      新聞輿論：AI 依中央社標題、重大訊息、PTT 篇數判斷「對這檔有利（+）或不利（−）」× 信心 × news_scale，
            範圍 −news_scale～+news_scale（預設 ±3，和 z 分數同一個尺度）；AI 沒提到的股票是 0。
  momentum  近 12 週還原報酬。
  revenue   月營收年增率與累計年增率的平均（各自截到 −50%～+100%）。
macro、momentum、revenue 在通過門檻的股票之間標準化成 z 分數（限制在 ±3）；缺資料的項目當 0（＝平均）。

這些都是過去「同一週一起變動」的關係與常見的選股條件，沒有驗證過能預測未來；
有沒有用，要看之後每週的判斷驗證（推薦的 vs 進了候選但沒推薦的 vs 大盤）。
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import date, timedelta

import numpy as np
import pandas as pd

from twanalyst import store, universe
from twanalyst.config import Config
from twanalyst.prices import PriceSeries
from twanalyst.sensitivity import factor_data
from twanalyst.signals import finite
from twanalyst.store import Connection

PARTS = ("macro", "industry", "news", "momentum", "revenue")
PART_LABELS = {"macro": "總經契合", "industry": "產業傾向", "news": "新聞輿論", "momentum": "12週動能", "revenue": "營收成長"}
DEFAULT_WEIGHTS = {"macro": 0.32, "industry": 0.16, "news": 0.2, "momentum": 0.16, "revenue": 0.16}
JUDGED = ("industry", "news")  # AI 表態才有值的項目：全部是 0 代表這次沒有表態，整項不計
NEWS_SCALE = 3.0
Z_CLIP = 3.0
RET_CLIP = 0.3             # 週報酬超過 ±30% 的截到 ±30% 再做迴歸，避免單一極端週決定係數
REV_CLIP = (-50.0, 100.0)  # 營收年增率（%）截到這個範圍再標準化
MAX_STALE_DAYS = 7         # 最後一筆收盤價落後市場超過這麼多天的不參與（暫停交易或資料沒補到）
REV_MAX_AGE_DAYS = 110     # 月營收超過這麼多天沒更新就不用
MIN_INDUSTRY = 3           # 篩選名單裡至少有這麼多檔的產業，AI 才能表態看好或看壞
TOP_ROWS = 30              # 報告的「篩選過程」表列出前幾名
DIRECTIONS = {"up": 1.0, "down": -1.0, "flat": 0.0}
STANCES = {"favor": 1.0, "avoid": -1.0}


@dataclass
class Outlook:
    """AI 對未來幾週的判斷，換成數字：因子代號／產業／個股 → 方向 × 信心（−1～+1）。"""
    factors: dict[str, float] = field(default_factory=dict)
    industries: dict[str, float] = field(default_factory=dict)
    stocks: dict[str, float] = field(default_factory=dict)   # 新聞輿論對個股的影響（stock_news）


def outlook_from(view: dict | None, news_by_code: dict[str, list[str]] | None = None) -> Outlook | None:
    """news_by_code：代號 → 提到這檔的新聞、重大訊息、PTT 事實編號。有給時，新聞輿論的表態必須引用其中至少一筆才算
    （AI 輸出的格式不限制代號、也沒辦法限制引用的事實——2026-12-13 起代號不寫成 enum；不在清單裡的代號、
    沒引用到相關事實的那一筆都不進分數，報告的檢查會列出來）。"""
    if not view:
        return None

    def conf(x) -> float:
        try:
            return min(1.0, max(0.0, float(x)))
        except (TypeError, ValueError):
            return 0.0

    o = Outlook()
    for f in view.get("factor_outlook") or []:
        o.factors[str(f.get("factor"))] = DIRECTIONS.get(f.get("direction"), 0.0) * conf(f.get("confidence"))
    for t in view.get("industry_tilts") or []:
        o.industries[str(t.get("industry"))] = STANCES.get(t.get("stance"), 0.0) * conf(t.get("confidence"))
    for s in view.get("stock_news") or []:
        code = str(s.get("code"))
        if code in o.stocks:
            continue   # 重複的只算第一筆
        if news_by_code is not None and not set(map(str, s.get("fact_ids") or [])) & set(news_by_code.get(code, [])):
            continue
        o.stocks[code] = STANCES.get(s.get("stance"), 0.0) * conf(s.get("confidence"))
    return o


@dataclass
class Prepared:
    """篩選要用的資料（讀一次資料庫，產業統計和篩選共用）。"""
    as_of: date
    members: list[dict]
    series: dict[str, PriceSeries]
    weekly: pd.DataFrame                 # 週報酬：列＝週五，欄＝代號；只到最後一個完整的週
    factors: pd.DataFrame                # 標準化後的因子週序列：列＝週五，欄＝因子代號
    factor_stats: list[dict]
    dropped: list[str]
    market_last: date | None
    cutoff: date | None                  # 最後一個完整的週（週五）
    revenue: dict[str, dict]
    disposals: dict[str, dict]
    counts: dict

    @property
    def ready(self) -> bool:
        return bool(self.series) and not self.weekly.empty


def last_friday(d: date) -> date:
    """d 當天或之前最近的週五。"""
    return d - timedelta(days=(d.weekday() - 4) % 7)


def prepare(conn: Connection, cfg: Config, as_of: date) -> Prepared:
    lookback = int(cfg.s("lookback_weeks", default=156))
    min_weeks = int(cfg.s("screen", "min_weeks", default=52))
    members = universe.member_rows(conn)
    counts = universe.status(conn)
    series = {c: ps for c, ps in universe.series_bulk(conn, [m["code"] for m in members if m["history_from"]]).items()
              if not ps.empty}
    market_last = max((ps.last_date for ps in series.values()), default=None)
    cutoff = last_friday(market_last) if market_last else None
    weekly = pd.DataFrame({c: ps.weekly_returns() for c, ps in series.items()})
    if cutoff is not None and not weekly.empty:
        weekly = weekly.loc[:pd.Timestamp(cutoff)]

    cols: dict[str, pd.Series] = {}
    dropped: list[str] = []
    for key, f in cfg.factors.items():
        x, _ = factor_data(conn, f, cutoff or as_of)
        if cutoff is not None:
            x = x.loc[:pd.Timestamp(cutoff)]
        if int(x.iloc[-lookback:].count()) < min_weeks:
            dropped.append(f"{f.label}（歷史不到 {min_weeks} 週）")
            continue
        cols[key] = x
    raw = pd.DataFrame(cols).dropna().iloc[-lookback:] if cols else pd.DataFrame()
    stats: list[dict] = []
    if not raw.empty:
        mean, sd = raw.mean(), raw.std(ddof=1)
        for key in list(raw.columns):
            if not sd[key] > 0:
                dropped.append(f"{cfg.factors[key].label}（期間內沒有變化）")
                raw = raw.drop(columns=key)
        z = (raw - mean[raw.columns]) / sd[raw.columns]
        for key in z.columns:
            f = cfg.factors[key]
            stats.append({"key": key, "label": f.label, "short": f.short or f.label, "transform": f.transform,
                          "mean": float(mean[key]), "sd": float(sd[key]), "last": float(raw[key].iloc[-1]),
                          "last_week": raw.index[-1].date().isoformat(), "z_last": float(z[key].iloc[-1]),
                          "avg_4w": float(raw[key].iloc[-4:].mean()), "z_4w": float(z[key].iloc[-4:].mean()),
                          "weeks": int(len(raw))})
    else:
        z = pd.DataFrame()
    return Prepared(as_of=as_of, members=members, series=series, weekly=weekly, factors=z, factor_stats=stats,
                    dropped=dropped, market_last=market_last, cutoff=cutoff,
                    revenue=universe.latest_revenue_all(conn),
                    disposals=store.active_disposals(conn, as_of.isoformat()), counts=counts)


def industry_table(prep: Prepared) -> list[dict]:
    """篩選名單裡各產業的概況：檔數、近 4 週與 12 週平均還原報酬、上漲比例、最新月營收年增（加總）。"""
    by: dict[str, list[dict]] = {}
    for m in prep.members:
        ps = prep.series.get(m["code"])
        if ps is None or not m.get("industry"):
            continue
        rv = prep.revenue.get(m["code"]) or {}
        by.setdefault(m["industry"], []).append({"r4": ps.trailing_return(28), "r12": ps.trailing_return(91),
                                                "rev": rv.get("revenue"), "rev_ly": rv.get("last_year_revenue")})
    out = []
    for ind, rows in by.items():
        r4 = [r["r4"] for r in rows if finite(r["r4"])]
        r12 = [r["r12"] for r in rows if finite(r["r12"])]
        rev = [(r["rev"], r["rev_ly"]) for r in rows if finite(r["rev"]) and finite(r["rev_ly"]) and r["rev_ly"] > 0]
        ly = sum(b for _, b in rev)
        out.append({"industry": ind, "n": len(rows),
                    "ret_4w": float(np.mean(r4)) if r4 else None, "ret_12w": float(np.mean(r12)) if r12 else None,
                    "up_4w": float(np.mean([x > 0 for x in r4])) if r4 else None,
                    "rev_yoy": (sum(a for a, _ in rev) / ly - 1) if ly > 0 else None, "rev_n": len(rev)})
    return sorted(out, key=lambda r: (-r["n"], r["industry"]))


def tiltable(table: list[dict]) -> list[str]:
    return [r["industry"] for r in table if r["n"] >= MIN_INDUSTRY]


def zscores(values: list[float | None]) -> list[float | None]:
    """橫斷面標準化：先把極端值截到第 1～99 百分位，再算 z 分數並限制在 ±Z_CLIP。資料太少或沒有差異時全部回傳 None。"""
    a = np.array([v for v in values if finite(v)], dtype=float)
    if len(a) < 5:
        return [None] * len(values)
    lo, hi = np.percentile(a, [1, 99])
    a = np.clip(a, lo, hi)
    mean, sd = float(a.mean()), float(a.std(ddof=1))
    if not sd > 0:
        return [None] * len(values)
    return [float(np.clip((min(max(v, lo), hi) - mean) / sd, -Z_CLIP, Z_CLIP)) if finite(v) else None for v in values]


def revenue_growth(rv: dict | None, as_of: date) -> tuple[float | None, float | None, float | None]:
    """回傳（分數用的成長率, 年增率, 累計年增率），單位 %。營收太舊就不用。"""
    if not rv or not rv.get("ym"):
        return None, None, None
    oldest = (as_of - timedelta(days=REV_MAX_AGE_DAYS)).strftime("%Y-%m")
    if rv["ym"] < oldest:
        return None, None, None
    vals = [min(max(float(v), REV_CLIP[0]), REV_CLIP[1]) for v in (rv.get("yoy"), rv.get("cum_yoy")) if finite(v)]
    return (float(np.mean(vals)) if vals else None), rv.get("yoy"), rv.get("cum_yoy")


def regress(y: np.ndarray, a_full: np.ndarray, keys: list[str], scen: np.ndarray | None) -> dict | None:
    """一檔股票的週報酬對（已標準化的）因子做多元迴歸。y 和 a_full 的列對齊，y 可以有缺值。
    回傳 betas：因子代號 → [因子高一個標準差時同週報酬平均差多少, t 值]；有情境（scen）時再算情境下的預估與 t 值。
    週數不夠或因子之間完全共線時回傳 None。"""
    mask = ~np.isnan(y)
    n, k = int(mask.sum()), len(keys)
    dof = n - k - 1
    if dof < 10:
        return None
    yy = np.clip(y[mask], -RET_CLIP, RET_CLIP)
    a = a_full[mask]
    coef, _, rank, _ = np.linalg.lstsq(a, yy, rcond=None)
    if rank != k + 1:
        return None
    resid = yy - a @ coef
    rss = float(resid @ resid)
    cov = rss / dof * np.linalg.inv(a.T @ a)
    se = np.sqrt(np.diag(cov))
    tss = float(((yy - yy.mean()) ** 2).sum())
    out = {"n": n, "r2": 1 - rss / tss if tss > 0 else None,
           "betas": {key: [float(coef[i + 1]), float(coef[i + 1] / se[i + 1]) if se[i + 1] > 0 else None]
                     for i, key in enumerate(keys)},
           "macro_ret": None, "macro_t": None, "shrunk": None}
    if scen is not None and np.any(scen != 0):
        est = float(scen @ coef[1:])
        var = float(scen @ cov[1:, 1:] @ scen)
        t = est / math.sqrt(var) if var > 0 else 0.0
        out.update({"macro_ret": est, "macro_t": t, "shrunk": est * t * t / (1 + t * t)})
    return out


def scenario_vector(prep: Prepared, outlook: Outlook | None) -> np.ndarray:
    return np.array([(outlook.factors.get(key, 0.0) if outlook else 0.0) for key in prep.factors.columns], dtype=float)


def fit_one(prep: Prepared, ps: PriceSeries, outlook: Outlook | None = None) -> dict | None:
    """不在篩選名單裡的標的（例如持股裡的 ETF）也算一份因子敏感度，給 AI 評估用；沒有名次。"""
    xz = prep.factors
    if ps.empty or xz.empty:
        return None
    y = ps.weekly_returns().reindex(xz.index).to_numpy(dtype=float)
    a_full = np.column_stack([np.ones(len(xz)), xz.to_numpy()])
    return regress(y, a_full, list(xz.columns), scenario_vector(prep, outlook))


def run(prep: Prepared, cfg: Config, outlook: Outlook | None = None, exclude: set[str] | None = None) -> dict:
    """算出每檔的分數與名次，回傳可以存成 JSON 的結果（放在事實包的 sections["screen"]）。
    exclude：不放進候選的代號（持股與固定追蹤的標的本來就會評估），但照樣算分數與名次。"""
    exclude = set(exclude or ())
    n_cand = int(cfg.s("screen", "candidates", default=20))
    cap = int(cfg.s("screen", "max_per_industry", default=5))
    min_weeks = int(cfg.s("screen", "min_weeks", default=52))
    weights = {**DEFAULT_WEIGHTS, **(cfg.s("screen", "weights", default={}) or {})}
    result: dict = {"ready": prep.ready, "as_of": prep.as_of.isoformat(),
                    "market_last": prep.market_last.isoformat() if prep.market_last else None,
                    "last_week": prep.cutoff.isoformat() if prep.cutoff else None,
                    "funnel": {"companies": prep.counts.get("ranked", 0), "members": prep.counts.get("members", 0),
                               "with_history": len(prep.series)},
                    "factors": prep.factor_stats, "dropped_factors": prep.dropped, "used_outlook": outlook is not None,
                    "rows": [], "detail": {}, "candidates": [], "excluded": [], "disposed": [], "weights": {},
                    "settings": {"candidates": n_cand, "max_per_industry": cap, "min_weeks": min_weeks}}
    if not prep.ready:
        result["reason"] = ("全市場的歷史股價還沒補好：請先執行 twanalyst collect（第一次約需兩個小時的 FinMind 額度，"
                            "可加 --wait 讓它自己等）")
        return result

    xz = prep.factors
    keys = list(xz.columns)
    k = len(keys)
    scen = scenario_vector(prep, outlook)
    have_macro = bool(k) and bool(np.any(scen != 0))
    a_full = np.column_stack([np.ones(len(xz)), xz.to_numpy()]) if k else np.empty((0, 1))
    tilts = dict(outlook.industries) if outlook else {}
    have_tilt = any(v != 0 for v in tilts.values())
    news_scale = float(cfg.s("screen", "news_scale", default=NEWS_SCALE))
    news = dict(outlook.stocks) if outlook else {}
    have_news = any(v != 0 for v in news.values())

    rows: list[dict] = []
    for m in prep.members:
        code = m["code"]
        ps = prep.series.get(code)
        if ps is None or code not in prep.weekly.columns:
            continue
        if (prep.market_last - ps.last_date).days > MAX_STALE_DAYS:
            continue
        y = prep.weekly[code].reindex(xz.index) if k else prep.weekly[code].iloc[-int(cfg.s("lookback_weeks", default=156)):]
        mask = y.notna().to_numpy()
        n = int(mask.sum())
        if n < max(min_weeks, k + 12):
            continue
        rev_score, rev_yoy, rev_cum = revenue_growth(prep.revenue.get(code), prep.as_of)
        row = {"code": code, "name": m["name"], "market": m["market"], "industry": m["industry"],
               "value_rank": m["value_rank"], "n_weeks": n, "last_close": ps.last_close,
               "ret_4w": ps.trailing_return(28), "ret_12w": ps.trailing_return(91),
               "rev_yoy": rev_yoy, "rev_cum_yoy": rev_cum, "_rev": rev_score, "_macro": None,
               "macro_ret": None, "macro_t": None, "r2": None, "betas": {},
               "tilt": tilts.get(m["industry"], 0.0) if have_tilt else None,
               "_news": news.get(code, 0.0) * news_scale if have_news else None}
        if k:
            fit = regress(y.to_numpy(), a_full, keys, scen if have_macro else None)
            if fit:
                row.update({kk: fit[kk] for kk in ("r2", "betas", "macro_ret", "macro_t")})
                row["_macro"] = fit["shrunk"]
        rows.append(row)

    result["funnel"]["eligible"] = len(rows)
    if not rows:
        result["ready"] = False
        result["reason"] = f"沒有股票通過門檻（至少 {min_weeks} 週股價、最近 {MAX_STALE_DAYS} 天內有成交）"
        return result

    z = {"macro": zscores([r["_macro"] for r in rows]) if have_macro else [None] * len(rows),
         "momentum": zscores([r["ret_12w"] for r in rows]),
         "revenue": zscores([r["_rev"] for r in rows]),
         "industry": [r["tilt"] for r in rows],
         "news": [r["_news"] for r in rows]}
    active = [p for p in PARTS if weights.get(p, 0) > 0 and any(finite(v) and (p not in JUDGED or v != 0) for v in z[p])]
    total_w = sum(weights[p] for p in active)
    used = {p: weights[p] / total_w for p in active} if total_w > 0 else {}
    for i, r in enumerate(rows):
        r["parts"] = {p: (z[p][i] if finite(z[p][i]) else None) for p in PARTS}
        r["score"] = float(sum(w * (r["parts"][p] or 0.0) for p, w in used.items()))
        for tmp in ("_macro", "_rev", "tilt", "_news"):
            r.pop(tmp)
    rows.sort(key=lambda r: (-r["score"], r["value_rank"] or 10 ** 9))
    for i, r in enumerate(rows, 1):
        r["rank"] = i

    per_industry: dict[str, int] = {}
    candidates: list[str] = []
    for r in rows:
        if len(candidates) >= n_cand:
            break
        if r["code"] in exclude:
            continue
        if r["code"] in prep.disposals:
            d = prep.disposals[r["code"]]
            result["disposed"].append({"code": r["code"], "name": r["name"], "rank": r["rank"],
                                       "start_date": d["start_date"], "end_date": d["end_date"], "measure": d.get("measure")})
            continue
        ind = r["industry"] or "（未分類）"
        if per_industry.get(ind, 0) >= cap:
            continue
        per_industry[ind] = per_industry.get(ind, 0) + 1
        candidates.append(r["code"])

    by_code = {r["code"]: r for r in rows}
    keep = set(candidates) | (exclude & set(by_code))
    result.update({
        "weights": used, "candidates": candidates, "excluded": sorted(exclude & set(by_code)),
        "scenario": [{"factor": key, "label": cfg.factors[key].label, "move": float(scen[i])}
                     for i, key in enumerate(keys) if scen[i] != 0],
        "tilts": {ind: v for ind, v in tilts.items() if v != 0},
        "news": {c: v for c, v in news.items() if v != 0}, "news_scale": news_scale,
        "rows": [{kk: v for kk, v in r.items() if kk != "betas"} for r in rows[:TOP_ROWS]],
        "detail": {c: by_code[c] for c in rows_order(rows, keep)},
        # 整份篩選的分數：週報存進 screen_scores 給權重檢討用（weights.py），存好就從事實包拿掉，不放進報告
        "all": [{"code": r["code"], "rank": r["rank"], "score": r["score"], **r["parts"]} for r in rows],
    })
    result["funnel"]["candidates"] = len(candidates)
    return result


def rows_order(rows: list[dict], keep: set[str]) -> list[str]:
    return [r["code"] for r in rows if r["code"] in keep]


def top_betas(row: dict, cfg: Config, n: int = 3) -> list[dict]:
    """這檔股票最明顯的幾個因子敏感度（依 |t| 排序，只列 |t| ≥ 2 的）。"""
    items = [{"factor": k, "label": cfg.factors[k].label if k in cfg.factors else k, "effect": b, "t": t}
             for k, (b, t) in (row.get("betas") or {}).items() if finite(t) and abs(t) >= 2]
    return sorted(items, key=lambda x: -abs(x["t"]))[:n]
