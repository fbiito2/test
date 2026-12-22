"""端到端（全部離線）：合成資料庫 → 事實包 → 報告 → 記錄判斷 → 期滿驗證，以及命令列 report 流程。
價格、總經、新聞與預測市場都是合成數字；營收與估值使用 tests/fixtures 的證交所／櫃買中心開放資料片段。

其他測試檔共用這裡的合成資料與假的 AI：
  populate            固定追蹤的十檔（tests/fixtures/watchlist.yaml）與全球資料
  populate_universe   全市場篩選名單：24 家合成公司（四個產業各六家）加上 2330、2317
  global_output_for   第一次呼叫（全球情勢）的假輸出
  stocks_output_for   第二次呼叫（逐檔評估）的假輸出
  legacy_output_for   改成全市場篩選之前的輸出格式（重畫舊報告用）
"""

import json
import re
from datetime import date, timedelta
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from conftest import load_fixture
from twanalyst import cli, factpack, journal, screen, store, universe
from twanalyst.report import render
from twanalyst.sources import tpex, twse
from twanalyst.synthesize import SynthesisResult, combine
from twanalyst.validate import validate

AS_OF = date(2026, 12, 9)
END = "2026-12-08"
# 推薦那一段的標題寫明判斷期間（2026-12-13 起）：從最後收盤日起算 4 週。之前叫「本週推薦（由高到低，共 10 檔）」，
# 使用者看成只看這一週
DUE = (date.fromisoformat(END) + timedelta(weeks=4)).isoformat()
PICKS_HEADING = f"本期推薦：{END} 收盤起 4 週，到 {DUE}（由高到低，共 10 檔）"
INDUSTRIES = ("甲產業", "乙產業", "丙產業", "丁產業")
UNIVERSE_START = "2023-08-01"


def ds(d) -> str:
    return d.strftime("%Y-%m-%d")


def walk(rng, n, start, vol, drift=0.0):
    return start * np.cumprod(1 + rng.normal(drift, vol, n))


# 2026-12-13 加進 settings.yaml 的新聞指數：合成資料另外產生（見 populate 的最後），原本的合成資料維持原樣。
# 2026-12-21 總經序列改接來源（不再用 FRED）之後 id 換了、消費者信心拿掉；順序沒變，所以合成的數字和以前一樣。
NEWS_INDEXES = {"GLOBAL_EPU", "EMV_TRADE", "EMV_NATSEC", "EMV_ELECTIONS", "EMV_INFECT"}


def populate(conn, cfg) -> None:
    rng = np.random.default_rng(7)
    days = pd.bdate_range("2022-01-03", END)
    n = len(days)

    def put(source, sid, values, idx=days):
        store.upsert_series(conn, source, sid, [(ds(d), float(v)) for d, v in zip(idx, values)])

    nasdaq = walk(rng, n, 12000, 0.012, 0.0004)
    put("finmind", "NASDAQ", nasdaq)
    months = pd.date_range("2022-01-01", "2026-10-01", freq="MS")
    for fs in cfg.macro_series:
        if fs.id == "NASDAQ" or fs.id in NEWS_INDEXES:
            continue
        if fs.freq == "daily":
            values = walk(rng, n, 50, 0.005)
            if not fs.minus:   # 相減出來的序列（10 年減 2 年利差）不存；亂數照抽，後面的合成資料才和以前一樣
                put(fs.source, fs.id, values)
        else:
            put(fs.source, fs.id, [100 + 0.3 * i for i in range(len(months))], months)
    put("gpr", "GPRD", walk(rng, n, 120, 0.03))
    for sid in ("GPR", "GPRC_TWN", "GPRC_CHN", "GPRC_USA"):
        put("gpr", sid, walk(rng, len(months), 1.0, 0.05), months)

    # 標的：週報酬部分跟著那斯達克
    nret = np.r_[0, nasdaq[1:] / nasdaq[:-1] - 1]
    for i, t in enumerate(cfg.targets):
        px = 100 * np.cumprod(1 + (0.3 + 0.1 * i) * nret + rng.normal(0.0002, 0.012, n))
        store.upsert_prices(conn, [{"code": t.code, "date": ds(d), "close": round(float(v), 2), "source": "finmind"}
                                   for d, v in zip(days, px)])
    put("twse", "TAIEX", walk(rng, n, 17000, 0.01))
    put("twse", "TradeValue", rng.uniform(3e11, 5e11, n))
    put("finmind", "TRI:TAIEX", walk(rng, n, 30000, 0.01))
    put("finmind", "inst:Foreign_Investor:net", rng.normal(0, 1e10, n))
    put("finmind", "inst:Investment_Trust:net", rng.normal(0, 2e9, n))
    put("finmind", "margin:MarginPurchaseMoney:TodayBalance", walk(rng, n, 2.5e11, 0.004))

    # GDELT：最近 100 天，近 7 天熱度升高
    gd = pd.date_range(end=END, periods=100)
    for th in cfg.themes:
        put("gdelt", f"{th.key}:count", [300 if d >= gd[-7] else 100 for d in gd], gd)
        put("gdelt", f"{th.key}:norm", [1e5] * len(gd), gd)
        put("gdelt", f"{th.key}:tone", rng.normal(-1, 0.3, len(gd)), gd)
    store.upsert_articles(conn, [{"theme": cfg.themes[0].key, "url": "https://example.com/a", "title": "Synthetic headline",
                                  "seendate": "20261207T120000Z", "domain": "example.com", "language": "English",
                                  "sourcecountry": "", "fetched_at": "2026-12-08T00:00:00+00:00"}])

    store.upsert_pm_markets(conn, [{"market_id": "1001", "event_slug": "synthetic", "event_title": "Synthetic event",
                                    "question": "Will the synthetic event happen?", "end_date": "2026-12-31",
                                    "volume": 250000.0, "prob_yes": 0.40, "one_week_change": 0.10,
                                    "updated_at": "2026-12-09T00:00:00+00:00", "query": "taiwan", "active": 1}])
    store.upsert_series(conn, "polymarket", "1001", [("2026-12-02", 0.35), ("2026-12-09", 0.40)])

    codes = set(cfg.target_codes())
    store.upsert_revenue(conn, twse.parse_revenue(load_fixture("twse_t187ap05_L.json"), "twse"))
    store.upsert_revenue(conn, twse.parse_revenue(load_fixture("tpex_t187ap05_O.json"), "tpex"))
    store.upsert_valuation(conn, twse.parse_bwibbu(load_fixture("twse_bwibbu_all.json"), codes))
    store.upsert_valuation(conn, tpex.parse_peratio(load_fixture("tpex_peratio.json"), codes))
    store.upsert_events(conn, [{"code": "2330", "date": "2026-12-17", "kind": "cash_dividend",
                                "source": "twse_twt48u", "cash_amount": 5.0}])
    for src in ("macro", "gpr", "gdelt"):
        store.record_run(conn, src, "2026-12-08T00:00:00+00:00", "ok", 10)

    # 國發會景氣指標與聖嬰指數（月資料，日期是公布之後的月初）。用另一個亂數產生器：上面的合成資料維持原樣
    mrng = np.random.default_rng(13)
    mdays = pd.date_range("2019-01-01", "2026-12-01", freq="MS")
    for sid, start in (("score", 25.0), ("leading_cyc", 100.0), ("coincident_cyc", 100.0), ("export_orders", 50.0)):
        put("ndc", sid, start + np.cumsum(mrng.normal(0, 1.5, len(mdays))), mdays)
    put("noaa", "ONI", np.cumsum(mrng.normal(0, 0.3, len(mdays))), mdays)

    # 2026-12-13 加的新聞指數（政策不確定性、貿易政策、國家安全、選舉、傳染病）：也用另一個亂數產生器。
    # 月指數每個月要不一樣——上面那種每個序列都相同的直線，拿來當因子會完全共線、迴歸算不出來。
    wrng = np.random.default_rng(17)
    wmonths = pd.date_range("2019-01-01", "2026-11-01", freq="MS")   # 月指數記在當月 1 日，最新一期是上個月
    for fs in cfg.macro_series:
        if fs.id in NEWS_INDEXES:
            if fs.freq == "daily":
                put(fs.source, fs.id, 10 + np.abs(np.cumsum(wrng.normal(0, 0.5, n))))
            else:
                put(fs.source, fs.id, 100 + np.cumsum(wrng.normal(0, 3.0, len(wmonths))), wmonths)

    # 台灣新聞輿論：中央社標題、重大訊息、PTT 篇數都只提到固定追蹤的台積電（它不會進候選，候選名單不受影響）
    store.upsert_articles(conn, [{"theme": "cna", "url": "https://www.cna.com.tw/news/afe/202612080001.aspx",
                                  "title": "台積電擴充先進製程產能（測試標題）", "seendate": "20261208T010000Z",
                                  "domain": "cna.com.tw", "language": "Chinese", "sourcecountry": "Taiwan",
                                  "fetched_at": "2026-12-08T02:00:00+00:00", "category": "finance"},
                                 {"theme": "cna", "url": "https://www.cna.com.tw/news/aopl/202612080002.aspx",
                                  "title": "美國宣布新一輪關稅措施（測試標題）", "seendate": "20261207T230000Z",
                                  "domain": "cna.com.tw", "language": "Chinese", "sourcecountry": "Taiwan",
                                  "fetched_at": "2026-12-08T02:00:00+00:00", "category": "intworld"}])
    store.upsert_announcements(conn, [
        {"code": "2330", "ann_date": "2026-12-08", "ann_time": "173000", "subject": "代子公司公告取得機器設備（測試）",
         "name": "台積電", "market": "twse", "clause": "20", "fact_date": "2026-12-08", "body": "測試",
         "fetched_at": "2026-12-08T12:00:00+00:00"},
        {"code": "2330", "ann_date": "2026-12-08", "ann_time": "180000", "subject": "公告本公司115年11月份自結合併營收",
         "name": "台積電", "market": "twse", "clause": "51", "fact_date": "2026-12-08", "body": "例行",
         "fetched_at": "2026-12-08T12:00:00+00:00"}])
    store.upsert_series(conn, "ptt", "posts", [("2026-12-07", 300.0), ("2026-12-08", 320.0)])
    store.upsert_series(conn, "ptt", "mention:2330", [("2026-12-07", 12.0), ("2026-12-08", 15.0)])
    store.upsert_series(conn, "ptt", "bull:2330", [("2026-12-08", 1.0)])
    conn.commit()


def universe_codes() -> list[str]:
    return [f"3{i:03d}" for i in range(1, 25)]


SURGE_DAYS = 8   # populate_universe(surge=…)：成交金額放大的最後幾個交易日
SURGE_X = 10


def populate_universe(conn, cfg, disposed: str | None = None, surge: str | None = None) -> list[str]:
    """全市場篩選名單（populate 之後呼叫）：24 家合成公司，每個產業六家；2330、2317 也在名單裡（成交金額最大）。

    週報酬＝β × 那斯達克週報酬＋雜訊，β 從 −1.0（3001）線性到 +1.3（3024）：AI 看那斯達克往上時，代號越大的名次越前面。
    月營收年增率也隨代號增加。disposed：把這個代號設成處置中。
    surge：這個產業的前五家，最後 SURGE_DAYS 個交易日的成交金額放大 SURGE_X 倍（市場關注度用）。回傳合成公司的代號。"""
    rng = np.random.default_rng(11)
    days = pd.bdate_range(UNIVERSE_START, END)
    nq = pd.Series({r["date"]: r["value"] for r in conn.execute(
        "SELECT date, value FROM series_obs WHERE source='finmind' AND series_id='NASDAQ'").fetchall()})
    nq.index = pd.to_datetime(nq.index)
    nret = nq.pct_change().reindex(days).fillna(0.0).to_numpy()
    codes = universe_codes()
    revenue, prices = [], []
    for i, code in enumerate(codes):
        beta = -1.0 + 0.1 * i
        px = 50 * np.cumprod(1 + beta * nret + rng.normal(0.0002, 0.006, len(days)))
        value = 2e8 - i * 1e6  # 成交金額：排在 2330、2317 之後，代號越小越前面
        hot = surge is not None and INDUSTRIES[i % 4] == surge and i // 4 < 5
        prices += [{"code": code, "date": ds(d), "close": round(float(v), 2), "volume": 1e6,
                    "value": value * (SURGE_X if hot and k >= len(days) - SURGE_DAYS else 1)}
                   for k, (d, v) in enumerate(zip(days, px))]
        yoy = -20.0 + 4.0 * i
        revenue.append({"code": code, "ym": "2026-10", "market": "twse" if i % 2 == 0 else "tpex", "name": f"合成{i + 1:02d}",
                        "industry": INDUSTRIES[i % 4], "revenue": 100.0 + yoy, "last_year_revenue": 100.0, "mom": 1.0,
                        "yoy": yoy, "cum_revenue": 1000.0, "cum_last_year": 1000.0 / (1 + yoy / 100), "cum_yoy": yoy,
                        "note": "-", "published": "2026-11-10"})
    for code, value in (("2330", 9e9), ("2317", 5e9)):  # 固定追蹤的標的也在名單裡：照樣排名，但不列候選
        prices += [{"code": code, "date": ds(d), "close": 100.0, "volume": 1e7, "value": value} for d in days[-25:]]
    store.upsert_revenue(conn, revenue)
    store.upsert_universe_prices(conn, prices)
    st = universe.refresh(conn, cfg)
    assert st["members"] == len(codes) + 2
    conn.execute("UPDATE universe SET history_from=? WHERE member=1", (UNIVERSE_START,))  # 當作歷史已經向 FinMind 補過
    if disposed:
        store.upsert_disposals(conn, [{"code": disposed, "start_date": "2026-12-01", "end_date": "2026-12-31",
                                       "name": "處置中的股票", "measure": "每 20 分鐘撮合一次", "source": "twse"}])
    conn.commit()
    return codes


def global_output_for(prompt: dict) -> dict:
    """依第一次呼叫的事實包（FactPack.prompt_global）產生一份格式正確的輸出：看那斯達克往上、看好第一個產業。"""
    facts = [f["id"] for f in prompt["facts"]]
    first = {p: next(f for f in facts if f.startswith(p)) for p in "MNT"}
    industries = [i["industry"] for i in prompt["industries"]]
    out = {"headline": "測試標題", "global_summary": "摘要",
           "top_changes": [{"title": "變化", "detail": "說明", "taiwan_impact": "影響", "fact_ids": [first["N"], first["M"]]}],
           "scenarios": [{"name": n, "probability": p, "description": "", "triggers": [], "fact_ids": [first["T"]]}
                         for n, p in (("base", 0.5), ("bull", 0.3), ("bear", 0.2))],
           "transmission": [{"driver": "美股", "channel": "科技股評價", "affected_industries": industries[:1],
                             "direction": "positive", "confidence": "low", "fact_ids": [first["M"]]}],
           "data_gaps": ["全球資料缺口"]}
    if prompt["factors"]:
        out["factor_outlook"] = [
            {"factor": f["factor"], "direction": "up", "confidence": 0.8, "reason": "測試：看多", "fact_ids": [f["fact_id"]]}
            if f["factor"] == "nasdaq" else
            {"factor": f["factor"], "direction": "flat", "confidence": 0.2, "reason": "測試：看不出方向", "fact_ids": []}
            for f in prompt["factors"]]
    if industries:
        fid = next(i["fact_id"] for i in prompt["industries"] if i["industry"] == industries[0])
        out["industry_tilts"] = [{"industry": industries[0], "stance": "favor", "confidence": 0.5, "reason": "測試：看好",
                                  "fact_ids": [fid]}]
    if prompt.get("news_stocks"):
        s = prompt["news_stocks"][0]
        out["stock_news"] = [{"code": s["code"], "stance": "favor", "confidence": 0.5, "reason": "測試：新聞有利",
                              "fact_ids": s["fact_ids"][:1]}]
    if prompt.get("domains"):
        # 各面向的判讀（2026-12-13 起必填）：財經有明確影響（經由那斯達克與第一個產業，和上面兩張表一致），
        # 其他有事實的面向寫「沒有明確影響」，沒有事實的寫「沒有資料」
        has_nasdaq = any(f["factor"] == "nasdaq" for f in prompt["factors"])
        out["domain_reads"] = []
        for d in prompt["domains"]:
            if not d["fact_ids"]:
                out["domain_reads"].append({"domain": d["domain"], "read": "no_data", "observation": "", "path": "",
                                            "direction": "none", "confidence": 0, "industries": [], "factors": [],
                                            "fact_ids": []})
            elif d["domain"] == "finance" and (industries or has_nasdaq):
                out["domain_reads"].append({"domain": "finance", "read": "impact", "observation": "測試：財經面的變化",
                                            "path": "測試：經由美國科技股傳到台股", "direction": "positive",
                                            "confidence": 0.6, "industries": industries[:1],
                                            "factors": ["nasdaq"] if has_nasdaq else [], "fact_ids": d["fact_ids"][:1]})
            else:
                out["domain_reads"].append({"domain": d["domain"], "read": "no_clear_impact",
                                            "observation": f"測試：{d['label']}這一類看過了", "path": "測試：和台股的關聯不明確",
                                            "direction": "none", "confidence": 0.3, "industries": [], "factors": [],
                                            "fact_ids": d["fact_ids"][:1]})
    return out


def stocks_output_for(prompt: dict) -> dict:
    """依第二次呼叫的事實包（FactPack.prompt_stocks）產生一份格式正確的輸出：推薦名次最前面的幾檔候選。"""
    fallback = prompt["facts"][0]["id"]
    stocks = {s["code"]: s for s in prompt["stocks"]}
    cands, held, watch = prompt["candidates"], prompt["holdings"], prompt["watch"]
    picks = cands[:prompt["picks_wanted"]]
    glob = next(f["id"] for f in prompt["facts"] if f["id"][:1] in "MNHPTF")   # 全球或大盤的事實
    att = next((f["id"] for f in prompt["facts"] if f["id"].startswith("A")), None)

    def rel(code: str) -> list[str]:
        return (stocks[code].get("related_fact_ids") or [fallback])[:1]

    def tgt(code: str, p: float) -> dict:
        return {"code": code, "prob_up_4w": p, "thesis": f"測試論點 {code}",
                "global_link": {"direction": "positive", "point": f"測試：全球情勢對 {code} 有利", "fact_ids": [glob]},
                "attention_read": {"point": f"測試：{code} 的關注度", "fact_ids": [att] if att else []},
                "evidence": [{"point": "依據", "fact_ids": rel(code)}],
                "counter_evidence": [{"point": "反方", "fact_ids": [fallback]}],
                "invalidation": "測試失效條件", "watch_next": []}

    out: dict = {}
    if cands:
        out["picks"] = picks
        out["passed"] = [{"code": c, "prob_up_4w": 0.45, "reason": f"測試：沒有選 {c}"} for c in cands if c not in picks]
    out["targets"] = ([tgt(c, round(0.62 - 0.01 * i, 2)) for i, c in enumerate(picks)]
                      + [tgt(c, 0.6 if c == "2330" else 0.5) for c in held + watch])
    if held:
        def level(code: str, key: str) -> str:
            return key if key in (stocks[code].get("levels") or {}) else "none"
        out["holdings"] = [{"code": c, "action": "續抱", "add_level": level(c, "ma60"), "trim_level": level(c, "low_12w"),
                            "rationale": "測試理由", "fact_ids": rel(c)} for c in held]
        out["portfolio_note"] = "整體持股測試"
    out["sensitivity_notes"] = "測試：篩選說明"
    out["data_gaps"] = ["逐檔資料缺口"]
    return out


def result(output: dict, cost: float | None = 0.01, **kw) -> SynthesisResult:
    args = {"model": "m", "served_model": "m", "fallback_ran": False, "input_tokens": 10, "output_tokens": 5,
            "cost_usd": cost, "stop_reason": "end_turn"} | kw
    return SynthesisResult(output=output, **args)


def fake_ai(monkeypatch, stocks=None) -> None:
    """把兩次 AI 呼叫換成上面的假輸出。stocks：換掉第二次呼叫（例如讓它失敗）。"""
    import twanalyst.synthesize as synth_mod

    monkeypatch.setattr(synth_mod, "synthesize_global", lambda prompt, cfg_, client=None: result(global_output_for(prompt)))
    monkeypatch.setattr(synth_mod, "synthesize_stocks",
                        stocks or (lambda prompt, cfg_, client=None: result(stocks_output_for(prompt))))


def full_report(conn, cfg, as_of: date = AS_OF, with_screen: bool = True):
    """和 cli 的 report 流程相同的步驟（不寫檔、不存資料庫）：回傳（事實包, 合併後的 AI 輸出）。"""
    prep = screen.prepare(conn, cfg, as_of) if with_screen else None
    fp = factpack.build_global(conn, cfg, as_of, prep)
    view = global_output_for(fp.prompt_global())
    scr = None
    if prep is not None:
        skip = set(cfg.target_codes()) | {h.code for h in cfg.holdings}
        scr = screen.run(prep, cfg, screen.outlook_from(view), exclude=skip)
    targets, roles, warns = factpack.stock_targets(conn, cfg, scr)
    fp.warnings = sorted(set(fp.warnings) | set(warns))
    factpack.add_stocks(fp, conn, cfg, as_of, targets, roles, scr, prep, screen.outlook_from(view))
    out = combine(result(view), result(stocks_output_for(fp.prompt_stocks(view)))).output
    return fp, out


def legacy_output_for(prompt: dict) -> dict:
    """改成全市場篩選之前的輸出格式（沒有 picks，傳導路徑寫的是代號）：重畫舊報告時會遇到。"""
    facts = [f["id"] for f in prompt["facts"]]
    first = {p: next(f for f in facts if f.startswith(p)) for p in "MNTX"}
    targets = []
    for t in prompt["targets"]:
        rel = t["related_fact_ids"] or [first["M"]]
        targets.append({"code": t["code"], "prob_up_4w": 0.6 if t["code"] == "2330" else 0.5, "thesis": "測試",
                        "evidence": [{"point": "依據", "fact_ids": rel[:1]}],
                        "counter_evidence": [{"point": "反方", "fact_ids": [first["M"]]}],
                        "invalidation": "測試失效條件", "watch_next": []})
    return {"headline": "測試標題", "global_summary": "摘要",
            "top_changes": [{"title": "變化", "detail": "說明", "taiwan_impact": "影響", "fact_ids": [first["N"], first["M"]]}],
            "scenarios": [{"name": n, "probability": p, "description": "", "triggers": [], "fact_ids": [first["T"]]}
                          for n, p in (("base", 0.5), ("bull", 0.3), ("bear", 0.2))],
            "transmission": [{"driver": "美股", "channel": "科技股評價", "affected_codes": ["2330"], "direction": "positive",
                              "confidence": "low", "fact_ids": [first["X"]]}],
            "targets": targets, "sensitivity_notes": "", "data_gaps": []}


@pytest.fixture
def db(conn, cfg):
    populate(conn, cfg)
    return conn


def _argv(cfg, *rest):
    return ["--config-dir", str(cfg.config_dir), "--data-dir", str(cfg.data_dir),
            "--reports-dir", str(cfg.reports_dir), *rest]


def headings(md: str) -> list[str]:
    return [line[3:] for line in md.splitlines() if line.startswith("## ")]


def test_factpack_has_every_layer(db, cfg):
    fp = factpack.build(db, cfg, AS_OF)
    prefixes = {f.id[0] for f in fp.facts}
    assert set("MNHPTSDXEJ") <= prefixes, prefixes
    assert len(fp.ids()) == len(fp.facts)  # 編號不重複
    by_code = {t["code"]: t for t in fp.targets}
    assert set(by_code) == set(cfg.target_codes())
    for t in fp.targets:
        assert 0 < t["base_rate"] < 1 and t["base_rate_n"] >= 52
        assert t["last_date"] == END and t["role"] == "watch"
        assert set(t["related_fact_ids"]) <= fp.ids()
    assert any(f.text.startswith("[事件] 台積電(2330) 預計 2026-12-17 除息") for f in fp.facts)
    pm = next(f for f in fp.facts if f.id.startswith("P"))
    assert "+5.0 個百分點" in pm.text and "本機紀錄" in pm.text  # 用自己存的序列算週變化
    json.dumps(fp.to_prompt(), allow_nan=False)  # 送給 AI 的內容不可有 NaN
    fp2 = factpack.FactPack.from_json(fp.to_json())
    assert [(f.id, f.text, f.stage) for f in fp2.facts] == [(f.id, f.text, f.stage) for f in fp.facts]


def test_two_prompts_split_the_facts(db, cfg):
    populate_universe(db, cfg)
    prep = screen.prepare(db, cfg, AS_OF)
    fp = factpack.build_global(db, cfg, AS_OF, prep)
    assert fp.targets == [] and {f.stage for f in fp.facts} == {"global"}
    assert {f.id[0] for f in fp.facts} == set("MNHPTFIDJABR")  # A＝市場關注度、B＝重大訊息、R＝PTT 篇數

    # 第一次呼叫：全球事實，加上可以表態的因子與產業（篩選名單裡不到 3 檔的產業不能表態）
    first = fp.prompt_global()
    assert [f["factor"] for f in first["factors"]] == list(cfg.factors)
    assert {f["fact_id"] for f in first["factors"]} == {f.id for f in fp.facts if f.id.startswith("F")}
    assert [i["industry"] for i in first["industries"]] == sorted(INDUSTRIES)
    assert all(i["stocks_in_screen"] == 6 for i in first["industries"])
    assert {s["industry"] for s in fp.sections["industries"] if not s["tiltable"]} == {"半導體業", "其他電子業"}
    assert "targets" not in first and "stocks" not in first
    json.dumps(first, allow_nan=False)

    view = global_output_for(first)
    scr = screen.run(prep, cfg, screen.outlook_from(view), exclude=set(cfg.target_codes()))
    targets, roles, warns = factpack.stock_targets(db, cfg, scr)
    assert warns == [] and [t.code for t in targets] == scr["candidates"] + cfg.target_codes()
    n_global = len(fp.facts)
    factpack.add_stocks(fp, db, cfg, AS_OF, targets, roles, scr, prep, screen.outlook_from(view))
    assert len(fp.ids()) == len(fp.facts)  # 第二階段接著編號，不會和第一階段重複
    assert all(f.stage == "global" for f in fp.facts[:n_global]) and all(f.stage == "stock" for f in fp.facts[n_global:])

    # 第二次呼叫：逐檔事實、大盤、過往紀錄與市場關注度，加上第一次引用過的全球事實，
    # 以及逐檔資料列為相關的全球事實（例如所屬產業的營收）；其餘沒引用的全球事實不再送一次
    second = fp.prompt_stocks(view)
    sent = {f["id"] for f in second["facts"]}
    cited = factpack.cited_ids(view)
    assert cited and cited <= sent
    always = ("market", "journal", "attention")
    assert {f.id for f in fp.facts if f.stage == "stock" or f.cat in always} <= sent
    related = {fid for s in second["stocks"] for fid in s.get("related_fact_ids") or []}
    assert related and related <= sent and related <= fp.ids()  # stocks 裡寫到的編號都對得到內容
    unused = {f.id for f in fp.facts if f.stage == "global" and f.cat not in always} - cited - related
    assert unused and not unused & sent
    assert second["candidates"] == scr["candidates"] and second["watch"] == cfg.target_codes() and second["holdings"] == []
    assert second["picks_wanted"] == 10 and second["上一步的全球判斷"]["headline"] == "測試標題"
    assert second["screen"]["eligible"] == 26 and set(second["screen"]["weights"]) == set(screen.PARTS)
    stock = next(s for s in second["stocks"] if s["code"] == scr["candidates"][0])
    assert stock["role"] == "candidate" and stock["industry"] in INDUSTRIES and 0 < stock["base_rate"] < 1
    assert "ref_levels" not in stock and "betas" not in stock and "points" not in json.dumps(second)  # 只給報告用的不送
    json.dumps(second, allow_nan=False)
    # 每檔候選都有篩選名次（K）與因子敏感度的事實
    for code in scr["candidates"]:
        texts = [f.text for f in fp.facts if f.code == code and f.id.startswith("K")]
        assert any(t.startswith("[篩選]") and "全市場篩選第" in t for t in texts), code
        assert any(t.startswith("[因子敏感度]") for t in texts), code


def test_render_links_resolve(db, cfg):
    fp = factpack.build(db, cfg, AS_OF)
    dry = render(cfg, fp, None, None, None, dry_run=True)
    assert "dry-run" in dry and "## 曝險假設與歷史檢驗" in dry and "## AI 摘要" in dry
    assert "## 我的持股" in dry and "config/holdings.local.yaml" in dry  # 還沒設定持股時告訴使用者怎麼設定
    failed = render(cfg, fp, None, None, None, dry_run=False, error="找不到憑證")
    assert "**AI 彙整失敗：** 找不到憑證" in failed and "dry-run" not in failed

    # 沒有全市場篩選（例如把 universe.enabled 關掉）：沒有推薦名單，固定追蹤的標的照樣逐檔評估
    fp, out = full_report(db, cfg, with_screen=False)
    v = validate(out, fp)
    assert v.ok, v.errors
    assert v.valid_codes == set(cfg.target_codes()) and v.valid_passed == set()
    synth = SynthesisResult(output=out, model="m", served_model="m-served", fallback_ran=True, input_tokens=1000,
                            output_tokens=200, cost_usd=None, stop_reason="end_turn")
    md = render(cfg, fp, out, synth, v, dry_run=False)
    assert "這次沒有推薦名單：沒有開啟全市場篩選" in md and "## 逐檔說明" in md and "## 篩選過程" not in md
    assert "伺服器端備援模型" in md and "AI 輸出檢查未通過" not in md
    anchors = set(re.findall(r'<a id="fact-([A-Z]\d+)"></a>', md))
    assert anchors == fp.ids()
    assert set(re.findall(r"\(#fact-([A-Z]\d+)\)", md)) <= anchors  # 每個引用都連得到附錄
    assert set(re.findall(r'<a id="t-(\w+)"></a>', md)) == set(cfg.target_codes())  # 逐檔說明的錨點


def test_full_report_with_screen(db, cfg):
    populate_universe(db, cfg, disposed="3024")
    fp, out = full_report(db, cfg)
    scr = fp.sections["screen"]
    assert scr["ready"] and scr["used_outlook"]
    assert scr["funnel"] == {"companies": 26, "members": 26, "with_history": 26, "eligible": 26, "candidates": 20}
    # 固定追蹤的標的照樣排名但不列候選；處置中的股票（原本第 1 名）不列候選
    assert scr["excluded"] == ["2317", "2330"] and [d["code"] for d in scr["disposed"]] == ["3024"]
    assert not {"2330", "2317", "3024"} & set(scr["candidates"])
    assert out["picks"] == scr["candidates"][:10] and [p["code"] for p in out["passed"]] == scr["candidates"][10:]
    assert fp.sections["picks_wanted"] == 10

    v = validate(out, fp)
    assert v.ok, v.errors
    assert v.valid_codes == set(out["picks"]) | set(cfg.target_codes()) and v.valid_passed == set(scr["candidates"][10:])
    md = render(cfg, fp, out, None, v, dry_run=False)
    # 依據在前、結論在後（2026-12-11 起）：全球情勢 → 市場關注度 → 推薦 → 持股；2026-12-13 起全球情勢後面多「各面向的判讀」
    assert headings(md)[:13] == [
        "一句話總結", "全球情勢", "各面向的判讀", "本週主要變化", "情境", "全球 → 台股 傳導路徑", "因子展望、產業傾向與新聞輿論",
        "市場關注度（產業與題材）", PICKS_HEADING, "我的持股", "逐檔說明", "沒有推薦的候選", "篩選過程"]
    assert DUE == "2027-01-05"
    # 各面向的判讀：七類各一列；財經有明確影響、而且對得到產業傾向與因子展望（＝進了篩選分數）
    dom = md.split("## 各面向的判讀")[1].split("## 本週主要變化")[0]
    rows = [line for line in dom.splitlines() if line.startswith("| **")]
    assert [r.split("**")[1] for r in rows] == ["財經", "政治", "天災與氣候", "疫情", "輿論", "流行", "科學與技術"]
    tilt = out["industry_tilts"][0]["industry"]
    assert "| 有明確影響（有利，信心 0.60） | 測試：財經面的變化 | 測試：經由美國科技股傳到台股 |" in rows[0]
    assert f"| 產業傾向：{tilt}（看好）；因子展望：那斯達克（高於過去平均） | 〔[" in rows[0] and "筆事實） |" in rows[0]
    assert "| 沒有明確影響（信心 0.30） | 測試：政治這一類看過了 |" in rows[1] and "| — |" in rows[1]
    assert "有明確影響 1 類（其中 1 類進了篩選分數）" in dom and not any("各面向判讀" in w for w in v.warnings)
    # 推薦表：照 AI 的推薦順序，名稱連到逐檔說明
    table = md.split("## 本期推薦")[1].split("## 我的持股")[0]
    # 表格下面再講一次判斷期間，並說明不是只看這一週、下一期會重疊
    assert (f"- 判斷期間：機率是「從 {END} 收盤起算 4 週、到 {DUE}，還原報酬 > 0」的機率，不是只看這一週；期滿後自動驗證"
            in table and "下一期週報會重新評估、另出一份名單，兩期的判斷期間會重疊。" in table)
    ranked = re.findall(r"^\| (\d+) \| \[(\d{4}) [^\]]*\]\(#t-(\d{4})\) \|", table, re.M)
    assert [(int(r), c) for r, c, _ in ranked] == list(enumerate(out["picks"], 1)) and all(c == a for _, c, a in ranked)
    first = next(line for line in table.splitlines() if line.startswith("| 1 |"))
    assert "| 0.62 |" in first and "| 偏多 |" in first and "第 2 名" in first  # 機率、標籤、篩選名次
    # 每檔的兩項依據：表格裡是方向加摘要，逐檔說明與持股段落是全文加引用的事實
    assert "| 全球情勢的影響 | 市場關注度 |" in table and f"| 有利：測試：全球情勢對 {out['picks'][0]} 有利 |" in first
    assert f"| 測試：{out['picks'][0]} 的關注度 |" in first and "核心看法" not in table
    detail = md.split("## 逐檔說明")[1].split("## 沒有推薦的候選")[0]
    assert f"**全球情勢的影響（有利）：** 測試：全球情勢對 {out['picks'][0]} 有利 〔[" in detail
    assert f"**市場關注度：** 測試：{out['picks'][0]} 的關注度 〔[A" in detail  # 持股段落的兩項依據見 test_attention
    assert "沒有任何一檔的機率達到偏多的門檻" not in table
    anchors = set(re.findall(r'<a id="t-(\w+)"></a>', md))
    assert anchors == set(out["picks"]) | set(cfg.target_codes())
    assert set(re.findall(r"\(#t-(\w+)\)", md)) <= anchors
    assert set(re.findall(r"\(#fact-([A-Z]\d+)\)", md)) <= fp.ids()
    # 沒推薦的候選各有一句理由；篩選過程說明漏斗、代入的情境與處置股
    passed = md.split("## 沒有推薦的候選")[1].split("## 篩選過程")[0]
    assert all(f"測試：沒有選 {c}" in passed for c in scr["candidates"][10:])
    process = md.split("## 篩選過程")[1].split("## AI 對篩選")[0]
    assert "有成交資料的上市櫃公司 26 家 → 成交金額前 26 檔" in process and "候選 20 檔 → AI 推薦 10 檔" in process
    assert "那斯達克週報酬 +0.80" in process and "丁產業 +0.50" in process
    assert "因為是處置股而沒有列入候選：3024 合成24（第 1 名，處置到 2026-12-31）" in process
    assert "| 1 | 3024 合成24 |" in process and "處置股，不列候選 |" in process and "已在持股或固定追蹤 |" in process
    assert "## AI 對篩選與歷史檢驗的說明" in md and "- 全球資料缺口" in md and "- 逐檔資料缺口" in md  # 兩次的缺口接在一起
    # 逐檔資料表多了「身分」
    rows = md.split("## 逐檔資料")[1].split("## 產業月營收")[0]
    nxt = scr["candidates"][10]   # 第 11 名：候選但沒有推薦
    assert f"| {out['picks'][0]} 合成23 | 推薦 |" in rows and f"| {nxt} 合成{nxt[2:]} | 候選 |" in rows
    assert "| 2330 台積電 | 固定追蹤 |" in rows

    # 沒有任何一檔達到偏多門檻時要講清楚：排名只是相對順序
    low = json.loads(json.dumps(out))
    for t in low["targets"]:
        t["prob_up_4w"] = 0.5
    assert "沒有任何一檔的機率達到偏多的門檻（0.55）" in render(cfg, fp, low, None, None, dry_run=False)


def test_report_without_ai_lists_screened_candidates(db, cfg):
    populate_universe(db, cfg)
    prep = screen.prepare(db, cfg, AS_OF)
    fp = factpack.build_global(db, cfg, AS_OF, prep)
    scr = screen.run(prep, cfg, None, exclude=set(cfg.target_codes()))
    assert not scr["used_outlook"] and set(scr["weights"]) == {"momentum", "revenue"}  # 沒有 AI 判斷：只剩動能與營收
    w = cfg.s("screen", "weights")
    assert scr["weights"]["momentum"] == pytest.approx(w["momentum"] / (w["momentum"] + w["revenue"]))
    targets, roles, _ = factpack.stock_targets(db, cfg, scr)
    factpack.add_stocks(fp, db, cfg, AS_OF, targets, roles, scr, prep, None)

    dry = render(cfg, fp, None, None, None, dry_run=True)
    assert headings(dry)[:5] == ["AI 摘要", "市場關注度（產業與題材）", "本週候選（程式篩選，共 20 檔，未經 AI 評估）", "我的持股",
                                 "篩選過程"]
    assert "這是程式算分數排出來的名單，不是推薦" in dry and "## 逐檔說明" not in dry
    assert "這次沒有用到「總經契合」：沒有 AI 的因子展望" in dry
    assert "| 總經契合 |" not in dry.split("## 本週候選")[1].split("## 我的持股")[0]

    # 第一次呼叫成功、第二次失敗：全球情勢照常列出，候選標明沒有經過逐檔評估
    view = global_output_for(fp.prompt_global())
    v = validate(view, fp)
    assert v.ok, v.errors
    part = render(cfg, fp, view, result(view), v, dry_run=False, error="第二步（逐檔評估）失敗：逾時")
    assert "**AI 彙整只完成一部分：** 第二步（逐檔評估）失敗：逾時" in part
    assert headings(part)[:10] == ["一句話總結", "全球情勢", "各面向的判讀", "本週主要變化", "情境", "全球 → 台股 傳導路徑",
                                   "因子展望、產業傾向與新聞輿論", "市場關注度（產業與題材）",
                                   "本週候選（程式篩選，共 20 檔，未經 AI 評估）", "我的持股"]
    assert "## 因子展望、產業傾向與新聞輿論" in part and "## 逐檔說明" not in part and "## 本期推薦" not in part


def test_picks_heading_states_the_judging_period():
    """「本週推薦」被看成只看這一週（使用者 2026-12-13：「是 12/12～12/18？」）：標題寫明從哪一天收盤起算、到哪一天。"""
    from twanalyst.report import judge_span

    fp = SimpleNamespace(horizon_weeks=4, targets=[{"code": "1101", "last_date": "2026-12-11"},
                                                    {"code": "1102", "last_date": "2026-12-11"},
                                                    {"code": "6108", "last_date": "2026-12-09"}, {"code": "9999"}])
    # 起算日取最多檔共用的最後收盤日；期滿日＝起算日加 4 週；最後收盤日不同的另外列出來
    assert judge_span(fp, ["1101", "1102", "6108", "9999"]) == ("2026-12-11", "2027-01-08", [("6108", "2026-12-09")])
    assert judge_span(fp, ["1101", "1102"]) == ("2026-12-11", "2027-01-08", [])
    assert judge_span(fp, ["9999"]) == (None, None, []) and judge_span(fp, []) == (None, None, [])


def test_old_reports_keep_their_layout(db, cfg):
    fp = factpack.build(db, cfg, AS_OF)
    for t in fp.targets:  # 舊的事實包沒有身分
        t.pop("role")
    fp.sections.pop("domains")  # 也沒有面向清單（2026-12-13 才有）：舊報告不檢查「各面向的判讀」，也不出現那一段
    out = legacy_output_for(fp.to_prompt())
    v = validate(out, fp)
    assert v.ok, v.errors
    md = render(cfg, fp, out, None, v, dry_run=False)
    assert headings(md)[:6] == ["一句話總結", "全球情勢", "本週主要變化", "情境", "全球 → 台股 傳導路徑",
                                "標的判斷（4 週後還原報酬 > 0 的機率）"]
    assert "## 觀察標的資料" in md and "| 2330 台積電 |" in md
    assert "## 本期推薦" not in md and "## 我的持股" not in md and "## 逐檔資料" not in md and "身分" not in md


def test_score_and_track_record(conn):
    days = pd.bdate_range("2026-10-01", "2026-12-04")
    store.upsert_prices(conn, [{"code": "2330", "date": ds(d), "close": 110.0 if d >= pd.Timestamp("2026-12-01") else 100.0,
                                "source": "finmind"} for d in days])
    conn.execute("INSERT INTO reports(id, as_of, dry_run) VALUES (1, '2026-11-07', 0)")
    preds = [{"code": "2330", "prob_up": 0.7, "base_rate": 0.6, "start_date": "2026-11-06"},  # 期滿 12/04：上漲 10%
             {"code": "2317", "prob_up": 0.5, "base_rate": None, "start_date": None}]       # 沒有價格：不記錄
    assert journal.record_predictions(conn, 1, preds, 4) == 1
    conn.execute("INSERT INTO reports(id, as_of, dry_run) VALUES (2, '2026-11-28', 0)")
    journal.record_predictions(conn, 2, [{"code": "2330", "prob_up": 0.5, "base_rate": 0.6, "start_date": "2026-11-27"}], 4)

    scored = journal.score_pending(conn)
    assert [(s["report_id"], s["up"]) for s in scored] == [(1, 1)]
    assert scored[0]["return"] == pytest.approx(0.10)
    assert scored[0]["brier"] == pytest.approx(0.09) and scored[0]["base_brier"] == pytest.approx(0.16)
    tr = journal.track_record(conn, (0.45, 0.55))
    o = tr["overall"]
    assert o["n"] == 1 and o["calls"] == 1 and o["hits"] == 1 and tr["pending"] == 1
    assert o["skill"] == pytest.approx(1 - 0.09 / 0.16) and o["avg_return"] == pytest.approx(0.10)
    assert tr["by_role"] == {}  # 舊資料沒有身分
    assert journal.score_pending(conn) == []  # 已驗證的不會重算；未到期的維持待驗證
    assert journal.recent_scored(conn)[0]["as_of"] == "2026-11-07"


def test_picks_are_compared_with_passed_candidates(conn, cfg):
    days = pd.bdate_range("2026-10-01", "2026-12-04")

    def closes(code, later):
        return [{"code": code, "date": ds(d), "close": later if d >= pd.Timestamp("2026-12-01") else 100.0} for d in days]

    store.upsert_prices(conn, [r | {"source": "finmind"} for r in closes("1111", 110.0) + closes("2222", 95.0)])
    store.upsert_universe_prices(conn, closes("3333", 120.0))  # 沒推薦的候選只有全市場的收盤價，一樣可以驗證
    conn.execute("INSERT INTO reports(id, as_of, dry_run) VALUES (1, '2026-11-07', 0)")
    preds = [{"code": "1111", "prob_up": 0.7, "base_rate": 0.6, "start_date": "2026-11-06", "role": "pick"},
             {"code": "2222", "prob_up": 0.6, "base_rate": 0.5, "start_date": "2026-11-06", "role": "holding"},
             {"code": "3333", "prob_up": 0.4, "base_rate": None, "start_date": "2026-11-06", "role": "passed"}]
    assert journal.record_predictions(conn, 1, preds, 4) == 3
    # 還沒驗證的推薦與持股要繼續追蹤（收完整的股價與除權息）；沒推薦的候選不追蹤，省下 FinMind 請求
    tracked = universe.tracked_codes(conn, cfg)
    assert {"1111", "2222"} <= tracked and "3333" not in tracked

    assert {s["code"]: s["up"] for s in journal.score_pending(conn)} == {"1111": 1, "2222": 0, "3333": 1}
    tr = journal.track_record(conn, (0.45, 0.55))
    # 整體分數只算有逐檔評估的（推薦、持股、固定追蹤）；沒推薦的候選另外列，用來和推薦的比較
    assert tr["overall"]["n"] == 2 and set(tr["by_code"]) == {"1111", "2222"}
    assert set(tr["by_role"]) == {"pick", "holding", "passed"}
    assert tr["by_role"]["pick"]["avg_return"] == pytest.approx(0.10)
    assert tr["by_role"]["passed"]["avg_return"] == pytest.approx(0.20) and tr["by_role"]["passed"]["up_rate"] == 1.0
    assert "3333" not in universe.tracked_codes(conn, cfg) and "1111" not in universe.tracked_codes(conn, cfg)

    fp = factpack.build_global(conn, cfg, AS_OF)
    fact = next(f.text for f in fp.facts if "推薦與沒推薦的比較" in f.text)
    assert "推薦的 1 筆：實際上漲比例 1.00、平均 4 週還原報酬 +10.0%" in fact
    assert "候選但沒推薦的 1 筆：實際上漲比例 1.00、平均 4 週還原報酬 +20.0%" in fact
    md = render(cfg, fp, None, None, None, dry_run=True)
    track = md.split("## 過往判斷驗證")[1].split("## 資料狀態")[0]
    assert "- 已驗證 2 筆" in track
    assert re.findall(r"^\| (\S+) \| (\d) \|", track, re.M) == [("推薦", "1"), ("候選但沒推薦", "1"), ("持股", "1")]
    assert "「候選但沒推薦」不計入上面的整體分數" in track


def test_cli_report_paths(cfg, monkeypatch):
    c = store.connect(cfg.database)
    populate(c, cfg)
    c.close()
    monkeypatch.setattr(cli, "taipei_today", lambda: AS_OF)

    assert cli.main(_argv(cfg, "report", "--dry-run")) == 0
    assert [p.name for p in cfg.reports_dir.glob("*-dryrun.md")] == ["2026-12-09-dryrun.md"]

    # 沒有設定模型：回傳 2，但資料段落仍存檔
    assert cli.main(_argv(cfg, "report")) == 2
    failed = list(cfg.reports_dir.glob("*-ai-failed.md"))
    assert len(failed) == 1 and "TWANALYST_MODEL" in failed[0].read_text(encoding="utf-8")

    # 假的 AI：檢查判斷會被記錄
    fake_ai(monkeypatch)
    assert cli.main(_argv(cfg, "report")) == 0
    c = store.connect(cfg.database)
    rows = c.execute("SELECT dry_run, output_json IS NOT NULL AS has_out FROM reports ORDER BY id").fetchall()
    assert [(r["dry_run"], r["has_out"]) for r in rows] == [(1, 0), (0, 0), (0, 1)]
    preds = c.execute("SELECT code, prob_up, start_date, role FROM predictions").fetchall()
    assert len(preds) == len(cfg.targets) and all(p["start_date"] == END and p["role"] == "watch" for p in preds)
    assert {p["code"]: p["prob_up"] for p in preds}["2330"] == 0.6
    out = json.loads(c.execute("SELECT output_json FROM reports WHERE id=3").fetchone()["output_json"])
    assert out["picks"] == [] and out["data_gaps"] == ["全球資料缺口", "逐檔資料缺口"]  # 兩次呼叫的輸出併成一份
    cost = c.execute("SELECT input_tokens, output_tokens, cost_usd FROM reports WHERE id=3").fetchone()
    assert (cost["input_tokens"], cost["output_tokens"]) == (20, 10) and cost["cost_usd"] == pytest.approx(0.02)
    # 下一份報告會把這份當成「上一份報告」
    fp = factpack.build(c, cfg, AS_OF)
    assert fp.previous and fp.previous["report_id"] == 3 and fp.previous["picks"] == []
    assert any("上一份報告" in f.text for f in fp.facts)
    c.close()
    assert cli.main(_argv(cfg, "status")) == 0
