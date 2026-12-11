"""全市場篩選（screen.py）：分數怎麼算、哪些股票進得了候選。全部用合成資料，不連網。

合成的篩選名單（test_journal_e2e.populate_universe）：24 家公司的週報酬＝β × 那斯達克週報酬＋雜訊，
β 從 −1.0（3001）線性到 +1.3（3024），月營收年增率也隨代號增加；另外有 2330、2317。
"""

import json
import math
from datetime import date

import numpy as np
import pytest

from conftest import with_local
from test_journal_e2e import AS_OF, INDUSTRIES, populate, populate_universe, universe_codes
from twanalyst import screen, universe
from twanalyst.prices import PriceSeries

UP = screen.Outlook(factors={"nasdaq": 0.8})


@pytest.fixture
def prep(conn, cfg):
    populate(conn, cfg)
    populate_universe(conn, cfg)
    return screen.prepare(conn, cfg, AS_OF)


def design(x: np.ndarray) -> np.ndarray:
    return np.column_stack([np.ones(len(x)), x])


def by_code(scr: dict) -> dict[str, dict]:
    return {r["code"]: r for r in scr["rows"]}


def share(cfg, *parts: str) -> dict[str, float]:
    """只有這幾項有值時，設定的權重等比例放大後的結果。"""
    w = {**screen.DEFAULT_WEIGHTS, **(cfg.s("screen", "weights", default={}) or {})}
    total = sum(w[p] for p in parts)
    return {p: w[p] / total for p in parts}


# ---------- 小工具 ----------

def test_last_friday():
    assert screen.last_friday(date(2026, 12, 4)) == date(2026, 12, 4)    # 週五當天
    assert screen.last_friday(date(2026, 12, 5)) == date(2026, 12, 4)    # 週六
    assert screen.last_friday(date(2026, 12, 9)) == date(2026, 12, 4)    # 週三
    assert screen.last_friday(date(2026, 12, 10)) == date(2026, 12, 4)   # 週四：這一週還沒結束
    assert screen.last_friday(date(2026, 12, 11)) == date(2026, 12, 11)


def test_zscores():
    z = screen.zscores([1.0, 2.0, 3.0, 4.0, 5.0, None, float("nan")])
    # 兩端先截到第 1、99 百分位（1.04、4.96）再標準化
    sd = math.sqrt((2 * 1.96 ** 2 + 2) / 4)
    assert z[:5] == pytest.approx([-1.96 / sd, -1 / sd, 0, 1 / sd, 1.96 / sd])
    assert z[5:] == [None, None]
    assert screen.zscores([1.0, 2.0, 3.0, 4.0, None]) == [None] * 5     # 有效的不到 5 個
    assert screen.zscores([2.0] * 6) == [None] * 6                       # 沒有差異
    # 單一極端值不會把其他人的分數壓扁：它和第二大的同分
    z = screen.zscores([float(i) for i in range(100)] + [1e6])
    assert z[-1] == z[-2] and 1.6 < z[-1] < 1.8
    # 分數限制在 ±3
    z = screen.zscores([0.0] * 970 + [1.0] * 30)
    assert z[-1] == screen.Z_CLIP and -0.2 < z[0] < 0


def test_revenue_growth():
    as_of = date(2026, 12, 9)
    assert screen.revenue_growth(None, as_of) == (None, None, None)
    assert screen.revenue_growth({"yoy": 10.0, "cum_yoy": 5.0}, as_of) == (None, None, None)  # 沒有年月
    assert screen.revenue_growth({"ym": "2026-10", "yoy": 30.0, "cum_yoy": 10.0}, as_of) == (20.0, 30.0, 10.0)
    # 分數用的成長率各自截到 −50%～+100%；表格顯示的維持原值
    assert screen.revenue_growth({"ym": "2026-10", "yoy": 500.0, "cum_yoy": -80.0}, as_of) == (25.0, 500.0, -80.0)
    assert screen.revenue_growth({"ym": "2026-10", "yoy": None, "cum_yoy": 12.0}, as_of) == (12.0, None, 12.0)
    assert screen.revenue_growth({"ym": "2026-10", "yoy": None, "cum_yoy": None}, as_of) == (None, None, None)
    # 超過 110 天沒更新的不用：2026-12-09 往回 110 天是 2026-08-21
    assert screen.revenue_growth({"ym": "2026-08", "yoy": 30.0, "cum_yoy": 10.0}, as_of)[0] == 20.0
    assert screen.revenue_growth({"ym": "2026-07", "yoy": 30.0, "cum_yoy": 10.0}, as_of) == (None, None, None)


def test_outlook_from():
    assert screen.outlook_from(None) is None and screen.outlook_from({}) is None
    o = screen.outlook_from({
        "factor_outlook": [{"factor": "nasdaq", "direction": "up", "confidence": 0.8},
                           {"factor": "vix", "direction": "down", "confidence": 0.5},
                           {"factor": "oil", "direction": "flat", "confidence": 0.9},
                           {"factor": "us10y", "direction": "sideways", "confidence": 0.9},   # 不認得的方向
                           {"factor": "epu", "direction": "up", "confidence": 7},             # 信心超過 1
                           {"factor": "gprd", "direction": "up", "confidence": -1},
                           {"factor": "margin", "direction": "up", "confidence": "很高"}],
        "industry_tilts": [{"industry": "甲產業", "stance": "favor", "confidence": 0.5},
                           {"industry": "乙產業", "stance": "avoid", "confidence": 1},
                           {"industry": "丙產業", "stance": "neutral", "confidence": 1}]})
    assert o.factors == {"nasdaq": 0.8, "vix": -0.5, "oil": 0.0, "us10y": 0.0, "epu": 1.0, "gprd": 0.0, "margin": 0.0}
    assert o.industries == {"甲產業": 0.5, "乙產業": -1.0, "丙產業": 0.0}
    # 只有全球情勢、沒有因子展望的輸出：算有判斷，但沒有東西可以代入
    empty = screen.outlook_from({"headline": "x"})
    assert empty is not None and empty.factors == {} and empty.industries == {}


# ---------- 迴歸 ----------

def test_regress_single_factor_matches_the_closed_form():
    rng = np.random.default_rng(3)
    n = 120
    x = rng.normal(0, 1, n)
    y = 0.002 + 0.02 * x + rng.normal(0, 0.03, n)
    fit = screen.regress(y, design(x), ["f"], np.array([1.0]))
    # 單一因子時可以直接用相關係數寫出答案
    r = float(np.corrcoef(x, y)[0, 1])
    beta = r * y.std(ddof=1) / x.std(ddof=1)
    t = r * math.sqrt((n - 2) / (1 - r * r))
    assert fit["n"] == n and fit["r2"] == pytest.approx(r * r)
    assert fit["betas"]["f"] == pytest.approx([beta, t])
    # 情境＝這個因子高一個標準差：預估就是係數本身；估得不準的往 0 收縮
    assert fit["macro_ret"] == pytest.approx(beta) and fit["macro_t"] == pytest.approx(t)
    assert fit["shrunk"] == pytest.approx(beta * t * t / (1 + t * t)) and abs(fit["shrunk"]) < abs(beta)
    half = screen.regress(y, design(x), ["f"], np.array([0.5]))
    assert half["macro_ret"] == pytest.approx(beta / 2) and half["macro_t"] == pytest.approx(t)
    down = screen.regress(y, design(x), ["f"], np.array([-1.0]))
    assert down["shrunk"] == pytest.approx(-fit["shrunk"])


def test_regress_two_factors_and_a_scenario():
    rng = np.random.default_rng(4)
    x = rng.normal(0, 1, (200, 2))
    y = 0.001 + 0.02 * x[:, 0] - 0.01 * x[:, 1] + rng.normal(0, 0.01, 200)
    fit = screen.regress(y, design(x), ["a", "b"], np.array([1.0, -1.0]))
    (ba, ta), (bb, tb) = fit["betas"]["a"], fit["betas"]["b"]
    assert ba == pytest.approx(0.02, abs=0.003) and bb == pytest.approx(-0.01, abs=0.003)  # 標準誤約 0.0007
    assert ta > 10 and tb < -5
    assert fit["macro_ret"] == pytest.approx(ba - bb)
    # 情境的預估與 t 值，等於把因子換個寫法（a、a+b）之後 a 的係數與 t 值
    alt = screen.regress(y, design(np.column_stack([x[:, 0], x[:, 0] + x[:, 1]])), ["d", "s"], None)
    assert alt["betas"]["d"] == pytest.approx([fit["macro_ret"], fit["macro_t"]])
    assert fit["r2"] == pytest.approx(alt["r2"])


def test_regress_edge_cases():
    rng = np.random.default_rng(5)
    x = rng.normal(0, 1, (60, 2))
    y = 0.01 * x[:, 0] + rng.normal(0, 0.02, 60)
    a = design(x)
    for scen in (None, np.zeros(2)):  # 沒有情境：只有係數
        fit = screen.regress(y, a, ["a", "b"], scen)
        assert set(fit["betas"]) == {"a", "b"}
        assert fit["macro_ret"] is None and fit["macro_t"] is None and fit["shrunk"] is None
    missing = y.copy()
    missing[:7] = np.nan
    assert screen.regress(missing, a, ["a", "b"], None)["n"] == 53  # 缺的週不算
    few = np.full(60, np.nan)
    few[:12] = y[:12]
    assert screen.regress(few, a, ["a", "b"], None) is None         # 自由度 12 − 2 − 1 = 9，不估
    few[12] = y[12]
    assert screen.regress(few, a, ["a", "b"], None)["n"] == 13
    collinear = design(np.column_stack([x[:, 0], 2 * x[:, 0]]))
    assert screen.regress(y, collinear, ["a", "b"], None) is None   # 因子完全共線
    # 極端的週報酬先截到 ±30%
    wild, clipped = y.copy(), y.copy()
    wild[0], wild[1] = 2.0, -0.9
    clipped[0], clipped[1] = 0.3, -0.3
    assert screen.regress(wild, a, ["a", "b"], None)["betas"] == screen.regress(clipped, a, ["a", "b"], None)["betas"]


def test_top_betas(cfg):
    row = {"betas": {"nasdaq": [0.03, 5.0], "vix": [-0.01, -6.0], "oil": [0.001, 1.9], "zzz": [0.02, 2.5],
                     "usd_twd": [0.1, None]}}
    top = screen.top_betas(row, cfg)
    assert [(b["factor"], b["t"]) for b in top] == [("vix", -6.0), ("nasdaq", 5.0), ("zzz", 2.5)]  # |t| ≥ 2，由大到小
    assert top[0]["label"] == cfg.factors["vix"].label and top[0]["effect"] == -0.01
    assert top[2]["label"] == "zzz"  # 設定裡已經沒有的因子：用代號
    assert [b["factor"] for b in screen.top_betas(row, cfg, n=1)] == ["vix"]
    assert screen.top_betas({}, cfg) == [] and screen.top_betas({"betas": None}, cfg) == []


# ---------- 準備資料 ----------

def test_empty_database_is_not_ready(conn, cfg):
    prep = screen.prepare(conn, cfg, AS_OF)
    assert not prep.ready and prep.market_last is None and prep.cutoff is None
    assert prep.dropped == [f"{f.label}（歷史不到 52 週）" for f in cfg.factors.values()]
    assert screen.industry_table(prep) == []
    scr = screen.run(prep, cfg, UP)
    assert not scr["ready"] and scr["reason"].startswith("全市場的歷史股價還沒補好：請先執行 twanalyst collect")
    assert scr["candidates"] == [] and scr["rows"] == [] and scr["detail"] == {}
    assert scr["funnel"] == {"companies": 0, "members": 0, "with_history": 0}
    json.dumps(scr, allow_nan=False)


def test_prepare(prep, cfg):
    assert prep.ready and prep.dropped == []
    assert prep.market_last == date(2026, 12, 8) and prep.cutoff == date(2026, 12, 4)
    # 週報酬只到最後一個完整的週；因子取最近 156 週並標準化
    assert prep.weekly.index[-1].date() == date(2026, 12, 4) and prep.weekly.shape[1] == 26
    assert list(prep.factors.columns) == list(cfg.factors) and len(prep.factors) == 156
    assert prep.factors.index[-1].date() == date(2026, 12, 4)
    assert prep.factors.mean().abs().max() < 1e-9
    assert prep.factors.std(ddof=1).to_numpy() == pytest.approx(np.ones(len(cfg.factors)))
    assert [s["key"] for s in prep.factor_stats] == list(cfg.factors)
    for s in prep.factor_stats:
        f = cfg.factors[s["key"]]
        assert (s["label"], s["short"], s["transform"]) == (f.label, f.short, f.transform)
        assert s["weeks"] == 156 and s["last_week"] == "2026-12-04" and s["sd"] > 0
        assert s["z_last"] == pytest.approx((s["last"] - s["mean"]) / s["sd"])
        assert s["z_4w"] == pytest.approx((s["avg_4w"] - s["mean"]) / s["sd"])
    assert prep.counts["members"] == 26 and len(prep.series) == 26
    assert prep.revenue["3001"]["yoy"] == -20.0 and prep.disposals == {}


def test_prepare_drops_factors_it_cannot_use(conn, cfg):
    populate(conn, cfg)
    populate_universe(conn, cfg)
    conn.execute("DELETE FROM series_obs WHERE source='gpr' AND series_id='GPRD' AND date < '2026-06-01'")
    conn.execute("UPDATE series_obs SET value=20 WHERE source='fred' AND series_id='VIXCLS'")
    conn.commit()
    prep = screen.prepare(conn, cfg, AS_OF)
    assert prep.dropped == [f"{cfg.factors['gprd'].label}（歷史不到 52 週）", f"{cfg.factors['vix'].label}（期間內沒有變化）"]
    keys = [k for k in cfg.factors if k not in ("gprd", "vix")]
    assert list(prep.factors.columns) == keys and [s["key"] for s in prep.factor_stats] == keys
    scr = screen.run(prep, cfg, screen.Outlook(factors={"nasdaq": 0.8, "vix": -1.0}))
    assert scr["dropped_factors"] == prep.dropped
    assert [s["factor"] for s in scr["scenario"]] == ["nasdaq"]  # 用不了的因子不會代入情境
    assert set(scr["detail"][scr["candidates"][0]]["betas"]) == set(keys)


# ---------- 算分數、挑候選 ----------

def test_run_scores_follow_the_outlook(prep, cfg):
    scr = screen.run(prep, cfg, UP)
    assert scr["ready"] and scr["used_outlook"] and "reason" not in scr
    assert scr["as_of"] == "2026-12-09" and scr["market_last"] == "2026-12-08" and scr["last_week"] == "2026-12-04"
    assert scr["funnel"] == {"companies": 26, "members": 26, "with_history": 26, "eligible": 26, "candidates": 20}
    assert scr["scenario"] == [{"factor": "nasdaq", "label": cfg.factors["nasdaq"].label, "move": 0.8}]
    assert scr["tilts"] == {} and scr["dropped_factors"] == []
    # 沒有產業傾向與新聞輿論：那兩項的權重依比例分給其他三項
    assert scr["weights"] == pytest.approx(share(cfg, "macro", "momentum", "revenue"))
    assert scr["settings"] == {"candidates": 20, "max_per_industry": 5, "min_weeks": 52}

    rows = scr["rows"]
    assert len(rows) == 26 and [r["rank"] for r in rows] == list(range(1, 27))
    assert [r["score"] for r in rows] == sorted((r["score"] for r in rows), reverse=True)
    for r in rows:
        assert r["score"] == pytest.approx(sum(w * (r["parts"][p] or 0.0) for p, w in scr["weights"].items()))
        assert r["parts"]["industry"] is None and r["n_weeks"] == 156 and "betas" not in r
    # 看那斯達克往上：β 越大（代號越大）總經契合分數越高
    macro = [by_code(scr)[c]["parts"]["macro"] for c in universe_codes()]
    assert macro[0] < -1.5 and macro[-1] > 1.5
    assert np.corrcoef(np.arange(24), macro)[0, 1] > 0.99
    assert scr["candidates"][:4] == ["3024", "3023", "3022", "3021"] and rows[0]["code"] == "3024"
    top = scr["detail"]["3024"]
    beta, t = top["betas"]["nasdaq"]
    sd = next(s["sd"] for s in scr["factors"] if s["key"] == "nasdaq")
    assert beta == pytest.approx(1.3 * sd, rel=0.1) and t > 20  # 合成資料的真實 β 是 1.3
    assert top["macro_ret"] == pytest.approx(0.8 * beta) and top["macro_t"] == pytest.approx(t)
    assert 0.8 < top["r2"] < 1
    # 那斯達克最顯著（合成的月資料因子是亂數，偶爾也會有 |t| ≥ 2 的，排在後面）
    assert screen.top_betas(top, cfg)[0]["factor"] == "nasdaq"
    assert set(scr["detail"]) == set(scr["candidates"])
    json.dumps(scr, allow_nan=False)

    # 看那斯達克往下：總經契合分數正負相反，動能與營收不變
    down = screen.run(prep, cfg, screen.Outlook(factors={"nasdaq": -0.8}))
    up_rows, down_rows = by_code(scr), by_code(down)
    for c in up_rows:
        assert down_rows[c]["parts"]["macro"] == pytest.approx(-up_rows[c]["parts"]["macro"])
        assert down_rows[c]["parts"]["momentum"] == up_rows[c]["parts"]["momentum"]
        assert down_rows[c]["parts"]["revenue"] == up_rows[c]["parts"]["revenue"]
    assert max(down["rows"], key=lambda r: r["parts"]["macro"])["code"] == "3001"


def test_run_industry_tilts(prep, cfg):
    scr = screen.run(prep, cfg, screen.Outlook(industries={"甲產業": 1.0, "乙產業": -0.5, "丙產業": 0.0}))
    assert scr["weights"] == pytest.approx(share(cfg, "industry", "momentum", "revenue"))
    assert scr["scenario"] == [] and scr["tilts"] == {"甲產業": 1.0, "乙產業": -0.5}
    want = {"甲產業": 1.0, "乙產業": -0.5}
    for r in scr["rows"]:
        assert r["parts"]["industry"] == want.get(r["industry"], 0.0)  # 沒表態的產業是 0
        assert r["parts"]["macro"] is None and r["macro_ret"] is None
        assert r["score"] == pytest.approx(sum(w * (r["parts"][p] or 0.0) for p, w in scr["weights"].items()))


def test_run_stock_news(prep, cfg):
    scr = screen.run(prep, cfg, screen.Outlook(stocks={"3001": 1.0, "3002": -0.5, "9999": 1.0}))
    assert scr["weights"] == pytest.approx(share(cfg, "news", "momentum", "revenue"))
    assert scr["news"] == {"3001": 1.0, "3002": -0.5, "9999": 1.0} and scr["news_scale"] == screen.NEWS_SCALE
    rows = by_code(scr)
    assert rows["3001"]["parts"]["news"] == pytest.approx(3.0) and rows["3002"]["parts"]["news"] == pytest.approx(-1.5)
    assert all(r["parts"]["news"] == 0.0 for c, r in rows.items() if c not in ("3001", "3002"))  # 沒表態的是 0
    for r in scr["rows"]:
        assert r["score"] == pytest.approx(sum(w * (r["parts"][p] or 0.0) for p, w in scr["weights"].items()))
    # 3001 的動能與營收最差（合成資料），新聞輿論把它往前推
    base = by_code(screen.run(prep, cfg, None))
    assert rows["3001"]["rank"] < base["3001"]["rank"] and rows["3002"]["rank"] >= base["3002"]["rank"]
    # 表態全部是 0：這一項不計
    flat = screen.run(prep, cfg, screen.Outlook(stocks={"3001": 0.0}))
    assert "news" not in flat["weights"] and flat["news"] == {}
    scaled = screen.run(prep, with_local(cfg, "settings", "screen: {news_scale: 1.5}\n"), screen.Outlook(stocks={"3001": 1.0}))
    assert by_code(scaled)["3001"]["parts"]["news"] == pytest.approx(1.5)


def test_outlook_stock_news_must_cite_its_facts():
    view = {"stock_news": [{"code": "3001", "stance": "favor", "confidence": 0.6, "fact_ids": ["H3"]},
                           {"code": "3002", "stance": "avoid", "confidence": 1, "fact_ids": ["M1"]},     # 沒引用相關事實
                           {"code": "3001", "stance": "avoid", "confidence": 1, "fact_ids": ["H3"]},     # 重複：只算第一筆
                           {"code": "3003", "stance": "maybe", "confidence": 1, "fact_ids": ["B2"]}]}
    o = screen.outlook_from(view, {"3001": ["H3", "R1"], "3002": ["B1"], "3003": ["B2"]})
    assert o.stocks == {"3001": 0.6, "3003": 0.0}
    assert screen.outlook_from(view).stocks == {"3001": 0.6, "3002": -1.0, "3003": 0.0}   # 沒給對照表：不檢查引用


def test_run_weights(prep, cfg):
    half = share(cfg, "momentum", "revenue")
    # 沒有 AI 判斷、或判斷裡沒有任何方向：只剩動能與營收
    none = screen.run(prep, cfg, None)
    assert none["weights"] == pytest.approx(half) and not none["used_outlook"] and none["scenario"] == []
    flat = screen.run(prep, cfg, screen.Outlook(factors={"nasdaq": 0.0}, industries={"甲產業": 0.0}))
    assert flat["weights"] == pytest.approx(half) and flat["used_outlook"] and flat["tilts"] == {}
    assert [r["code"] for r in flat["rows"]] == [r["code"] for r in none["rows"]]
    assert all(r["betas"] and r["macro_ret"] is None for r in none["detail"].values())  # 因子敏感度照算，只是沒有情境
    # 設定裡把權重設成 0 的項目不算
    off = screen.run(prep, with_local(cfg, "settings", "screen: {weights: {macro: 0, industry: 0, news: 0}}\n"), UP)
    assert off["weights"] == pytest.approx(half)
    assert [r["code"] for r in off["rows"]] == [r["code"] for r in none["rows"]]
    assert off["rows"][0]["parts"]["macro"] is not None  # 分數照樣列出來，只是不計入總分
    only = screen.run(prep, with_local(cfg, "settings", "screen: {weights: {momentum: 0, revenue: 0}}\n"), UP)
    assert only["weights"] == pytest.approx({"macro": 1.0})
    assert all(r["score"] == pytest.approx(r["parts"]["macro"]) for r in only["rows"])


def test_run_candidate_limits(prep, cfg):
    # 同一個產業最多兩檔：四個合成產業各兩檔，加上 2330、2317（各自一個產業）
    capped = screen.run(prep, with_local(cfg, "settings", "screen: {max_per_industry: 2}\n"), UP)
    rows = by_code(capped)
    per = {}
    for c in capped["candidates"]:
        per[rows[c]["industry"]] = per.get(rows[c]["industry"], 0) + 1
    assert len(capped["candidates"]) == 10 and set(per) == set(INDUSTRIES) | {"半導體業", "其他電子業"}
    assert all(per[i] == 2 for i in INDUSTRIES) and capped["funnel"]["candidates"] == 10
    assert capped["settings"]["max_per_industry"] == 2
    # 每個產業取的是名次最前面的兩檔
    for ind in INDUSTRIES:
        best = [r["code"] for r in capped["rows"] if r["industry"] == ind][:2]
        assert [c for c in capped["candidates"] if rows[c]["industry"] == ind] == best

    five = screen.run(prep, with_local(cfg, "settings", "screen: {candidates: 5}\n"), UP)
    assert five["candidates"] == [r["code"] for r in five["rows"][:5]] and five["settings"]["candidates"] == 5
    assert list(five["detail"]) == five["candidates"]


def test_run_excludes_holdings_and_disposed_stocks(conn, cfg):
    populate(conn, cfg)
    populate_universe(conn, cfg, disposed="3023")
    prep = screen.prepare(conn, cfg, AS_OF)
    assert set(prep.disposals) == {"3023"}
    scr = screen.run(prep, cfg, UP, exclude={"3024", "2330", "9999"})
    # 持股與固定追蹤的：照樣算分數與名次，但不佔候選名額（本來就會逐檔評估）
    assert scr["excluded"] == ["2330", "3024"] and not {"3024", "2330", "3023"} & set(scr["candidates"])
    assert scr["detail"]["3024"]["rank"] == 1 and scr["detail"]["3024"]["betas"]
    assert set(scr["detail"]) == set(scr["candidates"]) | {"3024", "2330"}
    assert [r["rank"] for r in scr["detail"].values()] == sorted(r["rank"] for r in scr["detail"].values())
    # 處置中的股票：不列候選，但在排名表裡看得到
    assert scr["disposed"] == [{"code": "3023", "name": "合成23", "rank": 2, "start_date": "2026-12-01",
                                "end_date": "2026-12-31", "measure": "每 20 分鐘撮合一次"}]
    assert "3023" not in scr["detail"] and by_code(scr)["3023"]["rank"] == 2
    assert len(scr["candidates"]) == 20 and scr["funnel"]["candidates"] == 20  # 名額由後面的遞補
    assert scr["candidates"][0] == "3022"


def test_run_skips_stocks_without_usable_history(conn, cfg):
    populate(conn, cfg)
    populate_universe(conn, cfg)
    conn.execute("DELETE FROM universe_prices WHERE code='3005' AND date > '2026-11-27'")  # 停止交易超過 7 天
    conn.execute("DELETE FROM universe_prices WHERE code='3006' AND date < '2026-03-02'")  # 股價不到 52 週
    conn.execute("UPDATE universe SET history_from=NULL WHERE code='3007'")                # 歷史還沒補
    conn.execute("DELETE FROM revenue WHERE code='3010'")                                  # 沒有月營收
    conn.execute("UPDATE revenue SET ym='2026-07' WHERE code='3011'")                      # 月營收太舊
    conn.commit()
    prep = screen.prepare(conn, cfg, AS_OF)
    scr = screen.run(prep, cfg, UP)
    assert scr["funnel"]["with_history"] == 25 and scr["funnel"]["eligible"] == 23
    rows = by_code(scr)
    assert not {"3005", "3006", "3007"} & set(rows) and not {"3005", "3006", "3007"} & set(scr["candidates"])
    # 缺月營收的照樣參與：那一項當成平均（0），其他項目照算
    for code in ("3010", "3011"):
        r = rows[code]
        assert r["parts"]["revenue"] is None and r["rev_yoy"] is None and r["parts"]["macro"] is not None
        assert r["score"] == pytest.approx(sum(w * (r["parts"][p] or 0.0) for p, w in scr["weights"].items()))
    assert rows["3012"]["parts"]["revenue"] is not None and rows["3012"]["rev_yoy"] == 24.0


def test_run_reports_when_nothing_passes(prep, cfg):
    strict = with_local(cfg, "settings", "screen: {min_weeks: 400}\n")
    scr = screen.run(prep, strict, UP)
    assert not scr["ready"] and scr["reason"] == "沒有股票通過門檻（至少 400 週股價、最近 7 天內有成交）"
    assert scr["funnel"]["eligible"] == 0 and scr["candidates"] == [] and scr["rows"] == []
    json.dumps(scr, allow_nan=False)


# ---------- 產業概況、名單外的標的 ----------

def test_industry_table(prep):
    table = screen.industry_table(prep)
    assert [(r["industry"], r["n"]) for r in table] == [("丁產業", 6), ("丙產業", 6), ("乙產業", 6), ("甲產業", 6),
                                                        ("其他電子業", 1), ("半導體業", 1)]  # 檔數多的在前
    # 產業的營收年增＝這個月營收加總 ÷ 去年同月加總 − 1（合成資料的年增率是 −20、−16、…、+72）
    assert [r["rev_yoy"] for r in table[:4]] == pytest.approx([0.32, 0.28, 0.24, 0.20])
    for r in table[:4]:
        assert r["rev_n"] == 6 and 0 <= r["up_4w"] <= 1
        assert math.isfinite(r["ret_4w"]) and math.isfinite(r["ret_12w"])
    assert screen.tiltable(table) == ["丁產業", "丙產業", "乙產業", "甲產業"]  # 不到 3 檔的產業不能表態


def test_fit_one_for_a_stock_outside_the_universe(prep, conn, cfg):
    series = universe.series_bulk(conn, ["0050", "9999"])
    fit = screen.fit_one(prep, series["0050"], UP)
    assert fit["n"] == 156 and set(fit["betas"]) == set(cfg.factors) and 0 < fit["r2"] < 1
    assert fit["macro_ret"] == pytest.approx(0.8 * fit["betas"]["nasdaq"][0])
    assert fit["shrunk"] == pytest.approx(fit["macro_ret"] * fit["macro_t"] ** 2 / (1 + fit["macro_t"] ** 2))
    plain = screen.fit_one(prep, series["0050"])
    assert plain["betas"] == fit["betas"] and plain["macro_ret"] is None
    assert isinstance(series["9999"], PriceSeries) and series["9999"].empty
    assert screen.fit_one(prep, series["9999"], UP) is None  # 沒有股價
