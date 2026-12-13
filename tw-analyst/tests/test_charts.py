"""網頁版週報：走勢序列、十一張圖表、Markdown → HTML，以及 report／render 指令產生的 .html。全部離線。"""

import json
import re
from html.parser import HTMLParser

import pytest

from conftest import FakeFinMind, with_local
from test_journal_e2e import (AS_OF, END, PICKS_HEADING, _argv, fake_ai, full_report, legacy_output_for, populate,
                              populate_universe)
from twanalyst import attention, charts, cli, factpack, store, webpage
from twanalyst.factpack import Fact, FactPack
from twanalyst.prices import price_series
from twanalyst.report import md, render

# 圖在頁面裡出現的順序（有全市場篩選、有持股、有產業或題材的成交明顯偏高、AI 彙整成功時十一張都有）
# 依據在前、結論在後（2026-12-11 起）：情境（全球情勢）→ AI 的方向判斷 → 市場關注度 → 推薦 → 持股
# 因子展望、產業傾向、個股新聞輿論三張是 2026-12-12 加的（使用者：「像這一類可以做成圖表？？」）
FIGURES = ["chart-scenarios", "chart-outlook", "chart-tilts", "chart-news", "chart-attention", "chart-attrend",
           "chart-picks", "chart-holdings", "chart-calls", "chart-screen", "chart-exposure", "chart-macro", "chart-market",
           "chart-targets"]
DATA_FIGURES = FIGURES[10:]  # 只要有收集到的資料就畫得出來的四張
LEGACY_FIGURES = ["chart-scenarios", "chart-calls", *DATA_FIGURES]  # 改成全市場篩選之前的報告
SURGE = "丁產業"  # 這個產業的成交在最後幾天放大：兩張市場關注度的圖都畫得出來
HOLDINGS = 'holdings:\n  - {code: "2330", shares: 1000, cost: 90.0}\n  - {code: "3024", shares: 2000, cost: 80.0}\n'


class Page(HTMLParser):
    """把產生的頁面解析一次：收集標籤、屬性與 <figure> 的 id。"""

    def __init__(self, text: str):
        super().__init__()
        self.tags: list[str] = []
        self.attrs: list[tuple[str, str, str]] = []
        self.feed(text)

    def handle_starttag(self, tag, attrs):
        self.tags.append(tag)
        self.attrs += [(tag, k, v or "") for k, v in attrs]

    def values(self, name: str) -> list[str]:
        return [v for _, k, v in self.attrs if k == name]

    @property
    def figures(self) -> list[str]:
        return [v for tag, k, v in self.attrs if tag == "figure" and k == "id"]


@pytest.fixture
def db(conn, cfg):
    populate(conn, cfg)
    return conn


def small_fp(**sections) -> FactPack:
    targets = [{"code": "2330", "name": "台積電", "base_rate": 0.5}, {"code": "2317", "name": "鴻海", "base_rate": None},
               {"code": "6488", "name": "環球晶", "base_rate": 0.7}]
    return FactPack(as_of="2026-12-10", generated_at="2026-12-10T00:00:00+00:00", horizon_weeks=4, benchmark="0050",
                    facts=[Fact("M1", "macro", "事實")], targets=targets, sections=sections, source_status=[], warnings=[])


def test_nice_ticks():
    assert charts.nice_ticks(84000, 115700, 3) == [90000, 100000, 110000]
    assert charts.nice_ticks(-3300, 900, 3) == [-3000, -2000, -1000, 0]
    assert charts.nice_ticks(5, 5) == [5]  # 沒有範圍時不會除以零
    assert [charts.tick_text(v) for v in (90000, -2000.0, 0.25)] == ["90,000", "-2,000", "0.2"]


def test_chart_series_matches_table_and_is_not_sent_to_ai(db, cfg):
    fp = factpack.build(db, cfg, AS_OF)
    ch = fp.sections["charts"]
    assert ch["market"]["index"]["key"] == "taiex_tri" and ch["market"]["flow"]["unit"] == "億元"
    assert ch["market"]["index"]["points"][-1][0] == END and len(ch["market"]["index"]["points"]) > 55
    rows = {t["code"]: t for t in fp.sections["targets"]}
    assert set(ch["targets"]) == set(cfg.target_codes())
    for code, d in ch["targets"].items():
        assert d["full"] and d["points"][0][1] == 100.0 and d["points"][-1][0] == END
        # 圖的終點就是表格的 12 週還原報酬
        assert d["points"][-1][1] / 100 - 1 == pytest.approx(rows[code]["ret_12w"], abs=1e-5)

    # 序列只給網頁版畫圖：不在交給 AI 的內容裡，但會跟著事實包存進資料庫
    prompt = fp.to_prompt()
    assert "sections" not in prompt and "charts" not in prompt
    assert '"points"' not in json.dumps(prompt, ensure_ascii=False)
    assert all("points" not in t for t in prompt["targets"])
    assert FactPack.from_json(fp.to_json()).sections["charts"] == ch


def test_chart_series_cut_reproduces_an_old_report(db, cfg):
    fp = factpack.build(db, cfg, AS_OF)
    old = json.loads(json.dumps(fp.sections["charts"]))
    # 之後又收集到新的一天
    store.upsert_prices(db, [{"code": t.code, "date": "2026-12-09", "close": 123.0, "source": "finmind"} for t in cfg.targets])
    store.upsert_series(db, "finmind", "TRI:TAIEX", [("2026-12-09", 31000.0)])
    store.upsert_series(db, "finmind", "inst:Foreign_Investor:net", [("2026-12-09", 5e9)])
    db.commit()
    series = {t.code: price_series(db, t.code) for t in cfg.targets}
    now = factpack.chart_series(db, series)
    assert now["market"]["index"]["points"][-1] == ["2026-12-09", 31000.0] and now != old
    assert factpack.chart_series(db, series, factpack.chart_cuts(fp)) == old
    # 當時沒有的序列不畫
    cuts = {k: v for k, v in factpack.chart_cuts(fp).items() if k not in ("taiex_tri", "taiex", "2330")}
    part = factpack.chart_series(db, series, cuts)
    assert "index" not in part["market"] and "flow" in part["market"] and "2330" not in part["targets"]


def test_short_data_window_is_labelled_from_its_first_day(conn, cfg):
    # 只有 5 天的價格：畫得出來，但不是完整的 12 週
    store.upsert_prices(conn, [{"code": "2330", "date": f"2026-12-0{d}", "close": 100.0 + d, "source": "twse"}
                               for d in (1, 2, 3, 4, 7)])
    conn.commit()
    ch = factpack.chart_series(conn, {"2330": price_series(conn, "2330")})
    d = ch["targets"]["2330"]
    assert not d["full"] and d["points"][0] == ["2026-12-01", 100.0] and len(d["points"]) == 5
    assert ch["market"] == {}
    fp = small_fp(targets=[{"code": "2330", "name": "台積電", "ret_12w": None}], charts=ch)
    fig = charts.targets(fp)
    assert "自 12-01 <b>+5.9%</b>" in fig and "12 週 <b>" not in fig
    assert charts.market(fp) == ""  # 沒有大盤序列就不畫


def test_scenarios_bar():
    out = {"scenarios": [{"name": "base", "probability": 0.5}, {"name": "bull", "probability": 0.45},
                         {"name": "bear", "probability": 0.05}]}
    fig = charts.scenarios(out)
    # 由悲觀到樂觀排列，寬度照機率；太窄的區塊不印數字，但提示與無障礙名稱都有
    order = re.findall(r'class="seg-part (\w+)" style="flex-grow:([\d.]+)"', fig)
    assert order == [("down", "5.00"), ("mid", "50.00"), ("up", "45.00")]
    assert re.findall(r"<span>(\d+%)</span>", fig) == ["50%", "45%"]
    assert 'data-tip="悲觀情境 5%"' in fig and 'aria-label="悲觀情境 5%、基本情境 50%、樂觀情境 45%"' in fig
    assert charts.scenarios(None) == "" and charts.scenarios({"scenarios": []}) == ""
    assert charts.scenarios({"scenarios": [{"name": "base", "probability": None}]}) == ""


def test_calls_dumbbell_positions_and_labels():
    fp = small_fp()
    out = {"targets": [{"code": "2317", "prob_up_4w": 0.5}, {"code": "2330", "prob_up_4w": 0.62},
                       {"code": "6488", "prob_up_4w": 0.44}, {"code": "9999", "prob_up_4w": 0.9},
                       {"code": "2317", "prob_up_4w": None}]}
    fig = charts.calls(out, fp, (0.45, 0.55))
    rows = re.findall(r'<div class="db-row" data-tip="([^"]*)">.*?</div></div>', fig, re.S)
    # 依 AI 機率由高到低；不在觀察清單的代號（9999）與沒有機率的列不畫
    assert [r[:4] for r in rows] == ["2330", "2317", "6488"]
    assert "偏多" in rows[0] and "基準率 50%，相差 +12 個百分點" in rows[0]
    assert "中性" in rows[1] and "還算不出基準率" in rows[1]
    assert "偏空" in rows[2] and "相差 -26 個百分點" in rows[2]
    # 橫軸 20%–80%：0.62 在 70%，基準率 0.5 在 50%，中間用線連起來
    assert '<i class="db-dot up" style="left:70.00%">' in fig and '<i class="db-base" style="left:50.00%">' in fig
    assert '<i class="db-link" style="left:50.00%;width:20.00%">' in fig
    assert '<i class="db-dot flat" style="left:50.00%">' in fig and '<i class="db-dot down" style="left:40.00%">' in fig
    assert fig.count('class="db-base"') == 2 + 1  # 兩檔有基準率，加上圖例
    assert '<i class="db-band" style="left:41.67%;width:16.67%">' in fig

    # 有數值超出 20%–80% 時，橫軸改成 0%–100%
    wide = charts.calls({"targets": [{"code": "2330", "prob_up_4w": 0.9}]}, fp, (0.45, 0.55))
    assert '<i class="db-dot up" style="left:90.00%">' in wide and ">100%</span>" in wide
    assert charts.calls(None, fp, (0.45, 0.55)) == "" and charts.calls({"targets": []}, fp, (0.45, 0.55)) == ""

    # 推薦名單：照給的順序排（不是照機率）、標出名次、圖的代號不同；不在 codes 裡的不畫
    picks = charts.calls(out, fp, (0.45, 0.55), codes=["6488", "2330", "9999"], name="picks", ranked=True, title="推薦的 2 檔")
    assert 'id="chart-picks"' in picks and "<b>推薦的 2 檔</b>" in picks
    assert re.findall(r'<span class="rk">(\d+)</span><b>(\w+)</b>', picks) == [("1", "6488"), ("2", "2330")]
    assert re.findall(r'data-tip="(第 \d 名)', picks) == ["第 1 名", "第 2 名"] and "2317" not in picks
    rest = charts.calls(out, fp, (0.45, 0.55), codes=["2317"])
    assert 'id="chart-calls"' in rest and '<span class="rk">' not in rest and "2330" not in rest
    assert charts.calls(out, fp, (0.45, 0.55), codes=[]) == ""


def test_holdings_chart_places_price_cost_and_levels():
    def held(code, name, last, cost, levels, **pos):
        if last is None:
            return {"code": code, "name": name, "role": "holding", "cost": cost}
        return {"code": code, "name": name, "role": "holding", "cost": cost, "levels": levels,
                "position": {"last_close": last, "value": last * 100, "pnl_pct": last / cost - 1, **pos}}

    rows = [held("2330", "台積電", 100.0, 80.0, {"ma20": 95.0, "low_52w": 60.0, "high_52w": 110.0, "cost": 80.0}, weight=0.25),
            held("2317", "鴻海", 150.0, 200.0, {"low_12w": 140.0, "high_12w": 190.0, "cost": 200.0}, weight=0.75),
            held("6488", "環球晶", None, 50.0, {}),  # 沒有價格：不畫
            {"code": "0050", "name": "元大台灣50", "role": "watch"}]
    fp = small_fp(targets=rows)
    out = {"holdings": [{"code": "2330", "action": "加碼", "add_level": "ma20", "trim_level": "low_52w"},
                        {"code": "2317", "action": "減碼", "add_level": "none", "trim_level": "不存在的價位"}]}
    fig = charts.holdings(fp, out)
    tips = Page(fig).values("data-tip")
    # 市值大的在前；每一列用自己的價格範圍當橫軸（最低到最高，兩邊各留 6%）
    assert [t[:4] for t in tips] == ["2317", "2330"]
    assert tips[1] == ("2330 台積電：現價 100.00，成本 80.00（+25.0%）\n占全部持股市值 25.0%\n近 52 週收盤價範圍 60.00 ～ 110.00\n"
                       "加碼參考：20 日均線 95.00（距現價 -5.0%）\n減碼／停損參考：近 52 週最低收盤 60.00（距現價 -40.0%）")
    assert "近 12 週收盤價範圍 140.00 ～ 190.00" in tips[0] and "參考：" not in tips[0]  # AI 選 none 或不存在的代號：不畫
    tsmc = fig.split('data-tip="2330')[1]
    # 2330 的橫軸：60 − 3 到 110 + 3，共 56 元寬 → 60 在 5.36%、80 在 41.07%、95 在 67.86%、100 在 76.79%
    assert '<i class="db-band" style="left:5.36%;width:89.29%"></i>' in tsmc
    assert '<i class="db-base" style="left:41.07%"></i>' in tsmc and '<i class="lv add" style="left:67.86%"></i>' in tsmc
    assert '<i class="lv trim" style="left:5.36%"></i>' in tsmc and '<i class="db-dot up" style="left:76.79%"></i>' in tsmc
    assert "<b>+25.0%</b> 加碼" in tsmc and '<i class="db-dot down"' in fig.split('data-tip="2330')[0]
    assert "AI 選的加碼參考價位" in fig and "AI 選的減碼／停損參考價位" in fig

    assert "<b>持股：現價相對於成本與參考價位</b>" in fig and "右邊是未實現損益（只算價差）" in fig
    assert "你的成本" in fig and "沒有填買進成本" not in fig

    # 沒有 AI 輸出：只畫現價、成本與範圍
    plain = charts.holdings(fp, None)
    assert '<i class="lv ' not in plain and "AI 選的" not in plain and plain.count('class="db-row"') == 2
    assert charts.holdings(small_fp(), None) == "" and charts.holdings(small_fp(targets=rows[2:]), out) == ""

    # 買進成本是選填的。只有一檔沒填：那一列沒有成本的記號，現價用中性色，右邊的損益留空
    def uncosted(row):
        return {**row, "cost": None, "levels": {k: v for k, v in row["levels"].items() if k != "cost"},
                "position": {**row["position"], "pnl_pct": None}}

    mixed = charts.holdings(small_fp(targets=[rows[0], uncosted(rows[1])]), out)
    foxconn, tsmc = mixed.split('data-tip="2317')[1].split('data-tip="2330')
    assert foxconn.startswith(" 鴻海：現價 150.00，沒有填買進成本\n占全部持股市值 75.0%\n")
    assert 'class="db-base"' not in foxconn.split("</div></div>")[0] and "<b>—</b> 減碼" in foxconn
    # 鴻海的橫軸少了成本 200：140 − 3 到 190 + 3，共 56 元寬 → 現價 150 在 23.21%
    assert '<i class="db-dot flat" style="left:23.21%"></i>' in foxconn
    assert '<i class="db-base" style="left:41.07%"></i>' in tsmc and "<b>+25.0%</b> 加碼" in tsmc
    assert "現價（沒有填買進成本）" in mixed and "你的成本" in mixed and "右邊是未實現損益（只算價差）" in mixed

    # 全部都沒填：右邊改列占比，標題、說明與圖例都不提成本
    bare = charts.holdings(small_fp(targets=[uncosted(rows[0]), uncosted(rows[1])]), None)
    assert "<b>持股：現價相對於參考價位</b>" in bare and "右邊是占全部持股市值的比例" in bare
    assert "沒有填買進成本，所以沒有成本的記號，也沒有損益。" in bare
    assert 'class="db-base"' not in bare and "你的成本" not in bare and "獲利" not in bare and "虧損" not in bare
    assert re.findall(r'<div class="db-val"><b>([^<]+)</b>', bare) == ["75.0%", "25.0%"]
    assert bare.count('<i class="db-dot flat"') == 3  # 兩列各一個，加上圖例的「現價」


def test_screen_matrix_cells():
    def row(name, score, **parts):
        return {"name": name, "score": score, "parts": parts}

    scr = {"candidates": ["1101", "1102", "1103", "9999"], "weights": {"macro": 0.5, "momentum": 0.3, "industry": 0.2},
           "detail": {"1101": row("甲", 1.6, macro=2.4, industry=1.0, momentum=-0.3, revenue=1.0),
                      "1102": row("乙", 0.2, macro=0.5, industry=0.0, momentum=None, revenue=None),
                      "1103": row("丙", -1.1, macro=-1.0, industry=-0.5, momentum=-2.0, revenue=3.0),
                      "2330": row("不在候選裡", 9.9, macro=3.0, industry=1.0, momentum=3.0)}}
    fp = small_fp(screen=scr)
    fig = charts.screen_matrix(fp, {"picks": ["1103", "1101"]})
    # 欄：這次有用到的項目，照固定順序（沒用到的營收成長不列），標出權重
    assert re.findall(r"<th>([^<]+)<br>(\d+%)</th>", fig) == [("總經契合", "50%"), ("產業傾向", "20%"), ("12週動能", "30%")]
    body = re.findall(r"<tr><th scope=\"row\"><b>(\w+)</b>.*?</tr>", fig, re.S)
    assert body == ["1101", "1102", "1103"]  # 候選的順序；沒有明細的 9999 與不是候選的 2330 不列
    cells = {c: re.findall(r'<td(?: class="([^"]*)")?[^>]*>(?:<b>)?([^<]*)', r)
             for c, r in zip(body, re.findall(r"<tr><th scope=\"row\">.*?</tr>", fig, re.S))}
    # 深淺：|z| 不到 0.5 不上色，0.5–1、1–2、2 以上三級（分界值算在較深的一級）
    assert cells["1101"] == [("up3", "+2.40"), ("up2", "+1.00"), ("ns", "-0.30"), ("", "+1.60"), ("", "第 2 名")]
    assert cells["1102"] == [("up1", "+0.50"), ("ns", "+0.00"), ("ns", "—"), ("", "+0.20"), ("ns", "—")]
    assert cells["1103"] == [("down2", "-1.00"), ("down1", "-0.50"), ("down3", "-2.00"), ("", "-1.10"), ("", "第 1 名")]
    tips = Page(fig).values("data-tip")
    assert "1101 甲 × 總經契合：+2.40（全市場內的 z 分數），權重 50%" in tips
    assert "1101 甲 × 產業傾向：+1.00（−1 到 +1），權重 20%" in tips and "1102 乙 × 12週動能：沒有資料，當作平均（0）" in tips
    # 沒有 AI 的推薦名單時沒有「推薦」那一欄
    plain = charts.screen_matrix(fp, None)
    assert "<th>推薦</th>" not in plain and "第 1 名" not in plain and "<th>總分</th>" in plain
    assert charts.screen_matrix(small_fp(), None) == ""
    assert charts.screen_matrix(small_fp(screen={**scr, "candidates": []}), None) == ""
    assert charts.screen_matrix(small_fp(screen={**scr, "weights": {}}), None) == ""


def sens(code, factor, sign, effect, t, verdict, n=156):
    return {"id": "X1", "code": code, "factor": factor, "factor_label": f"{factor} 的完整名稱", "sign": sign,
            "mechanism": "", "n": n, "beta": None if effect is None else 1.0, "t": t, "corr": 0.1, "verdict": verdict,
            "effect_1sd": effect}


def test_exposure_matrix_cells(cfg):
    fp = small_fp(sensitivity=[
        sens("2330", "nasdaq", 1, 0.025, 3.0, "支持"), sens("2330", "vix", -1, -0.005, -2.5, "支持"),
        sens("2330", "us10y", -1, 0.015, 2.1, "與假設相反"), sens("2317", "nasdaq", 1, 0.03, 1.9, "方向一致但不顯著"),
        sens("2317", "vix", -1, None, None, "資料不足", n=7), sens("6488", "nasdaq", 1, 0.02, 4.0, "支持"),
        sens("6488", "made_up", 0, -0.011, -2.0, "資料顯示負向（顯著）")])
    fig = charts.exposure(fp, cfg)
    # 欄：假設最多的因子在前；設定檔有短名稱的用短名稱，沒有的用完整名稱
    assert re.findall(r"<th title=\"[^\"]*\">([^<]*)</th>", fig) == ["那斯達克", "VIX", "美債10年", "made_up 的完整名稱"]
    cells = dict(zip(["2330", "2317", "6488"], re.findall(r"<tr><th scope=\"row\">.*?</tr>", fig, re.S)))
    td = {c: re.findall(r'<td(?: class="([^"]*)")?[^>]*>([^<]*)</td>', row) for c, row in cells.items()}
    assert td["2330"] == [("up3", "+2.5%"), ("down1", "-0.5%"), ("up2 against", "+1.5%"), ("", "")]
    assert td["2317"] == [("ns", "+3.0%"), ("ns", "不足"), ("", ""), ("", "")]  # 不顯著就不上色，再大也一樣
    assert td["6488"] == [("up3", "+2.0%"), ("", ""), ("", ""), ("down2", "-1.1%")]  # 分界值算在較深的一級
    assert "t=+2.1，156 週" in fig and "（假設 ↓）：與假設相反" in fig
    assert charts.exposure(small_fp(), cfg) == ""


def test_macro_percentiles_sorted_and_flagged():
    fp = small_fp(macro=[{"label": "甲", "last": 5.0, "last_date": "2026-12-07", "pct_rank_3y": 0.5},
                         {"label": "月資料", "last": 1.0, "period": "2026-11"},
                         {"label": "乙", "last": 23.26, "last_date": "2026-12-07", "pct_rank_3y": 0.9}],
                  risk=[{"label": "丙", "last": 0.2, "period": "2026-11", "pct_rank_3y": 0.1},
                        {"label": "丁", "last": 1.0, "period": "2026-11", "pct_rank_3y": None}])
    fig = charts.macro(fp)
    rows = re.findall(r'<div class="pr-name">([^<]*)</div>.*?<i class="db-dot (\w+)" style="left:([\d.]+)%">', fig, re.S)
    assert rows == [("乙", "up", "90.00"), ("甲", "flat", "50.00"), ("丙", "down", "10.00")]  # 沒有百分位的不畫
    assert 'data-tip="乙：最新 23.26（2026-12-07），位於過去 3 年第 90 百分位"' in fig
    assert charts.macro(small_fp()) == ""


def test_market_panels_share_one_time_axis():
    idx = [["2026-11-27", 100.0], ["2026-11-30", 110.0], ["2026-12-01", 105.0], ["2026-12-02", 120.0]]
    flow = [["2026-11-30", 50.0], ["2026-12-01", -150.0], ["2026-12-02", 0.0], ["2026-12-03", 25.5]]
    fp = small_fp(charts={"market": {"index": {"key": "taiex_tri", "label": "加權報酬指數（含息）", "points": idx},
                                     "flow": {"key": "foreign_twse", "label": "上市外資買賣超", "unit": "億元", "points": flow}}})
    fig = charts.market(fp)
    tips = [json.loads(v) for v in Page(fig).values("data-tips")]
    assert len(tips) == 2 and tips[0] == tips[1] and len(tips[0]) == 5  # 兩格同一串提示：五個日期的聯集
    assert tips[0][0] == "2026-11-27\n加權報酬指數（含息） 100.00"  # 那天沒有外資資料
    assert tips[0][2] == "2026-12-01\n加權報酬指數（含息） 105.00\n上市外資買賣超 -150.0 億元"
    assert tips[0][4] == "2026-12-03\n上市外資買賣超 +25.5 億元"
    assert fig.count("<rect") == 4 and fig.count('<rect class="down"') == 1
    assert len(re.findall(r'<polyline class="ln" points="([^"]*)"', fig)[0].split()) == 4
    assert "12-02 為 120.00，11-27 以來 +20.0%" in fig and "12-03 為 +25.5" in fig
    assert fig.count('<line class="grid" x1="500.00" x2="500.00"') == 2  # 12 月的第一個交易日，兩格各一條
    assert charts.market(small_fp()) == "" and charts.market(small_fp(charts={"market": {}})) == ""


def nav_links(html: str) -> list[str]:
    return re.findall(r'<a href="#(chart-[a-z]+)">', html.split('<nav class="figs"')[1].split("</nav>")[0])


def test_figures_from_a_full_report(db, cfg):
    populate_universe(db, cfg, surge=SURGE)
    fp, out = full_report(db, with_local(cfg, "holdings", HOLDINGS))
    figs = charts.build_all(cfg, fp, out)
    assert set(figs) == {name[6:] for name in FIGURES} and all(figs.values())
    html = webpage.build(render(cfg, fp, out, None, None, dry_run=False), figs)
    page = Page(html)
    assert page.figures == FIGURES
    # 頁首的圖表捷徑：每張圖一個，順序和圖在頁面裡的順序相同
    assert nav_links(html) == FIGURES and html.index('<nav class="figs"') < html.index("<h2")
    assert [f"chart-{k}" for k, _ in webpage.CHART_LINKS] == FIGURES
    for tips in page.values("data-tips"):
        assert all(isinstance(s, str) and s for s in json.loads(tips))
    # 推薦的一張（照推薦順序、有名次），持股與固定追蹤的另一張；走勢圖先推薦、再其他
    assert re.findall(r'<span class="rk">(\d+)</span><b>(\w+)</b>', figs["picks"]) == [
        (str(i), c) for i, c in enumerate(out["picks"], 1)]
    others = [t["code"] for t in out["targets"] if t["code"] not in out["picks"]]
    assert set(re.findall(r'<div class="db-name"><b>(\w+)</b>', figs["calls"])) == set(others)
    assert "持股與固定追蹤的標的" in figs["calls"] and not set(out["picks"]) & set(re.findall(r"<b>(\d{4,5})</b>", figs["calls"]))
    assert re.findall(r"<b>(\w{4,5})</b>", figs["targets"]) == out["picks"] + others
    assert re.findall(r'<div class="db-name"><b>(\w+)</b>', figs["holdings"]) == ["2330", "3024"]
    scr = fp.sections["screen"]
    assert re.findall(r'<tr><th scope="row"><b>(\w+)</b>', figs["screen"]) == scr["candidates"]
    assert figs["screen"].count("<td>第 ") == 10

    # 沒有設定持股：少一張
    fp2, out2 = full_report(db, cfg)
    figs2 = charts.build_all(cfg, fp2, out2)
    assert figs2["holdings"] == ""
    html2 = webpage.build(render(cfg, fp2, out2, None, None, dry_run=False), figs2)
    assert Page(html2).figures == [f for f in FIGURES if f != "chart-holdings"] == nav_links(html2)

    # dry-run：沒有 AI 輸出，剩下持股、市場關注度、程式篩出的候選與資料的四張
    dry = charts.build_all(cfg, fp, None)
    assert dry["scenarios"] == dry["calls"] == dry["picks"] == "" and "<th>推薦</th>" not in dry["screen"]
    dry_html = webpage.build(render(cfg, fp, None, None, None, dry_run=True), dry)
    assert Page(dry_html).figures == ["chart-attention", "chart-attrend", "chart-holdings", "chart-screen",
                                      *DATA_FIGURES] == nav_links(dry_html)  # 沒畫的圖不放捷徑
    assert '<nav class="figs"' not in webpage.build("# 標題\n\n## 段落\n\n內文\n")  # 沒有圖就沒有這一排


def test_figures_for_reports_from_before_the_screen(db, cfg):
    # 改成全市場篩選之前存下來的報告（輸出裡沒有 picks）：維持當時的六張圖與順序；沒有篩選名單，市場關注度的圖也不畫
    fp = factpack.build(db, cfg, AS_OF)
    out = legacy_output_for(fp.to_prompt())
    figs = charts.build_all(cfg, fp, out)
    assert {f"chart-{k}" for k, v in figs.items() if v} == set(LEGACY_FIGURES)
    assert "各標的 4 週後上漲的機率：AI 判斷與基準率" in figs["calls"] and '<span class="rk">' not in figs["calls"]
    html = webpage.build(render(cfg, fp, out, None, None, dry_run=False), figs)
    assert Page(html).figures == LEGACY_FIGURES == nav_links(html)
    dry = charts.build_all(cfg, fp, None)
    assert Page(webpage.build(render(cfg, fp, None, None, None, dry_run=True), dry)).figures == DATA_FIGURES


def test_page_is_self_contained_and_structured():
    text = "\n".join([
        "# 週報標題", "", "> 聲明", "", "- 產生時間", "", "## 一句話總結", "", "內文 [M1](#fact-M1)", "",
        "## 情境", "", "<!-- chart:scenarios -->", "", "| 情境 | 機率 | 日期 |", "|---|---|---|",
        "| 基本 | 47% | 2026-12-09 |", "| 樂觀 | +1.5 個百分點 | 2026-12-08 |", "",
        "## 沒有對照的標題", "", "<!-- chart:nothing -->", "",
        "<details><summary>警示（1）</summary>", "", "- 一則", "", "</details>", "",
        "## 附錄：事實清單", "", '- <a id="fact-M1"></a>**M1** 事實'])
    html = webpage.build(text, {"scenarios": '<figure class="chart" id="chart-scenarios"><table class="mx"></table></figure>'})
    page = Page(html)
    assert html.startswith("<!DOCTYPE html>") and "<title>週報標題</title>" in html
    # 不連外：沒有外部樣式、字型、圖片或腳本
    assert not {"link", "img", "iframe", "object", "embed"} & set(page.tags)
    assert page.values("src") == [] and "@import" not in html and "url(" not in html and "http" not in html
    # 標題區、導覽列、段落代號
    assert '<h1>週報標題</h1>' in html and html.index("聲明") < html.index('<nav class="toc')
    nav = re.findall(r'<a href="#([^"]+)">([^<]+)</a>', html.split("<nav")[1].split("</nav>")[0])
    assert nav == [("summary", "總結"), ("scenarios", "情境"), ("sec-3", "沒有對照的標題"), ("facts", "事實清單")]
    assert re.findall(r'<a href="#(chart-[a-z]+)">([^<]+)</a>', html) == [("chart-scenarios", "情境機率")]
    assert all(f'<h2 id="{sid}">' in html for sid, _ in nav)
    # 圖放在記號的位置；沒有對應圖表的記號直接拿掉；圖表自己的表格不經過表格處理
    assert html.index('<h2 id="scenarios">') < html.index('id="chart-scenarios"') < html.index('<div class="scroll"><table>')
    assert "<!-- chart:" not in html and '<table class="mx"></table>' in html
    # 一般表格：可橫向捲動，數字欄靠右；日期欄與四個字以內的標籤不換行
    assert html.count('<div class="scroll"><table>') == 1
    assert '<td class="num">47%</td>' in html and '<td class="num">+1.5 個百分點</td>' in html
    assert '<td class="nw">2026-12-09</td>' in html and '<td class="nw">基本</td>' in html
    assert "<details><summary>警示（1）</summary>" in html and '<a id="fact-M1"></a>' in html and 'href="#fact-M1"' in html


def test_text_columns_keep_a_minimum_width():
    # 畫面窄的時候，會換行的文字欄不能被旁邊不換行的欄擠成一個字一行：依內容給最小寬度，表格改成橫向捲動
    text = "\n".join(["# 標題", "", "## 段落", "", "| 名稱 | 說明 | 代號 | 數值 |", "|---|---|---|---|",
                      "| 後量子密碼概念股 | " + "很長的說明" * 12 + " | ab | 1 |", "| 短 | 短 | abcdef | 2 |"])
    html = webpage.build(text)
    assert '<th style="min-width:7.0em">名稱</th>' in html and '<td style="min-width:7.0em">後量子密碼概念股</td>' in html
    assert html.count('style="min-width:16.0em"') == 3                      # 內容很長的欄（表頭＋兩列）可以寬一點
    assert html.count('style="min-width:3.3em"') == 3                       # 本來就短的欄：不超過內容本身的寬度
    assert '<td class="num">1</td>' in html and html.count("min-width:") == 9 + webpage.PAGE.count("min-width:")


def test_page_shows_unexpected_html_as_text():
    text = "\n".join(["# 標題", "", "## 段落", "", "<script>alert(1)</script>", "",
                    "行內 <img src=x onerror=alert(1)> 與 <a href=\"javascript:alert(1)\">連結</a>", "",
                    "<details open><summary>改過的</summary>", "", "</details>", "",
                    '- <a id="fact-M1" onclick="x()"></a>**M1**', "", "<!-- 不是圖表記號 -->", "", "<!-- chart:calls --><b>x</b>"])
    html = webpage.build(text, {"calls": "<figure></figure>"})
    page = Page(html)
    assert page.tags.count("script") == 1  # 只有頁面自己的那一段
    assert not {"img", "b"} & set(page.tags) and page.values("onclick") == [] and page.values("onerror") == []
    assert all(not v.lower().startswith("javascript:") for v in page.values("href"))
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html and "&lt;img src=x onerror=alert(1)&gt;" in html
    assert "&lt;details open&gt;" in html and "&lt;!-- 不是圖表記號 --&gt;" in html
    assert "<figure></figure>" not in html  # 記號和別的 HTML 寫在同一行時，整行都當成文字


def attention_data(cfg, name: str) -> dict:
    """最小的一份市場關注度資料：一個高度關注的題材（兩張圖都畫得出來），題材、產業、公司都叫 name。"""
    since = {"since": "2026-12-09", "open": False}
    group = {"key": "g", "label": name, "kind": "group", "n_listed": 4, "n": 3, "n_active": 2, "active": 2 / 3, "n_4w": 3,
             "n_active_4w": 0, "active_4w": 0.0, "p": 0.01, "series": [0.0, 2 / 3], "share": 0.3, "share_4w": 0.1,
             "share_pct": 0.9, "ret_4w": 0.1, "up_4w": 2 / 3, "disposed": 1, "stage": "hot", **since,
             "first": {"code": "2330", "name": name, **since}, "codes": ["2330"], "missing": [name], "note": name,
             "theme": "", "id": "A2"}
    stock = {"pct": 0.95, "active": True, "ratio": 2.0, **since, "new": True, "name": name, "industry": name,
             "ret_4w": 0.1, "ret_12w": 0.2, "disposed": True}
    return {"ready": True, "as_of": "2026-12-09", "ago": "2026-11-11", "days": ["2026-12-08", "2026-12-09"],
            "settings": attention.settings(cfg), "base": {"n": 3, "n_active": 2, "active": 0.2, "active_4w": 0.1,
                                                          "series": [0.1, 0.2]},
            "industries": [], "groups": [group], "stocks": {"2330": stock}, "new": ["2330"], "n_new": 1, "warnings": [],
            "id": "A1", "new_id": "A3"}


def test_hostile_names_stay_text_in_charts(cfg):
    evil = '<img src=x onerror=alert(1)>"\'&'
    fp = small_fp(
        targets=[{"code": "2330", "name": evil, "ret_12w": 0.1, "role": "holding", "cost": 90.0,
                  "levels": {"ma20": 95.0, "low_12w": 80.0, "high_12w": 110.0, "cost": 90.0},
                  "position": {"last_close": 100.0, "value": 1000.0, "pnl_pct": 0.11, "weight": 1.0}},
                 {"code": "2317", "name": evil, "ret_12w": -0.1}],
        screen={"candidates": ["2330"], "weights": {"momentum": 1.0},
                "detail": {"2330": {"name": evil, "score": 1.2, "parts": {"momentum": 1.2}}}},
        macro=[{"id": "M1", "label": evil, "freq": "daily", "transform": "diff", "last": 1.0, "last_date": "2026-12-07",
                "chg_1w": 0.1, "chg_4w": 0.2, "z_1w": 0.5, "pct_rank_3y": 0.95}],
        sensitivity=[sens("2330", "nasdaq", 1, 0.02, 3.0, "支持") | {"factor_label": evil}],
        charts={"market": {"index": {"key": "taiex", "label": evil, "points": [["2026-12-08", 1.0], ["2026-12-09", 2.0]]}},
                "targets": {"2330": {"full": True, "points": [["2026-09-09", 100.0], ["2026-12-09", 110.0]]}}},
        attention=attention_data(cfg, evil), factors=[{"key": "nasdaq", "label": evil}],
        news_stocks=[{"code": "2330", "name": evil}])
    fp.targets = [{"code": "2330", "name": evil, "base_rate": 0.5}, {"code": "2317", "name": evil, "base_rate": 0.5}]
    out = {"scenarios": [{"name": "base", "probability": 1.0}], "picks": ["2330"],
           "targets": [{"code": "2330", "prob_up_4w": 0.6}, {"code": "2317", "prob_up_4w": 0.4}],
           "holdings": [{"code": "2330", "action": evil, "add_level": "ma20", "trim_level": "low_12w"}],
           "factor_outlook": [{"factor": "nasdaq", "direction": "up", "confidence": 0.4}],
           "industry_tilts": [{"industry": evil, "stance": "avoid", "confidence": 0.3}],
           "stock_news": [{"code": "2330", "stance": "favor", "confidence": 0.2}]}
    figs = charts.build_all(cfg, fp, out)
    assert set(figs) == {name[6:] for name in FIGURES} and all(figs.values())  # 每張圖都有畫到這個名稱
    html = "".join(figs.values())
    page = Page(html)
    assert "img" not in page.tags and page.values("onerror") == [] and "<img" not in html
    assert sum(evil in tip for tip in page.values("data-tip")) >= 6  # 屬性值解析回來是原字串，沒有提早結束
    assert any(evil in s for tips in page.values("data-tips") for s in json.loads(tips))
    # 整頁也一樣（Markdown 那一側由 report.md() 跳脫）
    md_text = render(cfg, fp, None, None, None, dry_run=True)
    full = Page(webpage.build(md_text, figs))
    assert "img" not in full.tags and full.tags.count("script") == 1 and full.values("onerror") == []


def seeded(cfg) -> None:
    c = store.connect(cfg.database)
    populate(c, cfg)
    populate_universe(c, cfg)
    c.close()


def offline_cli(monkeypatch) -> FakeFinMind:
    """報告流程會向 FinMind 補候選股的除權息：換成假的（什麼都沒查到），報告日期固定在 AS_OF。"""
    fake = FakeFinMind()
    monkeypatch.setattr(cli, "HttpClient", lambda *a, **k: fake)
    monkeypatch.setattr(cli, "taipei_today", lambda: AS_OF)
    return fake


def test_cli_writes_html_and_render_rebuilds_it(cfg, monkeypatch, capsys):
    seeded(cfg)
    offline_cli(monkeypatch)
    # 沒有設定持股；合成的名單裡沒有哪個產業的成交特別放大：關注度只有比較圖（補上平常的產業當對照），沒有走勢圖
    dry_figures = ["chart-attention", "chart-screen", *DATA_FIGURES]
    ai_figures = [f for f in FIGURES if f not in ("chart-holdings", "chart-attrend")]

    assert cli.main(_argv(cfg, "report", "--dry-run")) == 0
    dry = cfg.reports_dir / "2026-12-09-dryrun.html"
    assert dry.with_suffix(".md").exists() and Page(dry.read_text(encoding="utf-8")).figures == dry_figures
    assert "網頁版（含圖表）：" in capsys.readouterr().out

    # 還沒有 AI 彙整成功的報告：render 沒有東西可畫（可以用 --id 指定 dry-run 那份）
    assert cli.main(_argv(cfg, "render")) == 1
    assert cli.main(_argv(cfg, "render", "--id", "99")) == 1
    dry.unlink()
    assert cli.main(_argv(cfg, "render", "--id", "1")) == 0
    assert Page(dry.read_text(encoding="utf-8")).figures == dry_figures

    fake_ai(monkeypatch)
    assert cli.main(_argv(cfg, "report")) == 0
    md_path = cfg.reports_dir / "2026-12-09.md"
    html_path = md_path.with_suffix(".html")
    first = html_path.read_text(encoding="utf-8")
    assert Page(first).figures == ai_figures and "測試標題" in first

    # render：不呼叫 AI，從資料庫重畫出同一頁；已經存在的 .md 不動
    import twanalyst.synthesize as synth_mod

    for name in ("synthesize_global", "synthesize_stocks"):
        monkeypatch.setattr(synth_mod, name, lambda *a, **k: pytest.fail("render 不該呼叫 AI"))
    md_path.write_text("手動改過", encoding="utf-8")
    html_path.unlink()
    assert cli.main(_argv(cfg, "render")) == 0
    assert html_path.read_text(encoding="utf-8") == first and md_path.read_text(encoding="utf-8") == "手動改過"
    # .md 也不見時一併補回來
    md_path.unlink()
    assert cli.main(_argv(cfg, "render")) == 0
    restored = md_path.read_text(encoding="utf-8")
    assert f"## {PICKS_HEADING}" in restored and "模型：m" in restored and "估計費用約 US$0.02" in restored

    # 事實包裡沒有走勢序列的報告（早期的版本）：從資料庫補，截到報告當時的最後日期，所以之後多收的資料不會進到圖裡
    c = store.connect(cfg.database)
    row = c.execute("SELECT id, factpack_json FROM reports ORDER BY id DESC LIMIT 1").fetchone()
    fp = json.loads(row["factpack_json"])
    del fp["sections"]["charts"]
    c.execute("UPDATE reports SET factpack_json=? WHERE id=?", (json.dumps(fp, ensure_ascii=False), row["id"]))
    store.upsert_prices(c, [{"code": t.code, "date": "2026-12-09", "close": 999.0, "source": "finmind"} for t in cfg.targets])
    store.upsert_universe_prices(c, [{"code": code, "date": "2026-12-09", "close": 60.0, "volume": 1e6, "value": 1e8}
                                     for code in fp["sections"]["screen"]["candidates"]])
    store.upsert_series(c, "finmind", "TRI:TAIEX", [("2026-12-09", 99999.0)])
    c.commit()
    c.close()
    assert cli.main(_argv(cfg, "render")) == 0
    assert html_path.read_text(encoding="utf-8") == first

    # 資料庫是從 Windows 搬來的：存的是那台電腦上的路徑，只取檔名寫到這裡的 reports/
    c = store.connect(cfg.database)
    c.execute("UPDATE reports SET markdown_path=? WHERE id=?", (r"C:\Users\me\tw-analyst\reports\2026-12-12.md", row["id"]))
    c.commit()
    c.close()
    assert cli.main(_argv(cfg, "render")) == 0
    assert (cfg.reports_dir / "2026-12-12.md").exists() and (cfg.reports_dir / "2026-12-12.html").read_text(encoding="utf-8") == first
    assert sorted(p.name for p in cfg.reports_dir.iterdir() if "\\" in p.name or ":" in p.name) == []


def test_page_slots_are_filled_in_one_pass():
    # 內容裡剛好有樣板記號的字樣：照原樣顯示，不會被當成樣板位置
    # （report.md() 會把字邊界上的 _ 跳脫，所以這些字樣進到 Markdown 時是 \_\_REST\_\_，顯示出來仍是 __REST__）
    html = webpage.build(f"# 標題 {md('__REST__')}\n\n> {md('__LINKS__')}\n\n## 段落\n\n內文 {md('__INTRO__ __DARK__')}\n")
    assert "<h1>標題 __REST__</h1>" in html and "<p>__LINKS__</p>" in html and "<p>內文 __INTRO__ __DARK__</p>" in html
    assert html.count("__") == 10 and html.count('<h2 id="sec-1">段落</h2>') == 1


def test_report_is_recorded_even_if_the_page_cannot_be_built(cfg, monkeypatch, capsys):
    seeded(cfg)
    offline_cli(monkeypatch)
    fake_ai(monkeypatch)
    monkeypatch.setattr(charts, "build_all", lambda *a, **k: 1 / 0)
    assert cli.main(_argv(cfg, "report")) == 0
    assert "沒有產生網頁版：ZeroDivisionError" in capsys.readouterr().err
    assert len(list(cfg.reports_dir.glob("*.md"))) == 1 and not list(cfg.reports_dir.glob("*.html"))
    c = store.connect(cfg.database)
    assert c.execute("SELECT COUNT(*) AS n FROM reports WHERE output_json IS NOT NULL").fetchone()["n"] == 1
    # 推薦 10 檔、候選但沒推薦 10 檔、固定追蹤 10 檔
    assert c.execute("SELECT COUNT(*) AS n FROM predictions").fetchone()["n"] == 30
    c.close()


def test_report_still_written_without_the_html_dependency(cfg, monkeypatch, capsys):
    seeded(cfg)
    offline_cli(monkeypatch)
    import builtins

    real_import = builtins.__import__

    def no_webpage(name, globals=None, locals=None, fromlist=(), level=0):
        if name == "twanalyst" and "webpage" in (fromlist or ()):
            raise ImportError("No module named 'markdown_it'")
        return real_import(name, globals, locals, fromlist, level)

    monkeypatch.setattr(builtins, "__import__", no_webpage)
    assert cli.main(_argv(cfg, "report", "--dry-run")) == 0
    assert len(list(cfg.reports_dir.glob("*-dryrun.md"))) == 1 and not list(cfg.reports_dir.glob("*.html"))
    assert "pip install -e ." in capsys.readouterr().err
