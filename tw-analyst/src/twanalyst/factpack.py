"""事實包：把所有統計量整理成有編號的中文事實，交給 AI 引用；同時保留結構化資料給報告表格使用。

分兩個階段組裝（一份週報呼叫 AI 兩次）：
  1. build_global：全球與大盤的事實（stage="global"）。AI 先看這些，判斷情勢、各因子接下來的方向、看好看壞的產業。
  2. add_stocks：程式依 AI 的判斷做全市場篩選後，補上候選股、持股、固定追蹤標的的逐檔事實（stage="stock"）。
build() 一次做完兩個階段（不篩選，只有固定追蹤標的與持股），給 factpack 指令與測試用。

編號前綴：
  M 總經與風險指標（settings.yaml 的 macro_series、GPR、國發會景氣指標、NOAA 聖嬰指數）、官方政策聲明（聯準會、中央銀行）
  G 全球事件（地震、災害警報、疫情通報、科學預印本數量）
  N 新聞主題（GDELT）與中央社標題總覽   H 新聞標題（GDELT、中央社）   B 上市櫃重大訊息
  P 預測市場（Polymarket）         T 台股大盤                F 因子（篩選用的總經變數）
  I 產業概況（篩選名單內）         D 產業營收                J 過往判斷紀錄
  S 個別標的（價格、估值、營收）   K 篩選名次與因子敏感度    Q 持股部位    L 參考價位
  X 曝險假設與歷史檢驗             E 即將發生的除權息        R PTT 股票板的篇數（只有計數）
  A 市場關注度（產業、題材、個股的成交是否異常活躍）
  C 個股新聞標題（FinMind 彙整的各家媒體；第一階段列一部分，候選、持股與固定追蹤在第二階段補齊）"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta, timezone

import pandas as pd

from twanalyst import holdings as hold
from twanalyst import attention, domains, journal, progress, screen, signals, store, universe, world
from twanalyst.news import global_facts as news_facts, headline_facts, headline_facts_for, missing_announcements
from twanalyst.config import MACRO_SOURCE_LABELS, Config, Target
from twanalyst.prices import MIN_BASE_RATE_WINDOWS, PriceSeries, base_rate, price_series
from twanalyst.sensitivity import SensitivityResult, run as run_sensitivity
from twanalyst.signals import finite
from twanalyst.store import Connection

ROLE_LABELS = {"candidate": "候選", "holding": "持股", "watch": "固定追蹤"}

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
    stage: str = "global"   # global：第一次呼叫 AI 就給；stock：篩選之後才有的逐檔事實


GLOBAL_VIEW_KEY = "上一步的全球判斷"   # 第二次呼叫 AI 時，第一次的結論放在這個鍵底下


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
        """全部的事實（factpack 指令用）。"""
        return {
            "as_of": self.as_of, "horizon_weeks": self.horizon_weeks, "benchmark": self.benchmark,
            "targets": self.targets,
            "facts": [{"id": f.id, "cat": f.cat, "text": f.text} for f in self.facts],
            "source_status": self.source_status, "data_warnings": self.warnings,
            "previous_report": self.previous,
        }

    def prompt_global(self) -> dict:
        """第一次呼叫 AI：只有全球與大盤的事實，加上可以表態的因子與產業清單。"""
        return {
            "as_of": self.as_of, "horizon_weeks": self.horizon_weeks,
            "factors": [{"factor": f["key"], "label": f["label"], "fact_id": f.get("id")}
                        for f in self.sections.get("factors", [])],
            "industries": [{"industry": i["industry"], "stocks_in_screen": i["n"], "fact_id": i.get("id")}
                           for i in self.sections.get("industries", []) if i.get("tiltable")],
            "news_stocks": [{"code": s["code"], "name": s["name"], "fact_ids": s["fact_ids"]}
                            for s in self.sections.get("news_stocks") or []],
            # 七個面向各有哪些事實：AI 要對每一類寫一筆判讀（domain_reads），只能引用列給那一類的事實
            "domains": [{"domain": d["domain"], "label": d["label"], "fact_ids": d["fact_ids"]}
                        for d in self.sections.get("domains") or []],
            "facts": [{"id": f.id, "cat": f.cat, "text": f.text} for f in self.facts if f.stage == "global"],
            "source_status": self.source_status, "data_warnings": self.warnings,
            "previous_report": self.previous,
        }

    def prompt_stocks(self, view: dict | None) -> dict:
        """第二次呼叫 AI：第一次的結論、它引用過的全球事實、大盤與過往紀錄，加上逐檔事實。"""
        cited = cited_ids(view)
        keep = {"market", "journal", "attention"}
        # 逐檔列為相關的事實有些是第一階段就有的（例如所屬產業的營收）：一併給，stocks 裡的編號才對得到內容
        related = {fid for t in self.targets for fid in t.get("related_fact_ids") or []}
        facts = [f for f in self.facts if f.stage == "stock" or f.id in cited or f.id in related or f.cat in keep]
        slim = ("code", "name", "role", "kind", "industry", "base_rate", "base_rate_n", "last_date", "levels",
                "related_fact_ids")
        scr = self.sections.get("screen") or {}
        return {
            "as_of": self.as_of, "horizon_weeks": self.horizon_weeks, "benchmark": self.benchmark,
            # 用中文的鍵名：用英文（global_view）時，AI 會把它照抄進寫給人看的句子裡（2026-12-10 的報告出現過）
            GLOBAL_VIEW_KEY: {k: (view or {}).get(k) for k in ("headline", "global_summary", "domain_reads", "top_changes",
                                                              "scenarios", "transmission", "factor_outlook",
                                                              "industry_tilts", "stock_news")},
            "picks_wanted": self.sections.get("picks_wanted", 0),
            "candidates": [t["code"] for t in self.targets if t.get("role") == "candidate"],
            "holdings": [t["code"] for t in self.targets if t.get("role") == "holding"],
            "watch": [t["code"] for t in self.targets if t.get("role") == "watch"],
            "stocks": [{k: t.get(k) for k in slim if t.get(k) is not None} for t in self.targets],
            "screen": {"weights": scr.get("weights"), "eligible": (scr.get("funnel") or {}).get("eligible"),
                       "note": f"候選是程式依上面的「{GLOBAL_VIEW_KEY}」從全市場篩出來的；分數是過去同週關係與常見選股條件，未經驗證能預測"},
            "facts": [{"id": f.id, "cat": f.cat, "text": f.text} for f in facts],
            "data_warnings": self.warnings,
        }

    def to_json(self) -> str:
        return json.dumps(asdict(self), ensure_ascii=False, default=str)

    @classmethod
    def from_json(cls, text: str) -> "FactPack":
        d = json.loads(text)
        d["facts"] = [Fact(**f) for f in d["facts"]]
        return cls(**d)


def cited_ids(output: dict | None) -> set[str]:
    """AI 輸出裡出現過的所有事實編號（任何層級的 fact_ids）。"""
    found: set[str] = set()

    def walk(x) -> None:
        if isinstance(x, dict):
            for k, v in x.items():
                if k == "fact_ids" and isinstance(v, list):
                    found.update(str(i) for i in v)
                else:
                    walk(v)
        elif isinstance(x, list):
            for v in x:
                walk(v)

    walk(output or {})
    return found


class _Ids:
    def __init__(self, existing: list[Fact] | None = None):
        self.n: dict[str, int] = {}
        for f in existing or []:  # 接著已有的編號往下編（第二階段補逐檔事實時用）
            prefix, num_part = f.id[:1], f.id[1:]
            if num_part.isdigit():
                self.n[prefix] = max(self.n.get(prefix, 0), int(num_part))

    def next(self, prefix: str) -> str:
        self.n[prefix] = self.n.get(prefix, 0) + 1
        return f"{prefix}{self.n[prefix]}"


# ---------- 組裝 ----------


# 已經停用的來源：runs 表裡還留著以前的紀錄，但不再列進「資料狀態」（不然會一直顯示它最後一次的失敗）。
# fred：2026-12-21 起不再向 FRED 取資料，原本的序列改由 macro 向各個原始來源收（見 sources/macro.py）。
RETIRED_SOURCES = {"fred"}


def source_status(conn: Connection) -> list[dict]:
    rows = conn.execute("SELECT source, MAX(finished_at) AS last_run FROM runs GROUP BY source ORDER BY source").fetchall()
    out = []
    for r in rows:
        if r["source"] in RETIRED_SOURCES:
            continue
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
            "picks": list(out.get("picks") or []),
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


def fval(x: float | None, transform: str, signed: bool = True) -> str:
    """因子的數值：變動率用百分比，其他用有效位數（單位跟著因子走）。"""
    return pct(x, 2, signed) if transform == "pct" else sig(x, 3, signed)


def build_global(conn: Connection, cfg: Config, as_of: date, prep: "screen.Prepared | None" = None) -> FactPack:
    """第一階段：全球、大盤、因子、產業概況與過往紀錄。prep 是 screen.prepare() 的結果（沒有就不列因子與產業概況）。"""
    ids = _Ids()
    facts: list[Fact] = []
    warnings: list[str] = list(cfg.warnings)
    sections: dict = {"macro": [], "risk": [], "news": [], "headlines": [], "pm": [], "market": [],
                      "targets": [], "industry": {}, "sensitivity": [], "events": [], "retail": [],
                      "factors": [], "industries": [], "themes": {}}
    lookback = int(cfg.s("lookback_weeks", default=156))
    horizon = int(cfg.s("horizon_weeks", default=4))
    band = tuple(cfg.s("neutral_band", default=[0.45, 0.55]))
    bench = str(cfg.s("benchmark", default=""))

    def add(prefix: str, cat: str, text: str, code: str | None = None) -> str:
        fid = ids.next(prefix)
        facts.append(Fact(id=fid, cat=cat, text=text, code=code))
        return fid

    # --- 總經（美國與全球的利率、指數、物價、新聞指數；每個序列的來源寫在 settings.yaml 的 macro_series） ---
    for fs in cfg.macro_series:
        tag = f"{MACRO_SOURCE_LABELS.get(fs.source, fs.source)} {fs.id}"
        st = signals.macro_stats(conn, fs, as_of, lookback)
        if not st:
            warnings.append(f"{tag} 沒有資料")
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
        fid = add("M", "macro", f"[{tag}] {text}")
        sections["macro"].append({"id": fid, "series": fs.id, "source": fs.source, "label": fs.label, "unit": fs.unit,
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
    missing: list[str] = []   # 新聞量從來沒收到的主題
    stale: list[str] = []     # 新聞量停在 3 天以前的主題
    no_heads: list[str] = []  # 最近沒有標題的主題
    for th in cfg.themes:
        st = signals.theme_stats(conn, th.key)
        if not st:
            warnings.append(f"GDELT 主題 {th.key} 沒有資料")
            missing.append(th.label)
        else:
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
            if date.fromisoformat(st["last_date"]) < as_of - timedelta(days=3):
                stale.append(f"{th.label}（至 {st['last_date']}）")
            fid = add("N", "news", text)
            theme_fact[th.key] = fid
            sections["news"].append({"id": fid, "key": th.key, "label": th.label, **st})
        # 新聞量、標題、語氣是分開的三個請求（GDELT 限流，不一定同一天收到）：有標題就列，不等新聞量
        heads = signals.headlines(conn, th.key, as_of, n_headlines, title_terms=th.title_terms)
        if not heads:
            no_heads.append(th.label)
        for h in heads:
            day = (h["seendate"] or "")[:8]
            day = f"{day[:4]}-{day[4:6]}-{day[6:8]}" if len(day) == 8 else "—"
            hid = add("H", "headline", f"[GDELT 標題｜{th.label}] {day} {h['domain']}（{h['language']}）：{h['title']}")
            sections["headlines"].append({"id": hid, "theme": th.key, "date": day, **h})
    if cfg.themes and (missing or stale or no_heads):
        # 2026-12-13：GDELT 大部分請求會被限流，之前 10 個主題有 7 個從來沒有資料，而事實包沒有說——AI 與讀報告的人都看不出缺了什麼
        parts = [f"{len(cfg.themes)} 個主題裡 {len(cfg.themes) - len(missing)} 個有新聞量資料"]
        if missing:
            parts.append("還沒有新聞量資料的主題：" + "、".join(missing))
        if stale:
            parts.append("新聞量停在 3 天以前的主題：" + "、".join(stale))
        if no_heads:
            parts.append("最近 10 天沒有收到標題的主題：" + "、".join(no_heads))
        gid = add("N", "news", "[GDELT] 收集狀況：" + "；".join(parts)
                               + "。GDELT 會限流，收集不到是收集的問題：沒有資料或資料舊，不代表那個主題沒有新聞或情勢平靜")
        sections["news_gaps"] = {"id": gid, "total": len(cfg.themes), "missing": missing, "stale": stale, "no_headlines": no_heads}

    # --- 預測市場（Polymarket） ---
    for m in signals.polymarket_rows(conn, as_of):
        text = (f"[Polymarket] 「{m['question']}」Yes 機率 {pct(m['prob_yes'], 1, False)}"
                f"（1週 {pp(m['chg_1w'])}，{m['chg_1w_source'] or '無變化資料'}）；到期 {m['end_date'] or '—'}；"
                f"累計成交量 {num(m['volume'], 0)}；事件：{m['event_title']}")
        fid = add("P", "pm", text)
        sections["pm"].append({"id": fid, **m})
    if not sections["pm"] and (cfg.settings.get("polymarket") or {}).get("queries"):
        warnings.append("預測市場（Polymarket）這次沒有資料，原因見「資料狀態」表的 polymarket 那一列")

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
    # 期貨上的散戶與外資部位（2026-12-11 加入，只當背景）：檢驗結果寫進事實，AI 才不會把它當成訊號
    fs = signals.futures_positioning(conn)
    tested = "2020～2026 的每週資料檢驗過：和之後 4 週大盤報酬沒有可靠的關係，只當背景，不是訊號"
    if "retail" in fs:
        st = fs["retail"]
        prev = f"，5 個交易日前 {st['prev']:+.1%}" if st["prev"] is not None else ""
        fid = add("T", "market", f"[期貨] 散戶多空比（小台，FinMind，{st['last_date']}）{st['last']:+.1%}（正的代表散戶淨偏多）"
                                 f"{prev}；在過去一年裡的百分位 {st['pct_1y']:.0%}（0% 是一年來最偏空）。{tested}")
        sections["market"].append({"id": fid, "key": "retail_futures", "label": "散戶多空比（小台）", **st})
    if "foreign" in fs:
        st = fs["foreign"]
        prev = f"，5 個交易日前 {st['prev']:+,.0f} 口" if st["prev"] is not None else ""
        fid = add("T", "market", f"[期貨] 外資台指期淨未平倉（大台口數，小台折成四分之一，FinMind，{st['last_date']}）"
                                 f"{st['last']:+,.0f} 口{prev}；在過去一年裡的百分位 {st['pct_1y']:.0%}（0% 是一年來最偏空）。{tested}")
        sections["market"].append({"id": fid, "key": "foreign_futures", "label": "外資期貨淨部位", **st})

    sections["themes"] = theme_fact

    # --- 國內景氣（國發會）與氣候（NOAA 聖嬰指數）：月資料 ---
    sections["domestic"] = domestic_facts(conn, add)

    # --- 官方政策聲明（聯準會、中央銀行）與全球事件（地震、災害警報、疫情、科學）：2026-12-13 加入 ---
    sections["policy"], w1 = world.policy_facts(conn, cfg, as_of, add)
    sections["world"], w2 = world.event_facts(conn, cfg, as_of, add)
    warnings += w1 + w2

    # --- 新聞與輿論：中央社標題、重大訊息、PTT 股票板的篇數（AI 依這些判斷個股的新聞輿論影響） ---
    sections.update(news_facts(conn, cfg, as_of, add))

    # --- 因子與產業概況（全市場篩選用） ---
    if prep is not None and prep.ready:
        for f in prep.factor_stats:
            tr = f["transform"]
            text = (f"[因子 {f['key']}] {f['label']}：最近一週（{f['last_week']} 當週）{fval(f['last'], tr)}"
                    f"（比平均高 {f['z_last']:+.1f} 個標準差），近 4 週平均 {fval(f['avg_4w'], tr)}；"
                    f"過去 {f['weeks']} 週平均 {fval(f['mean'], tr)}、標準差 {fval(f['sd'], tr, False)}。"
                    f"方向的定義：up＝未來 {horizon} 週平均高於過去平均，down＝低於過去平均")
            if f["key"] in cfg.factors and cfg.factors[f["key"]].ffill:
                text += "。這是月資料：每月公布時那一週才有變化，其餘週的變化是 0"
            fid = add("F", "factor", text)
            sections["factors"].append({"id": fid, **f})
        table = screen.industry_table(prep)
        can_tilt = set(screen.tiltable(table))
        ym = max((rv["ym"] for rv in prep.revenue.values() if rv.get("ym")), default="")
        for it in table:
            text = (f"[產業] {it['industry']}：篩選名單內 {it['n']} 檔；近 4 週平均還原報酬 {pct(it['ret_4w'])}"
                    f"（上漲的占 {pct(it['up_4w'], 0, False)}）、近 12 週 {pct(it['ret_12w'])}")
            if finite(it["rev_yoy"]):
                text += f"；最新月營收年增 {pct(it['rev_yoy'])}（{it['rev_n']} 檔加總，資料月份最新到 {ym}）"
            fid = add("I", "industry_stat", text)
            sections["industries"].append({"id": fid, "tiltable": it["industry"] in can_tilt, **it})
        for d in prep.dropped:
            warnings.append(f"篩選沒有用到的因子：{d}")

        # --- 市場關注度：哪些產業、題材的成交異常活躍，從哪一天開始 ---
        if cfg.s("attention", "enabled", default=True):
            att = attention.build(conn, cfg, prep)
            warnings.extend(att.pop("warnings", []))
            if att["ready"]:
                att["id"] = add("A", "attention", attention.summary_text(att))
                news = {n["key"]: n for n in sections["news"]}
                for g in att["groups"]:
                    text = attention.group_text(g, att)
                    if g.get("theme") in news:
                        g["news"] = {k: news[g["theme"]].get(k) for k in ("id", "label", "ratio", "recent_count_avg", "last_date")}
                        text += f"。對應的新聞主題「{news[g['theme']]['label']}」的熱度見 {news[g['theme']]['id']}"
                    g["id"] = add("A", "attention", text)
                for g in att["industries"]:
                    if g["stage"] != "normal":
                        g["id"] = add("A", "attention", attention.group_text(g, att))
                text = attention.new_text(att)
                if text:
                    att["new_id"] = add("A", "attention", text)
            sections["attention"] = att

    # --- 個股新聞標題（FinMind 彙整的各家媒體）：要先知道哪些股票比較可能進候選，所以排在因子與關注度之後 ---
    warnings += headline_facts(conn, cfg, as_of, add, sections, news_order(conn, cfg, prep, sections.get("attention") or {}))

    # --- 產業營收（全體，以及年增最高與最低的產業） ---
    ind = signals.industry_revenue(conn, [])
    if ind:
        sections["industry"] = {"ym": ind["ym"], "items": []}
        if ind["total"]:
            fid = add("D", "industry", f"[營收] {ind['ym']} 全體上市櫃公司營收年增 {pct(ind['total']['yoy'])}"
                                       f"（加總計算，{ind['total']['n']} 家）")
            sections["industry"]["total"] = {"id": fid, **ind["total"]}
        for it in ind["items"]:
            fid = add("D", "industry", industry_revenue_text(it, ind["ym"]))
            sections["industry"]["items"].append({"id": fid, **it})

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
    by_role = track.get("by_role") or {}
    if by_role.get("pick") or by_role.get("passed"):
        def role_text(key: str) -> str:
            r = by_role.get(key)
            if not r:
                return f"{journal.ROLE_LABELS[key]}的還沒有到期的"
            return (f"{journal.ROLE_LABELS[key]}的 {r['n']} 筆：實際上漲比例 {r['up_rate']:.2f}、"
                    f"平均 {horizon} 週還原報酬 {pct(r['avg_return'])}、平均給出機率 {r['avg_prob']:.2f}")
        add("J", "journal", f"[紀錄] 推薦與沒推薦的比較（已到期的）：{role_text('pick')}；{role_text('passed')}")
    if prev:
        parts = "、".join(f"{p['code']} {p['prob_up_4w']:.2f}" for p in prev["targets"] if p.get("prob_up_4w") is not None)
        add("J", "journal", f"[紀錄] 上一份報告（資料日 {prev['as_of']}）的 4 週上漲機率：{parts}")

    # --- 每個面向（財經、政治、天災與氣候、疫情、輿論、流行、科學）有哪些事實：AI 要對七類各寫一筆判讀 ---
    sections["domains"] = domains.index(cfg, sections)

    return FactPack(as_of=as_of.isoformat(), generated_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
                    horizon_weeks=horizon, benchmark=bench, facts=facts, targets=[], sections=sections,
                    source_status=source_status(conn), warnings=sorted(set(warnings)), previous=prev, track=track)


def news_order(conn: Connection, cfg: Config, prep: "screen.Prepared | None", att: dict) -> list[str]:
    """第一次呼叫 AI 之前，個股新聞先給哪些股票（代號，前面的優先）。

    要給的是可能進候選的，可是篩選要用這次的判斷、判斷還沒有做：先用上一份正式週報的因子展望與產業傾向試算一次名次，
    前 first_ranked 檔先給；接著是成交異常活躍的（名次一週可以差很多，2026-12-22 查到有一檔是先異常活躍、下一週才排到前面）；
    其餘照試算的名次。"""
    if prep is None or not prep.ready:
        return []
    outlook = None
    r = conn.execute("SELECT output_json FROM reports WHERE dry_run=0 AND output_json IS NOT NULL ORDER BY id DESC LIMIT 1").fetchone()
    if r:
        last = screen.outlook_from(json.loads(r["output_json"]))
        outlook = screen.Outlook(factors=last.factors, industries=last.industries) if last else None
    ranked = [x["code"] for x in screen.run(prep, cfg, outlook).get("all") or []]
    k = int(cfg.s("stocknews", "first_ranked", default=40))
    head, rest = ranked[:k], ranked[k:]
    active = {c for c, a in (att.get("stocks") or {}).items() if a.get("active")} if att.get("ready") else set()
    return head + [c for c in rest if c in active] + [c for c in rest if c not in active]


def _latest_points(conn: Connection, source: str, sid: str, n: int = 13) -> list[tuple[str, float]]:
    """最新的 n 筆（新的在前）。"""
    rows = conn.execute("SELECT date, value FROM series_obs WHERE source=? AND series_id=? AND value IS NOT NULL "
                        "ORDER BY date DESC LIMIT ?", (source, sid, n)).fetchall()
    return [(r["date"], float(r["value"])) for r in rows]


def domestic_facts(conn: Connection, add) -> list[dict]:
    """國發會景氣指標與 NOAA 聖嬰指數（月資料）各一筆 M 事實。"""
    from twanalyst.sources import ndc, noaa

    out: list[dict] = []
    parts: list[str] = []
    months: list[str] = []
    for sid in ("score", "leading_cyc", "coincident_cyc", "export_orders"):
        pts = _latest_points(conn, "ndc", sid)
        if not pts:
            continue
        d, v = pts[0]
        month = ndc.data_month(d)
        prev = pts[1][1] if len(pts) > 1 else None
        y_ago = date.fromisoformat(d).replace(year=date.fromisoformat(d).year - 1).isoformat()
        yago = next((x for dd, x in pts if dd == y_ago), None)
        extra = [f"上月 {prev:g}"] if prev is not None else []
        if yago is not None:
            extra.append(f"去年同月 {yago:g}")
        months.append(month)
        parts.append(f"{ndc.LABELS[sid]}{'' if not months or month == months[0] else f'（{month}）'} {v:g}"
                     + (f"（{'、'.join(extra)}）" if extra else ""))
        out.append({"source": "ndc", "series": sid, "label": ndc.LABELS[sid], "period": month, "last": v,
                    "prev": prev, "yago": yago})
    if parts:
        fid = add("M", "macro", f"[國發會] 景氣指標 {months[0]}：" + "；".join(parts))
        for o in out:
            o["id"] = fid
    pts = _latest_points(conn, "noaa", "ONI")
    if pts:
        d, v = pts[0]
        text = f"[NOAA] 聖嬰指數 ONI（Niño 3.4 海域海溫距平的三個月移動平均）{noaa.season_text(d)}：{v:+.2f}°C"
        extra = []
        if len(pts) > 1:
            extra.append(f"前一期 {noaa.season_label(pts[1][0])} {pts[1][1]:+.2f}")
        if len(pts) > 12:
            extra.append(f"一年前 {noaa.season_label(pts[12][0])} {pts[12][1]:+.2f}")
        if extra:
            text += f"（{'、'.join(extra)}）"
        text += "。NOAA 以 +0.5 以上為聖嬰（El Niño）狀態、−0.5 以下為反聖嬰（La Niña）狀態"
        fid = add("M", "macro", text)
        out.append({"id": fid, "source": "noaa", "series": "ONI", "label": "聖嬰指數 ONI", "period": noaa.season_label(d),
                    "last": v, "prev": pts[1][1] if len(pts) > 1 else None})
    return out


def industry_revenue_text(it: dict, ym: str) -> str:
    text = f"[營收] {it['industry']} {ym} 營收年增 {pct(it['yoy'])}（{it['n']} 家加總）"
    if finite(it["prev_yoy"]):
        text += f"，上月 {pct(it['prev_yoy'])}"
    return text


def stock_targets(conn: Connection, cfg: Config, scr: dict | None = None) -> tuple[list[Target], dict[str, str], list[str]]:
    """這份報告要逐檔評估的標的與身分，順序：候選（依篩選名次）→ 持股 → 固定追蹤。回傳（標的, 代號→身分, 警示）。"""
    targets: list[Target] = []
    roles: dict[str, str] = {}
    warns: list[str] = []
    watch = {t.code: t for t in cfg.targets}

    def target(code: str) -> Target:
        if code in watch:
            return watch[code]
        info = universe.lookup(conn, code)
        if info:
            return Target(code=code, name=info["name"] or code, market=info["market"] or "twse", kind=info["kind"])
        warns.append(f"{code} 查不到名稱與市場別：代號可能打錯，或這檔還沒有收集過資料（先執行一次 twanalyst collect）")
        return Target(code=code, name=code, market="twse", kind="stock")

    for code in (scr or {}).get("candidates", []):
        targets.append(target(code))
        roles[code] = "candidate"
    for h in cfg.holdings:
        if h.code not in roles:
            targets.append(target(h.code))
            roles[h.code] = "holding"
    for t in cfg.targets:
        if t.code not in roles:
            targets.append(t)
            roles[t.code] = "watch"
    return targets, roles, warns


def screen_text(tid: str, row: dict, scr: dict) -> str:
    used = scr.get("weights") or {}
    comp = "、".join(f"{screen.PART_LABELS[p]} {'—' if row['parts'].get(p) is None else format(row['parts'][p], '+.2f')}"
                     for p in screen.PARTS if p in used)
    wtxt = "／".join(f"{screen.PART_LABELS[p]} {used[p]:.0%}" for p in screen.PARTS if p in used)
    return (f"[篩選] {tid} 全市場篩選第 {row['rank']} 名（通過門檻的 {scr['funnel'].get('eligible')} 檔中）；"
            f"總分 {row['score']:+.2f}＝{comp}（權重 {wtxt}；除產業傾向外都是全市場內的 z 分數）")


def sensitivity_text(tid: str, fit: dict, cfg: Config, n_factors: int) -> str:
    top = screen.top_betas(fit, cfg)
    r2 = f"，R²={fit['r2']:.2f}" if finite(fit.get("r2")) else ""
    text = f"[因子敏感度] {tid} 的週報酬對 {n_factors} 個因子做多元迴歸（同週，{fit.get('n') or fit.get('n_weeks')} 週{r2}）："
    if top:
        text += "；".join(f"{b['label']}高一個標準差時，同週報酬平均差 {pct(b['effect'], 2)}（t={b['t']:+.1f}）" for b in top)
    else:
        text += "沒有顯著（|t| ≥ 2）的因子"
    if finite(fit.get("macro_ret")):
        text += f"。代入這次的因子展望，同週報酬預估 {pct(fit['macro_ret'], 2)}（t={fit['macro_t']:+.1f}）"
    return text + "。這是過去同一週一起變動的程度，不代表可以預測"


def add_stocks(fp: FactPack, conn: Connection, cfg: Config, as_of: date, targets: list[Target], roles: dict[str, str],
               scr: dict | None = None, prep: "screen.Prepared | None" = None,
               outlook: "screen.Outlook | None" = None) -> None:
    """第二階段：在 fp 上補逐檔事實（候選、持股、固定追蹤）。scr 是 screen.run() 的結果。"""
    ids = _Ids(fp.facts)
    facts = fp.facts
    sections = fp.sections
    warnings: list[str] = list(fp.warnings)
    lookback = int(cfg.s("lookback_weeks", default=156))
    horizon = fp.horizon_weeks
    bench = fp.benchmark
    theme_fact: dict[str, str] = sections.get("themes") or {}
    detail: dict = (scr or {}).get("detail") or {}
    n_factors = len((scr or {}).get("factors") or (prep.factor_stats if prep else []))
    disposals = store.active_disposals(conn, as_of.isoformat())
    held = {h.code: h for h in cfg.holdings}
    att = sections.get("attention") or {}
    att_stocks: dict = (att.get("stocks") or {}) if att.get("ready") else {}
    att_groups = attention.groups_of(att)
    att_industry = {g["label"]: g["id"] for g in att.get("industries") or [] if g.get("id")}
    att_group_ids = {g["label"]: g["id"] for g in att.get("groups") or [] if g.get("id")}
    news_ids: dict[str, list[str]] = sections.get("news_by_code") or {}   # 第一階段提到這檔的中央社標題、個股新聞、重大訊息、PTT

    def add(prefix: str, cat: str, text: str, code: str | None = None) -> str:
        fid = ids.next(prefix)
        facts.append(Fact(id=fid, cat=cat, text=text, code=code, stage="stock"))
        return fid

    # 個股新聞與重大訊息：第一階段名額有限，這裡把這次要逐檔評估的補齊（ETF 不補：講 ETF 的多半是大盤整理）
    stocks_only = {t.code: t.name for t in targets if t.kind != "etf"}
    more_news = headline_facts_for(conn, cfg, as_of, add, sections, stocks_only)
    without = [c for c in stocks_only if not any(f.startswith("B") for f in news_ids.get(c, []))]
    for code, text in missing_announcements(conn, cfg, as_of, without).items():
        more_news.setdefault(code, []).append(add("B", "announcement", text, code))

    codes = [t.code for t in targets]
    series: dict[str, PriceSeries] = universe.series_bulk(conn, codes + ([bench] if bench and bench not in codes else []))
    bench_ps = series.get(bench)
    pos_rows, pos_total = hold.positions([h for h in cfg.holdings if h.code in series], series)
    pos_by = {r["code"]: r for r in pos_rows}

    targets_meta = []
    for t in targets:
        ps = series[t.code]
        role = roles.get(t.code, "watch")
        tid = f"{t.name}({t.code})"
        related: list[str] = []
        warnings.extend(ps.warnings)
        br, br_n = base_rate(ps, horizon, lookback)
        row = {"code": t.code, "name": t.name, "market": t.market, "kind": t.kind, "role": role,
               "base_rate": br, "base_rate_n": br_n}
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

        # 篩選名次與因子敏感度：在篩選名單裡的用篩選結果；不在的（例如 ETF）另外算一份敏感度，沒有名次
        fit = detail.get(t.code)
        if fit:
            fid = add("K", "screen", screen_text(tid, fit, scr), t.code)
            related.append(fid)
            row.update({"screen_rank": fit["rank"], "screen_score": fit["score"], "screen_fact": fid})
        elif prep is not None and prep.ready and not ps.empty:
            fit = screen.fit_one(prep, ps, outlook)
        if fit and fit.get("betas"):
            fid = add("K", "screen", sensitivity_text(tid, fit, cfg, n_factors), t.code)
            related.append(fid)
            row["betas"] = fit["betas"]
        if t.code in disposals:
            d = disposals[t.code]
            fid = add("K", "screen", f"[處置] {tid} 目前是處置股票（處置期間 {d['start_date']} ～ {d['end_date']}"
                                     + (f"，{d['measure']}" if d.get("measure") else "") + "）：撮合間隔拉長、買賣可能要預收款券",
                      t.code)
            related.append(fid)
            row["disposal"] = d
        # 市場關注度：成交異常活躍的、持股、在題材名單裡的各給一筆；其餘候選沒有這筆事實＝成交在平常範圍
        a = att_stocks.get(t.code)
        if a:
            row["attention"] = {k: a.get(k) for k in ("pct", "active", "ratio", "since", "open")}
            in_groups = att_groups.get(t.code, [])
            if a.get("active") or role == "holding" or in_groups:
                fid = add("A", "attention", attention.stock_text(tid, a, att, in_groups), t.code)
                related.append(fid)
                related.extend(att_group_ids[g] for g in in_groups if g in att_group_ids)

        if role == "holding":
            h, pos = held[t.code], pos_by.get(t.code)
            row.update({"shares": h.shares, "cost": h.cost})
            if pos and pos["value"] is not None:
                since = f"（{h.bought} 買進，已持有 {hold.held_days(h, as_of)} 天）" if h.bought else ""
                text = f"[持股] {tid}：持有 {h.shares:,.0f} 股" + (f"，每股成本 {num(h.cost)}" if h.cost else "") + since
                text += f"，現價 {num(pos['last_close'])}，市值 {pos['value']:,.0f} 元，"
                if h.cost:
                    text += (f"未實現損益 {pos['pnl']:+,.0f} 元（{pct(pos['pnl_pct'])}），"
                             f"占全部持股市值 {pct(pos['weight'], 1, False)}。損益只算價差，不含手續費、證交稅與已領的股利")
                else:
                    text += f"占全部持股市值 {pct(pos['weight'], 1, False)}。使用者沒有提供買進成本，所以沒有損益數字"
                fid = add("Q", "holding", text, t.code)
                related.append(fid)
                lv = hold.levels(ps, h.cost, horizon, lookback)
                fid = add("L", "level", f"[參考價位] {tid} 現價 {num(ps.last_close)}。可以選的價位代號：{hold.level_text(lv)}。"
                                        "價位由歷史收盤價算出（已還原除權息），「常見區間」是過去每週起算的 4 週報酬中間 80% 的範圍",
                          t.code)
                related.append(fid)
                row.update({"levels": lv, "position": pos})
            else:
                warnings.append(f"持股 {tid} 沒有價格資料，無法計算市值與損益：剛加進持股的標的要先執行一次 twanalyst collect")

        if role == "candidate" and not ps.empty:
            row["ref_levels"] = hold.levels(ps, None, horizon, lookback)  # 只給報告看；AI 只替持股選價位

        for ev in signals.upcoming_events(conn, t.code, as_of):
            what = {"cash_dividend": "除息", "rights": "除權（含配股或現增）", "exright": ev.get("note") or "除權息",
                    "dividend": "除權息"}.get(ev["kind"], ev["kind"])
            extra = f"，現金股利 {num(ev['cash_amount'], 4)}" if finite(ev.get("cash_amount")) else ""
            fid = add("E", "event", f"[事件] {tid} 預計 {ev['date']} {what}{extra}（來源：{ev['source']}）", t.code)
            related.append(fid)
            sections["events"].append({"id": fid, "code": t.code, "name": t.name, **ev})
        related.extend(news_ids.get(t.code, []) + more_news.get(t.code, []))
        if cfg.s("ptt", "enabled", default=False) and not any(f.startswith("R") for f in news_ids.get(t.code, [])):
            pst = signals.ptt_stats(conn, t.code)
            if pst and pst["recent_avg"] > 0:
                fid = add("R", "retail", f"[PTT] {tid} 標題提及：近 {pst['recent_days']} 天平均每日 {pst['recent_avg']:.1f} 次"
                                         + (f"，前 {pst['base_days']} 天平均 {pst['base_avg']:.1f} 次" if finite(pst['base_avg']) else ""),
                          t.code)
                related.append(fid)
                sections["retail"].append({"id": fid, "code": t.code, **pst})
        row["themes"] = [theme_fact[k] for k in t.themes if k in theme_fact]
        row["related_fact_ids"] = related
        targets_meta.append(row)
        sections["targets"].append(row)

    if pos_rows:
        priced = [r for r in pos_rows if r["value"] is not None]
        if priced:
            top = max(priced, key=lambda r: r["value"])
            missing = len(pos_rows) - len(priced)
            gap = f"（其中 {missing} 檔沒有價格資料，不計入合計）" if missing else ""
            fid = add("Q", "holding", f"[持股合計] {pos_total['n']} 檔{gap}，{hold.total_text(pos_total)}；"
                                      f"市值最大的是 {top['code']}，占 {pct(top['weight'], 1, False)}")
            pos_total["fact"] = fid
        sections["holdings"] = {"total": pos_total, "codes": [r["code"] for r in pos_rows]}
    if scr is not None:
        sections["screen"] = scr
        sections["picks_wanted"] = min(int(cfg.s("screen", "picks", default=10)), len(scr.get("candidates") or []))

    sections["charts"] = chart_series(conn, {c: series[c] for c in codes})

    # --- 這次評估的標的所屬產業的營收（第一階段只列了全體與年增最高、最低的產業） ---
    focus = sorted({r.get("industry") for r in targets_meta if r.get("industry")})
    ind = signals.industry_revenue(conn, focus)
    if ind:
        sec = sections.setdefault("industry", {})
        if not sec:
            sec.update({"ym": ind["ym"], "items": []})
        have = {it["industry"]: it["id"] for it in sec.get("items", [])}
        for it in ind["items"]:
            if it["industry"] not in have and it["industry"] in focus:
                fid = add("D", "industry", industry_revenue_text(it, ind["ym"]))
                sec["items"].append({"id": fid, **it})
                have[it["industry"]] = fid
        for row in targets_meta:
            if row.get("industry") in have:
                row["related_fact_ids"].append(have[row["industry"]])
    for row in targets_meta:
        if row.get("industry") in att_industry:
            row["related_fact_ids"].append(att_industry[row["industry"]])

    # --- 曝險假設與歷史檢驗 ---
    results: list[SensitivityResult] = run_sensitivity(conn, cfg, series)
    arrow = {1: "↑", -1: "↓", 0: "?"}
    name_of = {t.code: t.name for t in targets}
    for r in results:
        if r.code not in name_of:
            continue  # 這次沒有評估的標的（設定檔裡有假設，但不在這份報告的清單）
        is_pct = cfg.factors[r.factor].transform == "pct"

        def fval(x: float | None, signed: bool = True) -> str:
            return pct(x, 2, signed) if is_pct else sig(x, 4, signed)

        text = (f"[曝險假設] {r.factor_label} 上升 → {name_of[r.code]}({r.code}) {arrow[r.sign]}（{r.mechanism}）。"
                f"歷史檢驗（同週週資料，{r.n} 週）：")
        if r.beta is not None:
            text += f"β={sig(r.beta)}、t={r.t:+.1f}、相關係數 {r.corr:+.2f} → {r.verdict}"
            if finite(r.effect_1sd):
                text += f"；因子變動一個標準差（{fval(r.x_sd, False)}）時，同週報酬平均差 {pct(r.effect_1sd)}"
        else:
            text += r.verdict
        if finite(r.latest_factor_change):
            # 那週的資料不完整時要講清楚（週加總的因子只加了幾天，比整週的標準差小是正常的）。
            # 兩種情況：這週還沒過完；或那週已過，但來源只更新到週中（例如布蘭特油價會晚幾天）。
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

    # --- 資料累積進度與漏收的交易日（只看持股與固定追蹤的標的；候選股的歷史是整批補的） ---
    tracked = [t for t in targets if roles.get(t.code) != "candidate"]
    prog = progress.accumulation(conn, cfg, series, results, tracked)
    sections["progress"] = prog
    for row in prog["targets"]:
        if row["missing"]:
            warnings.append(f"{row['name']}({row['code']}) 有 {len(row['missing'])} 個交易日沒有收盤價"
                            f"（{progress.missing_text(row['missing'])}）：多半是那天沒有收集到"
                            "（OpenAPI 只有當日快照，補不回來；個股暫停交易也會這樣）。"
                            "跨過這些日子的報酬會合併成一段計算，期間若有除權息，還原可能不準確")

    fp.targets = targets_meta
    fp.warnings = sorted(set(warnings))


def build(conn: Connection, cfg: Config, as_of: date) -> FactPack:
    """不做全市場篩選的事實包：全球事實＋固定追蹤標的與持股的逐檔事實。"""
    fp = build_global(conn, cfg, as_of)
    targets, roles, warns = stock_targets(conn, cfg)
    fp.warnings = sorted(set(fp.warnings) | set(warns))
    add_stocks(fp, conn, cfg, as_of, targets, roles)
    return fp
