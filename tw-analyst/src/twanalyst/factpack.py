"""事實包：把所有統計量整理成有編號的中文事實，交給 AI 引用；同時保留結構化資料給報告表格使用。

編號前綴：
  M 總經與風險指標（FRED、GPR）   N 全球新聞主題（GDELT）   H 新聞標題（GDELT）
  P 預測市場（Polymarket）         T 台股大盤                S 個別標的（價格、估值、營收）
  D 產業營收                       X 曝險假設與歷史檢驗      E 即將發生的除權息
  J 過往判斷紀錄                   R PTT 討論熱度（預設關閉）"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta, timezone

import pandas as pd

from twanalyst import journal, progress, signals
from twanalyst.config import Config
from twanalyst.prices import MIN_BASE_RATE_WINDOWS, PriceSeries, base_rate, price_series
from twanalyst.sensitivity import SensitivityResult, run as run_sensitivity
from twanalyst.signals import finite
from twanalyst.store import Connection

# ---------- 數字格式 ----------


def pct(x: float | None, digits: int = 1, signed: bool = True) -> str:
    if not finite(x):
        return "—"
    return f"{x * 100:+.{digits}f}%" if signed else f"{x * 100:.{digits}f}%"


def num(x: float | None, digits: int = 2, signed: bool = False) -> str:
    if not finite(x):
        return "—"
    return f"{x:+,.{digits}f}" if signed else f"{x:,.{digits}f}"


def sig(x: float | None, digits: int = 3, signed: bool = True) -> str:
    """有效位數。迴歸係數可能非常小（例如每億元外資買超），固定小數位數會四捨五入成 0。"""
    if not finite(x):
        return "—"
    return f"{x:+.{digits}g}" if signed else f"{x:.{digits}g}"


def pp(x: float | None, digits: int = 1) -> str:
    """機率或比率的差（以百分點表示）。"""
    return "—" if not finite(x) else f"{x * 100:+.{digits}f} 個百分點"


def level_text(x: float, unit: str) -> str:
    if unit == "%":
        return f"{x:.2f}%"
    if unit == "百分點":
        return f"{x:+.2f} 百分點"
    if unit == "TWD":
        return f"{x:.3f}"
    if unit in ("", "指數"):
        return f"{x:,.2f}"
    return f"{x:,.2f} {unit}"


def change_text(x: float | None, transform: str, unit: str) -> str:
    if not finite(x):
        return "—"
    if transform == "pct":
        return pct(x, 2)
    if unit in ("%", "百分點"):
        return f"{x:+.2f} 百分點"
    return f"{x:+,.2f}" + (f" {unit}" if unit and unit not in ("指數",) else "")


def yi(x: float | None) -> str:
    """金額以「億」表示（原始數值 ÷ 1e8）。"""
    return "—" if not finite(x) else f"{x / 1e8:+,.1f} 億"


# ---------- 資料結構 ----------


@dataclass
class Fact:
    id: str
    cat: str
    text: str
    code: str | None = None


@dataclass
class FactPack:
    as_of: str
    generated_at: str
    horizon_weeks: int
    benchmark: str
    facts: list[Fact]
    targets: list[dict]
    sections: dict
    source_status: list[dict]
    warnings: list[str]
    previous: dict | None = None
    track: dict | None = None

    def ids(self) -> set[str]:
        return {f.id for f in self.facts}

    def fact(self, fid: str) -> Fact | None:
        return next((f for f in self.facts if f.id == fid), None)

    def to_prompt(self) -> dict:
        return {
            "as_of": self.as_of, "horizon_weeks": self.horizon_weeks, "benchmark": self.benchmark,
            "targets": self.targets,
            "facts": [{"id": f.id, "cat": f.cat, "text": f.text} for f in self.facts],
            "source_status": self.source_status, "data_warnings": self.warnings,
            "previous_report": self.previous,
        }

    def to_json(self) -> str:
        return json.dumps(asdict(self), ensure_ascii=False, default=str)

    @classmethod
    def from_json(cls, text: str) -> "FactPack":
        d = json.loads(text)
        d["facts"] = [Fact(**f) for f in d["facts"]]
        return cls(**d)


class _Ids:
    def __init__(self):
        self.n: dict[str, int] = {}

    def next(self, prefix: str) -> str:
        self.n[prefix] = self.n.get(prefix, 0) + 1
        return f"{prefix}{self.n[prefix]}"


# ---------- 組裝 ----------


def source_status(conn: Connection) -> list[dict]:
    rows = conn.execute("SELECT source, MAX(finished_at) AS last_run FROM runs GROUP BY source ORDER BY source").fetchall()
    out = []
    for r in rows:
        last = conn.execute("SELECT status, message FROM runs WHERE source=? ORDER BY id DESC LIMIT 1",
                            (r["source"],)).fetchone()
        ok = conn.execute("SELECT MAX(finished_at) AS t FROM runs WHERE source=? AND status IN ('ok','partial')",
                          (r["source"],)).fetchone()
        out.append({"source": r["source"], "last_run": r["last_run"], "last_status": last["status"],
                    "last_ok": ok["t"], "message": (last["message"] or "")[:300]})
    return out


def previous_report(conn: Connection) -> dict | None:
    r = conn.execute("SELECT id, as_of, output_json FROM reports WHERE dry_run=0 AND output_json IS NOT NULL "
                     "ORDER BY id DESC LIMIT 1").fetchone()
    if not r:
        return None
    out = json.loads(r["output_json"])
    return {"report_id": r["id"], "as_of": r["as_of"], "headline": out.get("headline"),
            "scenarios": [{"name": s.get("name"), "probability": s.get("probability")} for s in out.get("scenarios", [])],
            "targets": [{"code": t.get("code"), "prob_up_4w": t.get("prob_up_4w")} for t in out.get("targets", [])]}


CHART_DAYS = 91          # 走勢圖的起點：最後一個交易日往前 91 天，和表格「12週」報酬的算法相同
BASE_TOLERANCE_DAYS = 5  # 起點那天沒有交易時最多往前找幾天，和 PriceSeries.index_at 相同


def chart_series(conn: Connection, series: dict[str, PriceSeries], cuts: dict[str, str] | None = None) -> dict:
    """網頁版走勢圖要用的序列。只放在 sections["charts"]，不會交給 AI（to_prompt 不含 sections）。

    cuts：重畫舊報告時用，{"taiex_tri": 日期, "foreign_twse": 日期, 標的代號: 日期, …}；每個序列只取那天（含）以前的
    資料，沒列到的序列不畫，圖才會和當時的報告一致。None 表示用資料庫現有的全部資料。
    """
    def cut(s: pd.Series, key: str) -> pd.Series:
        if cuts is None:
            return s
        return s.loc[:pd.Timestamp(cuts[key])] if cuts.get(key) else s.iloc[0:0]

    def points(s: pd.Series, digits: int) -> list[list]:
        return [[d.date().isoformat(), round(float(v), digits)] for d, v in s.items()]

    out: dict = {"market": {}, "targets": {}}
    start = None
    for key, src, sid, label in (("taiex_tri", "finmind", "TRI:TAIEX", "加權報酬指數（含息）"),
                                 ("taiex", "twse", "TAIEX", "加權指數")):
        s = cut(signals.load_series(conn, src, sid), key)
        if not s.empty:
            start = s.index[-1] - pd.Timedelta(days=CHART_DAYS)
            out["market"]["index"] = {"key": key, "label": label, "points": points(s.loc[start:], 2)}
            break
    flow = cut(signals.load_series(conn, "finmind", "inst:Foreign_Investor:net"), "foreign_twse")
    if not flow.empty:
        if start is None:
            start = flow.index[-1] - pd.Timedelta(days=CHART_DAYS)
        out["market"]["flow"] = {"key": "foreign_twse", "label": "上市外資買賣超", "unit": "億元",
                                 "points": points(flow.loc[start:] / 1e8, 2)}

    for code, ps in series.items():
        idx = cut(ps.daily["index"], code) if not ps.empty else pd.Series(dtype=float)
        if idx.empty:
            continue
        start = idx.index[-1] - pd.Timedelta(days=CHART_DAYS)
        before = idx.loc[:start]
        # full：起點是 12 週前那一天（或它之前 5 天內最近的交易日），圖的終點就等於表格的 12 週還原報酬
        full = not before.empty and (start - before.index[-1]).days <= BASE_TOLERANCE_DAYS
        window = idx.loc[before.index[-1]:] if full else idx.loc[start:]
        base = float(window.iloc[0])
        if base > 0:
            out["targets"][code] = {"full": full, "points": points(window / base * 100, 4)}
    return out


def chart_cuts(fp: "FactPack") -> dict[str, str]:
    """舊報告的事實包沒有走勢序列時，每個序列該截到哪一天：事實包記下的各序列最後日期。"""
    cuts = {m["key"]: m["last_date"] for m in fp.sections.get("market", []) if m.get("last_date")}
    cuts.update({t["code"]: t["last_date"] for t in fp.sections.get("targets", []) if t.get("last_date")})
    return cuts


def build(conn: Connection, cfg: Config, as_of: date) -> FactPack:
    ids = _Ids()
    facts: list[Fact] = []
    warnings: list[str] = list(cfg.warnings)
    sections: dict = {"macro": [], "risk": [], "news": [], "headlines": [], "pm": [], "market": [],
                      "targets": [], "industry": {}, "sensitivity": [], "events": [], "retail": []}
    lookback = int(cfg.s("lookback_weeks", default=156))
    horizon = int(cfg.s("horizon_weeks", default=4))
    band = tuple(cfg.s("neutral_band", default=[0.45, 0.55]))
    bench = str(cfg.s("benchmark", default=""))

    def add(prefix: str, cat: str, text: str, code: str | None = None) -> str:
        fid = ids.next(prefix)
        facts.append(Fact(id=fid, cat=cat, text=text, code=code))
        return fid

    # --- 總經（FRED） ---
    for fs in cfg.fred_series:
        st = signals.fred_stats(conn, fs, as_of, lookback)
        if not st:
            warnings.append(f"FRED {fs.id} 沒有資料")
            continue
        if fs.freq == "daily":
            text = (f"{fs.label}：{level_text(st['last'], fs.unit)}（{st['last_date']}）；"
                    f"1週 {change_text(st['chg_1w'], fs.transform, fs.unit)}、4週 {change_text(st['chg_4w'], fs.transform, fs.unit)}")
            if finite(st["z_1w"]):
                text += f"；本週變化 z={st['z_1w']:+.1f}（相對過去 {st['n_weeks_hist']} 週的週變化）"
            if finite(st["pct_rank_3y"]):
                text += f"；位於過去3年第 {st['pct_rank_3y'] * 100:.0f} 百分位"
            if st["stale_days"] > 10:
                text += f"（注意：資料已 {st['stale_days']} 天未更新）"
        else:
            def vs(chg, base, period: str) -> str:
                if finite(chg):
                    return change_text(chg, fs.transform, fs.unit)
                return f"無法計算（{period}無資料）" if base is None else "無法計算"
            text = (f"{fs.label} {st['period']}：{level_text(st['last'], fs.unit)}；"
                    f"較上月 {vs(st['chg_1m'], st['prev'], '上月')}、"
                    f"較去年同期 {vs(st['chg_12m'], st['yago'], '去年同月')}")
            if st["stale_days"] > 100:
                text += f"（注意：最新一期距今 {st['stale_days']} 天）"
        fid = add("M", "macro", f"[FRED {fs.id}] {text}")
        sections["macro"].append({"id": fid, "series": fs.id, "label": fs.label, "unit": fs.unit,
                                  "freq": fs.freq, "transform": fs.transform, **st})

    # --- 地緣政治風險（GPR） ---
    g = signals.gpr_stats(conn, as_of, lookback)
    if "GPRD" in g:
        st = g["GPRD"]
        text = (f"[GPR] 全球地緣政治風險日指數（7日平均）：{st['last']:.1f}（{st['last_date']}）；"
                f"1週 {num(st['chg_1w'], 1, True)}、4週 {num(st['chg_4w'], 1, True)}")
        if finite(st["z_1w"]):
            text += f"；本週變化 z={st['z_1w']:+.1f}"
        if finite(st["pct_rank_3y"]):
            text += f"；位於過去3年第 {st['pct_rank_3y'] * 100:.0f} 百分位"
        fid = add("M", "risk", text)
        sections["risk"].append({"id": fid, "series": "GPRD", "label": "GPR 日指數（7日平均）", **st})
    labels = {"GPR": "GPR 月指數（全球）", "GPRC_TWN": "國別地緣風險：台灣（GPRC_TWN）",
              "GPRC_CHN": "國別地緣風險：中國（GPRC_CHN）", "GPRC_USA": "國別地緣風險：美國（GPRC_USA）"}
    for sid, label in labels.items():
        if sid not in g:
            continue
        st = g[sid]
        text = f"[GPR] {label} {st['period']}：{st['last']:.3f}（上月 {num(st['prev'], 3)}，月變化 {pct(st['chg_1m'])}）"
        if finite(st.get("pct_rank_3y")):
            text += f"；位於過去3年第 {st['pct_rank_3y'] * 100:.0f} 百分位"
        fid = add("M", "risk", text)
        sections["risk"].append({"id": fid, "series": sid, "label": label, **st})
    if not g:
        warnings.append("GPR 沒有資料")

    # --- 全球新聞（GDELT） ---
    n_headlines = int(cfg.s("gdelt", "headlines_per_theme", default=8))
    theme_fact: dict[str, str] = {}
    for th in cfg.themes:
        st = signals.theme_stats(conn, th.key)
        if not st:
            warnings.append(f"GDELT 主題 {th.key} 沒有資料")
            continue
        text = (f"[GDELT] 主題「{th.label}」：近 {st['recent_days']} 天平均每日 {st['recent_count_avg']:,.0f} 篇"
                f"（占 GDELT 監測量 {st['share_recent'] * 100:.3f}%）")
        if finite(st["ratio"]):
            text += f"，為前 {st['base_days']} 天平均的 {st['ratio']:.2f} 倍"
            if finite(st["z"]):
                text += f"（z={st['z']:+.1f}）"
        else:
            text += "（歷史天數不足，無法比較）"
        if finite(st["tone_recent"]):
            text += f"；平均語氣 {st['tone_recent']:+.2f}"
            if finite(st["tone_base"]):
                text += f"（前期 {st['tone_base']:+.2f}；數值越低越負面）"
        text += f"。資料至 {st['last_date']}"
        fid = add("N", "news", text)
        theme_fact[th.key] = fid
        sections["news"].append({"id": fid, "key": th.key, "label": th.label, **st})
        for h in signals.headlines(conn, th.key, as_of, n_headlines, title_terms=th.title_terms):
            day = (h["seendate"] or "")[:8]
            day = f"{day[:4]}-{day[4:6]}-{day[6:8]}" if len(day) == 8 else "—"
            hid = add("H", "headline", f"[GDELT 標題｜{th.label}] {day} {h['domain']}（{h['language']}）：{h['title']}")
            sections["headlines"].append({"id": hid, "theme": th.key, "date": day, **h})

    # --- 預測市場（Polymarket） ---
    for m in signals.polymarket_rows(conn, as_of):
        text = (f"[Polymarket] 「{m['question']}」Yes 機率 {pct(m['prob_yes'], 1, False)}"
                f"（1週 {pp(m['chg_1w'])}，{m['chg_1w_source'] or '無變化資料'}）；到期 {m['end_date'] or '—'}；"
                f"累計成交量 {num(m['volume'], 0)}；事件：{m['event_title']}")
        fid = add("P", "pm", text)
        sections["pm"].append({"id": fid, **m})

    # --- 台股大盤 ---
    ms = signals.market_stats(conn)
    names = {"taiex": "加權指數（證交所）", "taiex_tri": "加權報酬指數（含息，FinMind）",
             "tpex": "櫃買指數（櫃買中心）", "tpex_tri": "櫃買報酬指數（含息，FinMind）"}

    def span_chg(st: dict, key: str, days: int) -> str:
        """變化率算不出來時說明原因：資料從哪天開始、還不夠長（證交所／櫃買 OpenAPI 只有當日資料，要逐日累積）。"""
        if finite(st[key]):
            return pct(st[key])
        first, last = date.fromisoformat(st["first_date"]), date.fromisoformat(st["last_date"])
        if first > last - timedelta(days=days):
            return f"—（資料從 {st['first_date']} 開始，還不到 {days // 7} 週）"
        return "—"

    for key, label in names.items():
        if key in ms:
            st = ms[key]
            fid = add("T", "market", f"[台股] {label} {st['last']:,.2f}（{st['last_date']}）；"
                                     f"1週 {span_chg(st, 'chg_1w', 7)}、4週 {span_chg(st, 'chg_4w', 28)}")
            sections["market"].append({"id": fid, "key": key, "label": label, **st})
    if "trade_value" in ms and ms["trade_value"]["avg_prev"]:
        st = ms["trade_value"]
        fid = add("T", "market", f"[台股] 集中市場成交金額（{st['last_date']}）為前 {st['n_prev']} 筆紀錄平均的 "
                                 f"{st['last'] / st['avg_prev']:.2f} 倍")
        sections["market"].append({"id": fid, "key": "trade_value", "label": "成交金額／前期平均", **st})
    flow_names = {"foreign_twse": "上市外資買賣超（FinMind）", "trust_twse": "上市投信買賣超（FinMind）",
                  "foreign_tpex": "上櫃外資及陸資買賣超（櫃買中心）", "trust_tpex": "上櫃投信買賣超（櫃買中心）"}
    for key, label in flow_names.items():
        if key in ms:
            st = ms[key]
            text = f"[台股] {label}：最近 {st['n_5']} 個交易日合計 {yi(st['sum_5'])}"
            if st["n_20"] > st["n_5"]:  # 資料還不到 5 天時兩者相同，不重複列出
                text += f"、最近 {st['n_20']} 個交易日合計 {yi(st['sum_20'])}"
            fid = add("T", "market", text + f"（金額，至 {st['last_date']}）")
            sections["market"].append({"id": fid, "key": key, "label": label, **st})
    if "margin" in ms:
        st = ms["margin"]
        fid = add("T", "market", f"[台股] 上市櫃融資餘額（金額，FinMind，{st['last_date']}）：1週 {pct(st['chg_1w'])}、"
                                 f"4週 {pct(st['chg_4w'])}")
        sections["market"].append({"id": fid, "key": "margin", "label": "融資餘額", **st})

    # --- 個別標的 ---
    series: dict[str, PriceSeries] = {t.code: price_series(conn, t.code) for t in cfg.targets}
    bench_ps = series.get(bench)
    targets_meta = []
    for t in cfg.targets:
        ps = series[t.code]
        tid = f"{t.name}({t.code})"
        related: list[str] = []
        warnings.extend(ps.warnings)
        br, br_n = base_rate(ps, horizon, lookback)
        row = {"code": t.code, "name": t.name, "market": t.market, "kind": t.kind, "base_rate": br, "base_rate_n": br_n}
        if ps.empty:
            warnings.append(f"{tid} 沒有任何價格資料")
        else:
            r1, r4, r12 = ps.trailing_return(7), ps.trailing_return(28), ps.trailing_return(91)
            text = (f"[價格] {tid} 收盤 {num(ps.last_close)}（{ps.last_date}）；還原報酬 1週 {pct(r1)}、"
                    f"4週 {pct(r4)}、12週 {pct(r12)}")
            rel = {}
            if bench_ps is not None and not bench_ps.empty and t.code != bench:
                for k, days in (("1w", 7), ("4w", 28)):
                    a = ps.trailing_return(days)
                    b = bench_ps.ret_between(ps.last_date - timedelta(days=days), ps.last_date)
                    rel[k] = (a - b) if finite(a) and finite(b) else None
                text += f"；相對 {bench}：1週 {pp(rel['1w'])}、4週 {pp(rel['4w'])}"
            idx = ps.daily["index"]
            year_start = idx.index[-1] - pd.Timedelta(days=365)
            year = idx.loc[year_start:]
            from_high = float(idx.iloc[-1] / year.max() - 1) if len(year) >= 120 else None
            if finite(from_high):
                # 資料還不滿一年時，高點只涵蓋已收集的期間
                span = "52 週" if idx.index[0] <= year_start else f"已收集的 {len(year)} 個交易日"
                text += f"；距{span}還原高點 {pct(from_high)}"
            text += (f"；「{horizon}週後上漲」基準率 {pct(br, 0, False)}（最近 {br_n} 個週五起算的重疊視窗）" if finite(br)
                     else f"；基準率尚無（只有 {br_n} 個視窗，需 {MIN_BASE_RATE_WINDOWS} 個）")
            if ps.unadjusted_note:
                text += f"。註：{ps.unadjusted_note}"
            fid = add("S", "target", text, t.code)
            related.append(fid)
            row.update({"last_date": ps.last_date.isoformat(), "last_close": ps.last_close, "ret_1w": r1,
                        "ret_4w": r4, "ret_12w": r12, "rel_1w": rel.get("1w"), "rel_4w": rel.get("4w"),
                        "from_high": from_high, "price_fact": fid})
        v = signals.latest_valuation(conn, t.code)
        if v and t.kind == "stock":
            fid = add("S", "target", f"[估值] {tid}（{v['date']}，{'證交所' if v['source'] == 'twse_openapi' else '櫃買中心'}）："
                                     f"本益比 {num(v['pe'])}、殖利率 {num(v['dividend_yield'])}%、股價淨值比 {num(v['pb'])}",
                      t.code)
            related.append(fid)
            row.update({"pe": v["pe"], "dividend_yield": v["dividend_yield"], "pb": v["pb"]})
        rv = signals.latest_revenue(conn, t.code)
        if rv:
            fid = add("S", "target", f"[月營收] {tid} {rv['ym']} 營收年增 {num(rv['yoy'], 1, True)}%、月增 {num(rv['mom'], 1, True)}%、"
                                     f"累計年增 {num(rv['cum_yoy'], 1, True)}%（產業別：{rv['industry']}）"
                                     + (f"；公司備註：{rv['note']}" if rv.get("note") and rv["note"] not in ("-", "") else ""),
                      t.code)
            related.append(fid)
            row.update({"industry": rv["industry"], "rev_ym": rv["ym"], "rev_yoy": rv["yoy"], "rev_cum_yoy": rv["cum_yoy"]})
        for ev in signals.upcoming_events(conn, t.code, as_of):
            what = {"cash_dividend": "除息", "rights": "除權（含配股或現增）", "exright": ev.get("note") or "除權息",
                    "dividend": "除權息"}.get(ev["kind"], ev["kind"])
            extra = f"，現金股利 {num(ev['cash_amount'], 4)}" if finite(ev.get("cash_amount")) else ""
            fid = add("E", "event", f"[事件] {tid} 預計 {ev['date']} {what}{extra}（來源：{ev['source']}）", t.code)
            related.append(fid)
            sections["events"].append({"id": fid, "code": t.code, "name": t.name, **ev})
        if cfg.s("ptt", "enabled", default=False):
            pst = signals.ptt_stats(conn, t.code)
            if pst:
                fid = add("R", "retail", f"[PTT] {tid} 標題提及：近 {pst['recent_days']} 天平均每日 {pst['recent_avg']:.1f} 次"
                                         + (f"，前 {pst['base_days']} 天平均 {pst['base_avg']:.1f} 次" if finite(pst['base_avg']) else ""),
                          t.code)
                related.append(fid)
                sections["retail"].append({"id": fid, "code": t.code, **pst})
        row["themes"] = [theme_fact[k] for k in t.themes if k in theme_fact]
        row["related_fact_ids"] = related
        targets_meta.append(row)
        sections["targets"].append(row)

    sections["charts"] = chart_series(conn, series)

    # --- 產業營收 ---
    focus = sorted({r.get("industry") for r in targets_meta if r.get("industry")})
    ind = signals.industry_revenue(conn, focus)
    if ind:
        sections["industry"] = {"ym": ind["ym"], "items": []}
        if ind["total"]:
            fid = add("D", "industry", f"[營收] {ind['ym']} 全體上市櫃公司營收年增 {pct(ind['total']['yoy'])}"
                                       f"（加總計算，{ind['total']['n']} 家）")
            sections["industry"]["total"] = {"id": fid, **ind["total"]}
        for it in ind["items"]:
            text = f"[營收] {it['industry']} {ind['ym']} 營收年增 {pct(it['yoy'])}（{it['n']} 家加總）"
            if finite(it["prev_yoy"]):
                text += f"，上月 {pct(it['prev_yoy'])}"
            fid = add("D", "industry", text)
            sections["industry"]["items"].append({"id": fid, **it})
            for row in targets_meta:
                if row.get("industry") == it["industry"]:
                    row["related_fact_ids"].append(fid)

    # --- 曝險假設與歷史檢驗 ---
    results: list[SensitivityResult] = run_sensitivity(conn, cfg, series)
    arrow = {1: "↑", -1: "↓", 0: "?"}
    for r in results:
        t = cfg.target(r.code)
        is_pct = cfg.factors[r.factor].transform == "pct"

        def fval(x: float | None, signed: bool = True) -> str:
            return pct(x, 2, signed) if is_pct else sig(x, 4, signed)

        text = (f"[曝險假設] {r.factor_label} 上升 → {t.name}({t.code}) {arrow[r.sign]}（{r.mechanism}）。"
                f"歷史檢驗（同週週資料，{r.n} 週）：")
        if r.beta is not None:
            text += f"β={sig(r.beta)}、t={r.t:+.1f}、相關係數 {r.corr:+.2f} → {r.verdict}"
            if finite(r.effect_1sd):
                text += f"；因子變動一個標準差（{fval(r.x_sd, False)}）時，同週報酬平均差 {pct(r.effect_1sd)}"
        else:
            text += r.verdict
        if finite(r.latest_factor_change):
            # 那週的資料不完整時要講清楚（週加總的因子只加了幾天，比整週的標準差小是正常的）。
            # 兩種情況：這週還沒過完；或那週已過，但來源只更新到週中（例如 FRED 的布蘭特油價）。
            upto = ""
            if r.latest_obs and r.latest_week and r.latest_obs < r.latest_week:
                upto = f"，資料只到 {r.latest_obs}"
                if as_of.isoformat() <= r.latest_week:
                    upto += "，這週還沒過完"
            text += f"。最近一週因子值 {fval(r.latest_factor_change)}（{r.latest_week} 當週{upto}）"
        fid = add("X", "exposure", text, r.code)
        sections["sensitivity"].append({"id": fid, **asdict(r)})
        for row in targets_meta:
            if row["code"] == r.code:
                row["related_fact_ids"].append(fid)

    # --- 資料累積進度與漏收的交易日 ---
    prog = progress.accumulation(conn, cfg, series, results)
    sections["progress"] = prog
    for row in prog["targets"]:
        if row["missing"]:
            warnings.append(f"{row['name']}({row['code']}) 有 {len(row['missing'])} 個交易日沒有收盤價"
                            f"（{progress.missing_text(row['missing'])}）：多半是那天沒有收集到"
                            "（OpenAPI 只有當日快照，補不回來；個股暫停交易也會這樣）。"
                            "跨過這些日子的報酬會合併成一段計算，期間若有除權息，還原可能不準確")

    # --- 過往判斷 ---
    track = journal.track_record(conn, band)
    prev = previous_report(conn)
    o = track["overall"]
    if o["n"]:
        text = (f"[紀錄] 已驗證 {o['n']} 筆判斷：平均 Brier {o['brier']:.3f}，基準率 Brier {o['base_brier']:.3f}"
                f"（技能分數 {num(o['skill'], 2, True)}）；非中性判斷 {o['calls']} 筆、命中 {o['hits']} 筆；"
                f"平均給出機率 {o['avg_prob']:.2f}，實際上漲比例 {o['up_rate']:.2f}")
        if o.get("n_vs_half"):
            text += f"；其中 {o['n_vs_half']} 筆當時沒有基準率，以 0.5 比較"
        add("J", "journal", text)
        for code, s in track["by_code"].items():
            if s["n"] >= 3:
                add("J", "journal", f"[紀錄] {code}：{s['n']} 筆，Brier {s['brier']:.3f} vs 基準 {s['base_brier']:.3f}，"
                                    f"平均機率 {s['avg_prob']:.2f}、實際上漲比例 {s['up_rate']:.2f}", code)
    else:
        add("J", "journal", f"[紀錄] 目前沒有已到期可驗證的判斷（待驗證 {track['pending']} 筆）")
    if prev:
        parts = "、".join(f"{p['code']} {p['prob_up_4w']:.2f}" for p in prev["targets"] if p.get("prob_up_4w") is not None)
        add("J", "journal", f"[紀錄] 上一份報告（資料日 {prev['as_of']}）的 4 週上漲機率：{parts}")

    return FactPack(as_of=as_of.isoformat(), generated_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
                    horizon_weeks=horizon, benchmark=bench, facts=facts, targets=targets_meta, sections=sections,
                    source_status=source_status(conn), warnings=sorted(set(warnings)), previous=prev, track=track)
