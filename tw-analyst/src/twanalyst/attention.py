"""市場關注度：資金是不是開始往某個產業或某個題材的股票集中、從哪一天開始。

只用每天的成交金額（篩選名單的成員才有夠長的歷史）：
  1. 每檔股票每天的「成交占比」＝它的成交金額 ÷ 篩選名單全部成員當天的成交金額。
     用占比而不是金額：大盤整體放量或縮量時，不會讓所有股票一起變熱或變冷。
  2. 占比先取 smooth_days 日平均，再看今天的平均排在這檔股票「自己」過去 window_days 個交易日的第幾百分位；
     排到前 10%（hot_percentile）就算「異常活躍」。和自己比，所以大型股和小型股用同一把尺。
  3. 一個產業或題材裡異常活躍的檔數比例，明顯高於全部成員的比例（單尾二項檢定 p < 0.05），就算市場正在注意它。
     比較基準用全部成員當天的比例、而不是理論上的 10%：篩選名單本來就是成交金額最大的一批，成員的比例多半更高
     （2026-12-10 的資料往回 670 個交易日：中位數 12.8%，最低 6.3%、最高 21.5%，89% 的日子高於 10%）。
     全部成員的比例低於 10% 的日子，基準就用 10%。
  4. 起始日：目前這一段是從哪一天開始的。中間短暫回落（個股：還在前 20%；整組：p < 0.2）不算中斷。

狀態：高度關注（明顯偏高，而且過半的檔數異常活躍）、升溫中（明顯偏高，比 4 週前多）、
偏高（明顯偏高，沒有比 4 週前多）、降溫中（4 週前明顯偏高，現在不是）、平常。

限制：這是「已經發生」的量測，不是預測，也沒有驗證過它和之後的報酬有沒有關係。
成交放大可能是買盤也可能是賣壓，要和漲跌一起看；5 日平均會晚幾天才反應；只涵蓋成交金額前幾百檔，
冷門股剛開始動的階段看不到；同一個產業的股票本來就會一起動，檢定只是用來排除檔數太少時的巧合。
"""

from __future__ import annotations

import math
from datetime import timedelta
from statistics import median

import numpy as np
import pandas as pd

from twanalyst import store
from twanalyst.config import Config
from twanalyst.signals import finite
from twanalyst.store import Connection

STAGES = {"hot": "高度關注", "rising": "升溫中", "elevated": "偏高", "cooling": "降溫中", "normal": "平常"}
STAGE_ORDER = {k: i for i, k in enumerate(STAGES)}
HIGH = 0.5                  # 過半的檔數異常活躍 → 高度關注
P_ENTER, P_STAY = 0.05, 0.2  # 整組：p 小於前者算「明顯偏高」；之後只要還小於後者就算同一段
STAY_GAP = 0.1              # 個股：百分位回落到（門檻 − 0.1）以上還算同一段
AGO = 20                    # 「4 週前」＝20 個交易日前
RUN_DAYS = 120              # 起始日最多往回找幾個交易日；更早就只說「或更早」
SPARK_DAYS = 60             # 走勢圖畫最近幾個交易日
RATIO_DAYS = 60             # 「近幾日的成交金額是近 60 日平均的幾倍」
MIN_GROUP = 3               # 可以判斷的股票不到這麼多檔的產業或題材不給狀態
MIN_COVERAGE = 0.9          # 某一天有資料的成員不到近期最多時的九成就不用那一天（多半是有一個市場還沒收集到）
NEW_LIST = 20               # 「剛開始異常活躍」最多列幾檔


def settings(cfg: Config) -> dict:
    return {"window": int(cfg.s("attention", "window_days", default=252)),
            "smooth": int(cfg.s("attention", "smooth_days", default=5)),
            "hot": float(cfg.s("attention", "hot_percentile", default=0.9)),
            "min_days": int(cfg.s("attention", "min_days", default=120)),
            "new_days": int(cfg.s("attention", "new_days", default=5))}


def binom_tail(k: int, n: int, p: float) -> float:
    """P(X ≥ k)，X ~ Binomial(n, p)：n 檔裡每檔有 p 的機率異常活躍時，湊巧出現 k 檔以上的機率。"""
    if k <= 0:
        return 1.0
    if k > n or p <= 0:
        return 0.0
    if p >= 1:
        return 1.0
    return float(min(1.0, sum(math.comb(n, i) * p ** i * (1 - p) ** (n - i) for i in range(k, n + 1))))


def run_start(enter, stay) -> tuple[int, bool] | None:
    """目前這一段的起點。enter、stay 是依日期排列的布林序列，最後一筆是今天。
    今天要符合 enter 才算在一段裡；往回走，只要符合 stay 就算同一段，起點是這一段裡最早符合 enter 的那天。
    回傳（位置, 是否一路走到序列開頭）；走到開頭表示真正的起點可能更早。今天不符合 enter 時回傳 None。"""
    n = len(enter)
    if n == 0 or not enter[-1]:
        return None
    i = start = n - 1
    while i >= 0 and stay[i]:
        if enter[i]:
            start = i
        i -= 1
    return start, i < 0


def stage_of(sig: bool, sig_then: bool, active: float, active_then: float | None) -> str:
    if sig:
        if active >= HIGH:
            return "hot"
        return "rising" if active_then is not None and active > active_then else "elevated"
    return "cooling" if sig_then else "normal"


def load_values(conn: Connection, codes: list[str], as_of, rows: int) -> pd.DataFrame:
    """成員每天的成交金額（列＝日期、欄＝代號），到 as_of 為止、往前約 rows 個交易日。"""
    since = (as_of - timedelta(days=int(rows * 1.6) + 30)).isoformat()
    parts = []
    for i in range(0, len(codes), 400):
        chunk = codes[i:i + 400]
        ph = ",".join("?" * len(chunk))
        parts.append(store.read_df(conn, "SELECT code, date, value FROM universe_prices WHERE date>=? AND date<=? "
                                         f"AND value>0 AND code IN ({ph})", [since, as_of.isoformat(), *chunk]))
    df = pd.concat(parts) if parts else pd.DataFrame()
    if df.empty:
        return pd.DataFrame()
    df["date"] = pd.to_datetime(df["date"])
    return df.pivot(index="date", columns="code", values="value").sort_index().astype(float)


def complete_days(value: pd.DataFrame) -> pd.Series:
    """每一天的資料是否齊全：有成交金額的成員數，至少是最近 60 個交易日裡最多那天的九成。"""
    counts = value.notna().sum(axis=1)
    return counts >= MIN_COVERAGE * counts.rolling(60, min_periods=1).max()


def measure(value: pd.DataFrame, st: dict) -> tuple[pd.DataFrame, pd.Series]:
    """回傳（每檔每天的百分位, 每天全部成員的成交金額）。百分位＝當天的平均占比在自己過去 window 天裡的排名（0～1）。
    缺資料的日子不補 0：平均只用有資料的那幾天。"""
    total = value.sum(axis=1, min_count=1)
    share = value.div(total, axis=0)
    # 四捨五入到 1e-12：占比完全沒變的日子要算同名次，不能讓浮點誤差決定誰排前面
    smooth = share.rolling(st["smooth"], min_periods=max(1, math.ceil(st["smooth"] * 0.6))).mean().round(12)
    return smooth.rolling(st["window"], min_periods=st["min_days"]).rank(pct=True), total


def not_ready(reason: str, warnings: list[str] | None = None) -> dict:
    return {"ready": False, "reason": reason, "warnings": list(warnings or [])}


def build(conn: Connection, cfg: Config, prep) -> dict:
    """算出各產業、各題材與每檔股票的關注度，回傳可以存成 JSON 的結果（放在事實包的 sections["attention"]）。
    prep 是 screen.prepare() 的結果：用它的成員名單、還原股價（算漲跌）與處置股名單。"""
    st = settings(cfg)
    members = [m for m in prep.members if m.get("code")]
    info = {m["code"]: m for m in members}
    value = load_values(conn, list(info), prep.as_of, st["window"] + RUN_DAYS + st["smooth"])
    if value.empty:
        return not_ready("篩選名單的成員沒有成交金額資料（先執行 twanalyst collect）")
    warnings: list[str] = []
    ok = complete_days(value)
    late = [d.date().isoformat() for d in value.index[-st["smooth"]:][~ok.iloc[-st["smooth"]:].to_numpy()]]
    if late:
        warnings.append(f"市場關注度沒有用到 {'、'.join(late)} 的成交金額：那幾天有資料的股票比平常少很多"
                        "（多半是有一個市場還沒收集到）")
    value = value.loc[ok]
    if len(value) < st["min_days"] + st["smooth"]:
        return not_ready(f"成交金額的歷史只有 {len(value)} 個交易日，至少要 {st['min_days'] + st['smooth']} 個才能和過去比較",
                         warnings)

    pct, total = measure(value, st)
    tail = pct.iloc[-RUN_DAYS:]
    days = [d.date().isoformat() for d in tail.index]
    t_now = len(days) - 1
    t_then = t_now - AGO if t_now >= AGO else None
    arr = tail.to_numpy()
    valid = ~np.isnan(arr)
    enter = np.where(valid, arr >= st["hot"], False)
    stay = np.where(valid, arr >= st["hot"] - STAY_GAP, False)
    col = {c: j for j, c in enumerate(tail.columns)}
    n_all = valid.sum(axis=1)
    base = np.divide(enter.sum(axis=1), n_all, out=np.zeros(len(days)), where=n_all > 0)
    floor = np.maximum(base, 1 - st["hot"])  # 檢定用的比較基準不低於理論值（每檔股票有 10% 的日子在自己的前 10%）
    if not n_all[t_now]:
        return not_ready("沒有任何成員的成交金額歷史夠長，無法和過去比較", warnings)

    v_now = value.iloc[-st["smooth"]:].mean()
    v_ref = value.iloc[-RATIO_DAYS:]
    v_avg = v_ref.mean().where(v_ref.notna().sum() >= 20)

    def ret(code: str, span: int) -> float | None:
        ps = prep.series.get(code)
        return None if ps is None else ps.trailing_return(span)

    stocks: dict[str, dict] = {}
    for code, j in col.items():
        if not valid[t_now, j]:
            continue
        row: dict = {"pct": round(float(arr[t_now, j]), 4), "active": bool(enter[t_now, j])}
        ratio = v_now[code] / v_avg[code] if finite(v_avg[code]) and v_avg[code] > 0 else None
        row["ratio"] = round(float(ratio), 2) if finite(ratio) else None
        if row["active"]:
            i, opened = run_start(enter[:, j], stay[:, j])
            row.update({"since": days[i], "open": opened, "new": t_now - i < st["new_days"]})
        stocks[code] = row

    def describe(code: str) -> None:
        """要在報告裡逐檔列出來的股票，補上名稱、產業與漲跌。"""
        if code in stocks and "name" not in stocks[code]:
            m = info[code]
            stocks[code].update({"name": m.get("name") or code, "industry": m.get("industry") or "",
                                 "ret_4w": ret(code, 28), "ret_12w": ret(code, 91), "disposed": code in prep.disposals})

    def group(key: str, label: str, kind: str, codes: list[str]) -> dict:
        cols = [col[c] for c in codes if c in col]
        k = enter[:, cols].sum(axis=1) if cols else np.zeros(len(days), dtype=int)
        n = valid[:, cols].sum(axis=1) if cols else np.zeros(len(days), dtype=int)
        pv = np.array([binom_tail(int(k[t]), int(n[t]), float(floor[t])) if n[t] >= MIN_GROUP else 1.0
                       for t in range(len(days))])
        frac = np.divide(k, n, out=np.zeros(len(days)), where=n > 0)
        row: dict = {"key": key, "label": label, "kind": kind, "n_listed": len(codes),
                     "n": int(n[t_now]), "n_active": int(k[t_now]), "active": float(frac[t_now]),
                     "n_4w": None, "n_active_4w": None, "active_4w": None, "p": float(pv[t_now]),
                     "series": [round(float(x), 3) for x in frac[-SPARK_DAYS:]]}
        if t_then is not None and n[t_then]:
            row.update({"n_4w": int(n[t_then]), "n_active_4w": int(k[t_then]), "active_4w": float(frac[t_then])})
        have = [c for c in codes if c in value.columns]
        gshare = (value[have].sum(axis=1, min_count=1) / total).rolling(
            st["smooth"], min_periods=max(1, math.ceil(st["smooth"] * 0.6))).mean() if have else pd.Series(dtype=float)
        if not gshare.empty and finite(gshare.iloc[-1]):
            rank = gshare.rolling(st["window"], min_periods=st["min_days"]).rank(pct=True).iloc[-1]
            then = gshare.iloc[-1 - AGO] if len(gshare) > AGO else None
            row.update({"share": float(gshare.iloc[-1]), "share_4w": float(then) if finite(then) else None,
                        "share_pct": float(rank) if finite(rank) else None})
        else:
            row.update({"share": None, "share_4w": None, "share_pct": None})
        r4 = [x for x in (ret(c, 28) for c in codes if c in stocks) if finite(x)]
        row.update({"ret_4w": float(median(r4)) if r4 else None,
                    "up_4w": float(np.mean([x > 0 for x in r4])) if r4 else None,
                    "disposed": sum(1 for c in codes if c in stocks and c in prep.disposals)})
        if row["n"] < MIN_GROUP:
            row.update({"stage": None, "since": None, "open": False, "first": None})
            return row
        sig_then = bool(t_then is not None and pv[t_then] < P_ENTER)
        row["stage"] = stage_of(bool(pv[t_now] < P_ENTER), sig_then, row["active"], row["active_4w"])
        run = run_start(pv < P_ENTER, pv < P_STAY)
        row.update({"since": days[run[0]] if run else None, "open": bool(run and run[1]), "first": None})
        early = [(stocks[c]["since"], c) for c in codes if c in stocks and stocks[c].get("since")]
        if early:
            since, c = min(early)
            row["first"] = {"code": c, "name": info[c].get("name") or c, "since": since, "open": stocks[c]["open"]}
        return row

    by_industry: dict[str, list[str]] = {}
    for m in members:
        if m.get("industry"):
            by_industry.setdefault(m["industry"], []).append(m["code"])
    industries = [group(ind, ind, "industry", codes) for ind, codes in by_industry.items()]
    industries = [g for g in industries if g["stage"]]
    industries.sort(key=lambda g: (STAGE_ORDER[g["stage"]], -g["active"], g["label"]))

    groups = []
    for g in cfg.groups:
        row = group(g.key, g.label, "group", [c for c in g.stocks if c in info])
        row.update({"n_listed": len(g.stocks), "codes": [c for c in g.stocks if c in stocks],
                    "missing": [c for c in g.stocks if c not in stocks], "note": g.note, "theme": g.theme})
        for c in row["codes"]:
            describe(c)
        groups.append(row)

    fresh = sorted((c for c, r in stocks.items() if r.get("new")), key=lambda c: -(stocks[c]["ratio"] or 0))
    for c in fresh[:NEW_LIST]:
        describe(c)

    return {"ready": True, "as_of": days[t_now], "ago": days[t_then] if t_then is not None else None,
            "days": days[-SPARK_DAYS:], "settings": st,
            "base": {"n": int(n_all[t_now]), "n_active": int(enter[t_now].sum()), "active": float(base[t_now]),
                     "active_4w": float(base[t_then]) if t_then is not None else None,
                     "series": [round(float(x), 3) for x in base[-SPARK_DAYS:]]},
            "industries": industries, "groups": groups, "stocks": stocks,
            "new": fresh[:NEW_LIST], "n_new": len(fresh), "warnings": warnings}


# ---------- 文字（事實、報告、命令列共用） ----------


def window_text(st: dict) -> str:
    """「過去一年」或「過去 N 個交易日」：百分位是和多長的歷史比（一年約 250 個交易日）。"""
    return "過去一年" if 240 <= st["window"] <= 260 else f"過去 {st['window']} 個交易日"


def since_text(row: dict | None) -> str:
    if not row or not row.get("since"):
        return "—"
    return f"{row['since']} 或更早" if row.get("open") else f"{row['since']} 起"


def pct0(x: float | None) -> str:
    return "—" if not finite(x) else f"{x * 100:.0f}%"


def share_text(x: float | None) -> str:
    return "—" if not finite(x) else f"{x * 100:.2f}%"


def summary_text(att: dict) -> str:
    st, b = att["settings"], att["base"]
    text = (f"[關注度] 量法：每檔股票近 {st['smooth']} 日的成交金額占比（占篩選名單全部成員），排在它自己過去 "
            f"{st['window']} 個交易日的前 {(1 - st['hot']) * 100:.0f}% 就算「異常活躍」。到 {att['as_of']}，"
            f"可以判斷的 {b['n']} 檔裡有 {b['n_active']} 檔（{pct0(b['active'])}）異常活躍")
    if att.get("ago") and finite(b.get("active_4w")):
        text += f"，{AGO} 個交易日前（{att['ago']}）是 {pct0(b['active_4w'])}"
    return (text + "。下面只列出異常活躍的比例明顯高於全部成員、或 4 週前明顯偏高而現在不是的產業；沒有列到的產業在平常範圍。"
            "這是已經發生的成交情形，不是預測")


def group_text(g: dict, att: dict) -> str:
    kind = "題材" if g["kind"] == "group" else "產業"
    head = f"[關注度｜{kind}] {g['label']}"
    if g["kind"] == "group":
        head += f"（使用者設定的 {g['n_listed']} 檔名單" + (f"；{g['note']}" if g.get("note") else "") + "）"
    if not g.get("stage"):
        return head + f"：名單裡只有 {g['n']} 檔在篩選名單內而且歷史夠長，不到 {MIN_GROUP} 檔，無法判斷"
    text = f"{head}：可以判斷的 {g['n']} 檔裡 {g['n_active']} 檔異常活躍（{pct0(g['active'])}"
    if g.get("n_active_4w") is not None:
        text += f"；4 週前 {g['n_active_4w']} 檔"
    text += f"），全部成員是 {pct0(att['base']['active'])}"
    if finite(g.get("share")):
        text += f"；這組占成員總成交金額 {share_text(g['share'])}"
        extra = []
        if finite(g.get("share_4w")):
            extra.append(f"4 週前 {share_text(g['share_4w'])}")
        if finite(g.get("share_pct")):
            extra.append(f"在這組自己{window_text(att['settings'])}的第 {g['share_pct'] * 100:.0f} 百分位")
        text += f"（{'，'.join(extra)}）" if extra else ""
    if finite(g.get("ret_4w")):
        text += f"；近 4 週還原報酬的中位數 {g['ret_4w'] * 100:+.1f}%（上漲的占 {pct0(g['up_4w'])}）"
    if g.get("disposed"):
        text += f"；{g['disposed']} 檔目前是處置股票"
    text += f"。狀態：{STAGES[g['stage']]}"
    if g.get("since"):
        text += f"，整組從 {since_text(g)}明顯偏高"
    if g.get("first"):
        f = g["first"]
        text += f"；最早開始的是 {f['name']}({f['code']})，{since_text(f)}"
    if g.get("missing"):
        text += f"。名單裡 {len(g['missing'])} 檔不在篩選名單內或歷史不夠長，沒有納入：{'、'.join(g['missing'])}"
    return text


def new_text(att: dict, limit: int = 10) -> str | None:
    if not att.get("n_new"):
        return None
    st = att["settings"]
    items = []
    for c in att["new"][:limit]:
        r = att["stocks"][c]
        ratio = f" {r['ratio']:.1f} 倍" if finite(r.get("ratio")) else ""
        items.append(f"{r.get('name', c)}({c}，{r.get('industry') or '未分類'}){ratio}")
    return (f"[關注度] 最近 {st['new_days']} 個交易日才開始異常活躍的有 {att['n_new']} 檔；"
            f"近 {st['smooth']} 日成交金額相對近 {RATIO_DAYS} 日平均的倍數最高的是：{'、'.join(items)}")


def stock_text(tid: str, r: dict, att: dict, groups: list[str]) -> str:
    st = att["settings"]
    text = f"[關注度] {tid}：近 {st['smooth']} 日的成交占比在自己{window_text(st)}的第 {r['pct'] * 100:.0f} 百分位，"
    text += f"屬於異常活躍（{since_text(r)}）" if r.get("active") else "在平常範圍"
    if finite(r.get("ratio")):
        text += f"；近 {st['smooth']} 日成交金額是近 {RATIO_DAYS} 日平均的 {r['ratio']:.1f} 倍"
    if groups:
        text += f"；在使用者追蹤的題材名單裡：{'、'.join(groups)}"
    return text


def groups_of(att: dict | None) -> dict[str, list[str]]:
    """代號 → 它所屬的題材名稱。"""
    out: dict[str, list[str]] = {}
    for g in (att or {}).get("groups") or []:
        for c in g.get("codes") or []:
            out.setdefault(c, []).append(g["label"])
    return out
