"""持股：設定檔怎麼讀、市值與損益、程式算的參考價位，以及持股在事實包與報告裡的樣子。全部用合成資料。"""

import math
import re
from datetime import date

import numpy as np
import pandas as pd
import pytest

from conftest import with_local
from test_journal_e2e import AS_OF, full_report, populate, populate_universe
from twanalyst import holdings as hold
from twanalyst import universe
from twanalyst.config import ConfigError, Holding, parse_holdings
from twanalyst.prices import compute_series
from twanalyst.report import render
from twanalyst.validate import validate

LAST_DAY = "2026-12-08"  # 週二


def series(closes, events=(), code="X"):
    """收盤價序列（每個營業日一筆，最後一筆在 LAST_DAY）。"""
    days = pd.bdate_range(end=LAST_DAY, periods=len(closes))
    df = pd.DataFrame({"close": np.asarray(closes, dtype=float), "ref_next": math.nan, "source": "finmind"}, index=days)
    return compute_series(code, df, list(events))


EMPTY = compute_series("X", pd.DataFrame(), [])


# ---------- 設定檔 ----------

def test_parse_holdings_merges_lots():
    assert parse_holdings(None) == [] and parse_holdings([]) == []
    hs = parse_holdings([{"code": "2330", "shares": 1000, "cost": 900, "bought": "2025-03-14"},
                         {"code": "0056", "shares": 5000, "cost": 36.2},
                         {"code": " 2330 ", "shares": 500, "cost": 1050.0, "bought": date(2024, 11, 1)}])  # YAML 讀成日期物件
    # 分批買進：股數相加、成本取加權平均、買進日期取最早的；順序照第一次出現
    assert hs == [Holding(code="2330", shares=1500.0, cost=950.0, bought="2024-11-01"),
                  Holding(code="0056", shares=5000.0, cost=36.2, bought=None)]
    # 成本可以不填；同一檔只要有一筆沒填，加權平均算不出來，整檔當作沒填
    hs = parse_holdings([{"code": "1101", "shares": 2000}, {"code": "1216", "shares": 1500, "cost": None},
                         {"code": "2412", "shares": 600, "cost": 120.0}, {"code": "2412", "shares": 400, "bought": "2026-01-05"}])
    assert hs == [Holding("1101", 2000.0), Holding("1216", 1500.0), Holding("2412", 1000.0, None, "2026-01-05")]
    assert hs[0].cost is None


@pytest.mark.parametrize("items, message", [
    ("2330", "holdings 必須是清單"),
    (["2330"], "holdings 第 1 筆：每筆要寫成"),
    ([{"code": 2330, "shares": 1, "cost": 1}], "證券代號必須加引號"),
    ([{"code": "2330", "cost": 1}], "holdings 第 1 筆（2330）：shares（股數）要填數字；cost（每股買進均價）有填的話也要是數字"),
    ([{"code": "2330", "shares": "一張", "cost": 1}], "shares（股數）要填數字"),
    ([{"code": "2330", "shares": 1, "cost": "不知道"}], "cost（每股買進均價）有填的話也要是數字"),
    ([{"code": "2330", "shares": 0, "cost": 1}], "holdings 第 1 筆（2330）：shares 必須大於 0"),
    ([{"code": "2330", "shares": float("nan")}], "shares 必須大於 0"),
    ([{"code": "2330", "shares": 1, "cost": -5}], "holdings 第 1 筆（2330）：cost 必須大於 0（不知道成本就不要寫 cost 這一項）"),
    ([{"code": "2330", "shares": 1, "cost": 0}], "cost 必須大於 0"),
    ([{"code": "0050", "shares": 1, "cost": 1}, {"code": "2330", "shares": 1, "cost": 1, "bought": "2026/03/01"}],
     "holdings 第 2 筆（2330）：bought 要寫成 YYYY-MM-DD"),
])
def test_parse_holdings_rejects_bad_entries(items, message):
    with pytest.raises(ConfigError, match=message.replace("（", "\\（").replace("）", "\\）")):
        parse_holdings(items)


def test_holdings_come_from_the_local_file(cfg):
    assert cfg.holdings == []  # repo 裡的 holdings.yaml 只有說明
    mine = with_local(cfg, "holdings", 'holdings:\n  - {code: "2330", shares: 1000, cost: 950.0, bought: 2025-03-14}\n'
                                       '  - {code: "0056", shares: 5000, cost: 36.2}\n')
    assert mine.holdings == [Holding("2330", 1000.0, 950.0, "2025-03-14"), Holding("0056", 5000.0, 36.2, None)]
    with pytest.raises(ConfigError, match="證券代號必須加引號"):
        with_local(cfg, "holdings", "holdings:\n  - {code: 0056, shares: 5000, cost: 36.2}\n")


# ---------- 市值與損益 ----------

def test_positions():
    data = {"A": series([90.0, 95.0, 100.0], code="A"), "B": series([60.0, 50.0], code="B"), "C": EMPTY}
    held = [Holding("A", 1000, 90.0, "2026-03-02"), Holding("B", 500, 60.0), Holding("C", 10, 5.0)]
    rows, total = hold.positions(held, data)
    a, b, c = rows
    assert a == {"code": "A", "shares": 1000, "cost": 90.0, "bought": "2026-03-02", "cost_value": 90000.0,
                 "last_close": 100.0, "last_date": LAST_DAY, "value": 100000.0, "pnl": 10000.0,
                 "pnl_pct": pytest.approx(1 / 9), "weight": 0.8}
    assert (b["value"], b["pnl"], b["weight"]) == (25000.0, -5000.0, 0.2) and b["pnl_pct"] == pytest.approx(-1 / 6)
    # 沒有價格的持股：市值、損益、占比都留空，也不計入合計
    assert c["cost_value"] == 50.0 and all(c[k] is None for k in ("last_close", "last_date", "value", "pnl", "pnl_pct", "weight"))
    assert total == {"n": 3, "n_priced": 2, "n_costed": 2, "value": 125000.0, "costed_value": 125000.0,
                     "cost_value": 120000.0, "pnl": 5000.0, "pnl_pct": pytest.approx(5000 / 120000)}
    assert hold.total_text(total) == "市值合計 125,000 元，成本合計 120,000 元，未實現損益 +5,000 元（+4.2%）"

    nothing = {"n_priced": 0, "n_costed": 0, "value": 0, "costed_value": 0, "cost_value": 0, "pnl": 0, "pnl_pct": None}
    rows, total = hold.positions([Holding("C", 10, 5.0)], data)
    assert rows[0]["weight"] is None and total == {"n": 1, **nothing}
    assert hold.positions([], data) == ([], {"n": 0, **nothing})


def test_positions_without_cost():
    data = {"A": series([90.0, 95.0, 100.0], code="A"), "B": series([60.0, 50.0], code="B"), "C": EMPTY}
    rows, total = hold.positions([Holding("A", 1000, 90.0), Holding("B", 500), Holding("C", 10)], data)
    a, b, c = rows
    # 沒填成本的那一檔照樣有市值與占比，成本與損益留空；合計的成本與損益只算有填成本的
    assert (a["pnl"], a["weight"]) == (10000.0, 0.8)
    assert (b["value"], b["weight"]) == (25000.0, 0.2) and all(b[k] is None for k in ("cost", "cost_value", "pnl", "pnl_pct"))
    assert all(c[k] is None for k in ("cost", "cost_value", "value", "pnl", "pnl_pct", "weight"))
    assert total == {"n": 3, "n_priced": 2, "n_costed": 1, "value": 125000.0, "costed_value": 100000.0,
                     "cost_value": 90000.0, "pnl": 10000.0, "pnl_pct": pytest.approx(1 / 9)}
    assert hold.total_text(total) == ("市值合計 125,000 元；其中有填買進成本的 1 檔市值 100,000 元、成本 90,000 元，"
                                      "未實現損益 +10,000 元（+11.1%），另外 1 檔沒有填成本、不計入損益")

    rows, total = hold.positions([Holding("A", 1000), Holding("B", 500)], data)
    assert [r["weight"] for r in rows] == [0.8, 0.2] and all(r["pnl"] is None for r in rows)
    assert (total["n_costed"], total["value"], total["cost_value"], total["pnl"], total["pnl_pct"]) == (0, 125000.0, 0, 0, None)
    assert hold.total_text(total) == "市值合計 125,000 元；每一檔都沒有填買進成本，所以沒有損益數字"

    # 成本還是必填的時候存下來的事實包沒有 n_costed：有現價的每一檔都算了損益
    old = {"n": 3, "n_priced": 2, "value": 125000.0, "cost_value": 120000.0, "pnl": 5000.0, "pnl_pct": 5000 / 120000}
    assert hold.costed_count(old) == 2
    assert hold.total_text(old) == "市值合計 125,000 元，成本合計 120,000 元，未實現損益 +5,000 元（+4.2%）"


def test_level_text_and_held_days():
    assert hold.level_text({"ma20": 1234.5, "cost": 950.0}) == "ma20（20 日均線）1,234.50、cost（你的成本）950.00"
    assert hold.level_text({}) == ""
    assert hold.held_days(Holding("A", 1, 1.0, "2026-12-01"), date(2026, 12, 9)) == 8
    assert hold.held_days(Holding("A", 1, 1.0), date(2026, 12, 9)) is None


# ---------- 參考價位 ----------

def test_levels_on_a_known_series():
    ps = series(np.arange(101, 401))  # 300 個營業日，每天漲 1 元，最後收 400
    lv = hold.levels(ps, cost=250.0)
    assert list(lv) == list(hold.LEVELS)  # 歷史夠長時九個價位都有，順序固定
    assert lv["ma20"] == 390.5 and lv["ma60"] == 370.5
    # 近 12 週＝往回 84 天（含當天共 61 個營業日）；近 52 週＝往回 364 天（261 個營業日）
    assert (lv["low_12w"], lv["high_12w"]) == (340.0, 400.0)
    assert (lv["low_52w"], lv["high_52w"]) == (140.0, 400.0)
    assert lv["cost"] == 250.0
    # 一路上漲的股票，過去每個 4 週都是漲的：常見區間整段都在現價之上
    assert 400 < lv["range_low"] < lv["range_high"]
    assert all(v == round(v, 2) for v in lv.values())
    assert "cost" not in hold.levels(ps)


def test_levels_need_enough_history():
    assert hold.levels(EMPTY) == {} and hold.levels(EMPTY, cost=50) == {"cost": 50.0}
    assert hold.levels(series([10.0] * 10), cost=50) == {"cost": 50.0}
    assert list(hold.levels(series([10.0] * 30), cost=50)) == ["ma20", "cost"]
    # 「近 12 週」的資料起點最多可以晚 7 天：56 個營業日剛好橫跨 77 天，算；55 個就不算
    edge = series([10.0] * 56)
    assert (edge.daily.index[-1] - edge.daily.index[0]).days == 77
    assert list(hold.levels(edge)) == ["ma20", "low_12w", "high_12w"]
    assert list(hold.levels(series([10.0] * 55))) == ["ma20"]
    assert list(hold.levels(series([10.0] * 100))) == ["ma20", "ma60", "low_12w", "high_12w"]


def test_range_levels_cover_the_middle_80_percent():
    rng = np.random.default_rng(21)
    closes = 100 * np.cumprod(1 + rng.normal(0.0003, 0.015, 900))
    ps = series(closes)
    lv = hold.levels(ps)
    last = float(closes[-1])
    assert lv["range_low"] < last < lv["range_high"]
    # 另外算一次：每週最後一個收盤價，取最近 156＋4＋1 週，看過去的 4 週報酬有多少落在區間內
    idx = ps.daily.index
    iso = idx.isocalendar()
    weekly = pd.Series(closes, index=idx).groupby([iso.year.to_numpy(), iso.week.to_numpy()]).last().to_numpy()[-161:]
    fwd = weekly[4:] / weekly[:-4] - 1
    inside = np.mean((fwd >= lv["range_low"] / last - 1) & (fwd <= lv["range_high"] / last - 1))
    assert len(fwd) == 157 and 0.77 <= inside <= 0.83
    # 視窗不到 52 個就不給區間
    assert "range_low" in hold.levels(ps, lookback_weeks=52) and "range_low" not in hold.levels(ps, lookback_weeks=40)


def test_levels_use_dividend_adjusted_prices():
    closes = [100.0] * 40 + [95.0] * 40  # 第 41 天除息 5 元，股價從 100 變 95
    ex_day = pd.bdate_range(end=LAST_DAY, periods=80)[40].date().isoformat()
    raw = hold.levels(series(closes))
    assert raw["ma60"] == pytest.approx((20 * 100 + 40 * 95) / 60, abs=0.01) and raw["high_12w"] == 100.0
    paid = series(closes, events=[{"code": "X", "date": ex_day, "kind": "cash_dividend", "source": "finmind", "cash_amount": 5.0}])
    assert hold.adjusted_closes(paid).to_numpy() == pytest.approx(np.full(80, 95.0))
    lv = hold.levels(paid)
    # 還原之後除息前的價位都換算成現在的價格水準：均線與高低點不會因為除息而偏高
    assert lv["ma20"] == lv["ma60"] == lv["low_12w"] == lv["high_12w"] == 95.0


# ---------- 事實包與報告 ----------

def test_holdings_in_the_report(conn, cfg):
    cfg = with_local(cfg, "holdings", 'holdings:\n  - {code: "2330", shares: 1000, cost: 90.0, bought: 2026-03-02}\n'
                                      '  - {code: "3024", shares: 2000, cost: 80.0}\n  - {code: "9999", shares: 10, cost: 5}\n')
    populate(conn, cfg)
    populate_universe(conn, cfg)
    fp, out = full_report(conn, cfg)
    last = {c: ps.last_close for c, ps in universe.series_bulk(conn, ["2330", "3024"]).items()}
    value = 1000 * last["2330"] + 2000 * last["3024"]

    # 持股不佔候選名額（3024 本來是篩選第 1 名），身分是「持股」而不是固定追蹤
    scr = fp.sections["screen"]
    assert scr["excluded"] == ["2317", "2330", "3024"] and "3024" not in scr["candidates"] and len(scr["candidates"]) == 20
    roles = {t["code"]: t["role"] for t in fp.targets}
    assert [c for c, r in roles.items() if r == "holding"] == ["2330", "3024", "9999"]
    assert roles["0050"] == "watch" and list(roles).index("9999") < list(roles).index("0050")
    assert fp.sections["holdings"]["codes"] == ["2330", "3024", "9999"]
    total = fp.sections["holdings"]["total"]
    assert (total["n"], total["n_priced"]) == (3, 2) and total["value"] == pytest.approx(value)
    assert total["cost_value"] == 250000.0 and total["pnl"] == pytest.approx(value - 250000)

    rows = {t["code"]: t for t in fp.targets}
    tsmc = rows["2330"]
    assert tsmc["position"]["pnl"] == pytest.approx(1000 * (last["2330"] - 90)) and tsmc["shares"] == 1000.0
    assert tsmc["position"]["weight"] == pytest.approx(1000 * last["2330"] / value)
    assert list(tsmc["levels"]) == list(hold.LEVELS) and tsmc["levels"]["cost"] == 90.0
    assert tsmc["screen_rank"] and "levels" not in rows["9999"] and "position" not in rows["9999"]
    texts = {f.id: f.text for f in fp.facts if f.id[0] in "QL"}
    assert list(texts) == ["Q1", "L1", "Q2", "L2", "Q3"]
    assert texts["Q1"].startswith("[持股] 台積電(2330)：持有 1,000 股，每股成本 90.00（2026-03-02 買進，已持有 282 天），"
                                  f"現價 {last['2330']:.2f}，市值 {1000 * last['2330']:,.0f} 元，未實現損益 +")
    assert "不含手續費、證交稅與已領的股利" in texts["Q1"] and "買進，已持有" not in texts["Q2"]
    assert texts["L1"].startswith(f"[參考價位] 台積電(2330) 現價 {last['2330']:.2f}。可以選的價位代號：ma20（20 日均線）")
    assert "cost（你的成本）90.00" in texts["L1"]
    assert texts["Q3"].startswith(f"[持股合計] 3 檔（其中 1 檔沒有價格資料，不計入合計），市值合計 {value:,.0f} 元，成本合計 250,000 元")
    assert "市值最大的是 2330" in texts["Q3"] and total["fact"] == "Q3"
    assert {"Q1", "L1"} <= set(tsmc["related_fact_ids"])
    assert [w for w in fp.warnings if "9999" in w] == [
        "9999 查不到名稱與市場別：代號可能打錯，或這檔還沒有收集過資料（先執行一次 twanalyst collect）",
        "9999(9999) 沒有任何價格資料",
        "持股 9999(9999) 沒有價格資料，無法計算市值與損益：剛加進持股的標的要先執行一次 twanalyst collect"]

    # 送給 AI 的內容：持股帶著可以選的價位；買幾股、成本多少寫在事實裡
    prompt = fp.prompt_stocks({"headline": "x"})
    assert prompt["holdings"] == ["2330", "3024", "9999"] and "2330" not in prompt["watch"]
    stocks = {s["code"]: s for s in prompt["stocks"]}
    assert stocks["2330"]["role"] == "holding" and stocks["2330"]["levels"] == tsmc["levels"]
    assert "levels" not in stocks["9999"] and "position" not in stocks["2330"]

    v = validate(out, fp)
    assert v.ok, v.errors
    md = render(cfg, fp, out, None, v, dry_run=False)
    part = md.split("## 我的持股")[1].split("## 逐檔說明")[0]
    assert (f"共 3 檔（其中 1 檔沒有價格資料，不計入合計），市值合計 {value:,.0f} 元，成本合計 250,000 元，"
            f"未實現損益 {value - 250000:+,.0f} 元") in part
    assert "損益只算價差，沒有算手續費、證交稅，也沒有算持有期間領到的股利" in part
    lines = [line for line in part.splitlines() if line.startswith("| [")]
    assert [line.split("]")[0] for line in lines] == ["| [2330 台積電", "| [3024 合成24", "| [9999 9999"]  # 市值大的在前
    lv = tsmc["levels"]
    assert lines[0] == (f"| [2330 台積電](#t-2330) | 1,000 | 90.00 | {last['2330']:.2f} | {1000 * last['2330']:,.0f} | "
                        f"{1000 * (last['2330'] - 90):+,.0f} | {last['2330'] / 90 - 1:+.1%} | "
                        f"{1000 * last['2330'] / value:.1%} | 續抱 | 0.60 | 有利 | — | "
                        f"60 日均線 {lv['ma60']:.2f}（{lv['ma60'] / last['2330'] - 1:+.1%}） | "
                        f"近 12 週最低收盤 {lv['low_12w']:.2f}（{lv['low_12w'] / last['2330'] - 1:+.1%}） |")
    assert lines[2] == "| [9999 9999](#t-9999) | 10 | 5.00 | — | — | — | — | — | 續抱 | 0.50 | 有利 | — | — | — |"
    assert "AI 不能自己訂價位，也不會建議買賣的股數" in part and "**整體持股：** 整體持股測試" in part
    detail = part.split("### 2330 台積電：續抱")[1].split("### ")[0]
    assert f"| 60 日均線 | {lv['ma60']:.2f} | {lv['ma60'] / last['2330'] - 1:+.1%} | AI 選的加碼參考 |" in detail
    assert f"| 近 12 週最低收盤 | {lv['low_12w']:.2f} | {lv['low_12w'] / last['2330'] - 1:+.1%} | AI 選的減碼／停損參考 |" in detail
    assert "| 你的成本 | 90.00 |" in detail
    shown = [float(x.replace(",", "")) for x in re.findall(r"^\| [^|]+ \| ([\d.,]+) \|", detail, re.M)]
    assert shown == sorted(shown, reverse=True) and len(shown) == 9  # 價位由高到低列出
    assert "沒有價格資料：剛加進持股的標的要先執行一次 `twanalyst collect`。" in part.split("### 9999 9999：續抱")[1]

    # 沒有 AI 的報告：照樣列出市值、損益與價位，只是沒有評估那幾欄
    dry = render(cfg, fp, None, None, None, dry_run=True)
    part = dry.split("## 我的持股")[1].split("\n## ")[0]
    assert "| 標的 | 股數 | 每股成本 | 現價 | 市值 | 未實現損益 | 報酬 | 占比 |\n" in part and "AI 評估" not in part
    assert "### 2330 台積電\n" in part and "AI 選的" not in part
    assert AS_OF.isoformat() in dry


def test_holdings_without_cost_in_the_report(conn, cfg):
    cfg = with_local(cfg, "holdings", 'holdings:\n  - {code: "2330", shares: 1000, bought: 2026-03-02}\n'
                                      '  - {code: "3024", shares: 2000}\n')
    populate(conn, cfg)
    populate_universe(conn, cfg)
    fp, out = full_report(conn, cfg)
    last = {c: ps.last_close for c, ps in universe.series_bulk(conn, ["2330", "3024"]).items()}
    values = {"2330": 1000 * last["2330"], "3024": 2000 * last["3024"]}
    value = sum(values.values())
    top = max(values, key=values.get)

    rows = {t["code"]: t for t in fp.targets}
    tsmc = rows["2330"]
    assert tsmc["cost"] is None and tsmc["position"]["pnl"] is None and tsmc["position"]["pnl_pct"] is None
    assert tsmc["position"]["value"] == pytest.approx(1000 * last["2330"])
    assert tsmc["position"]["weight"] == pytest.approx(1000 * last["2330"] / value)
    # 價位照算，只是少了「你的成本」
    assert list(tsmc["levels"]) == [k for k in hold.LEVELS if k != "cost"]
    total = fp.sections["holdings"]["total"]
    assert (total["n"], total["n_priced"], total["n_costed"]) == (2, 2, 0) and total["value"] == pytest.approx(value)
    texts = {f.id: f.text for f in fp.facts if f.id[0] in "QL"}
    assert list(texts) == ["Q1", "L1", "Q2", "L2", "Q3"]
    assert texts["Q1"] == (f"[持股] 台積電(2330)：持有 1,000 股（2026-03-02 買進，已持有 282 天），現價 {last['2330']:.2f}，"
                           f"市值 {1000 * last['2330']:,.0f} 元，占全部持股市值 {1000 * last['2330'] / value:.1%}。"
                           "使用者沒有提供買進成本，所以沒有損益數字")
    assert texts["Q2"].startswith(f"[持股] 合成24(3024)：持有 2,000 股，現價 {last['3024']:.2f}，市值 ")
    assert "cost（你的成本）" not in texts["L1"] and "成本" not in texts["L2"]
    assert texts["Q3"] == (f"[持股合計] 2 檔，市值合計 {value:,.0f} 元；每一檔都沒有填買進成本，所以沒有損益數字；"
                           f"市值最大的是 {top}，占 {values[top] / value:.1%}")
    assert not any("成本" in w for w in fp.warnings)

    v = validate(out, fp)
    assert v.ok, v.errors
    md = render(cfg, fp, out, None, v, dry_run=False)
    part = md.split("## 我的持股")[1].split("## 逐檔說明")[0]
    assert f"共 2 檔，市值合計 {value:,.0f} 元；每一檔都沒有填買進成本，所以沒有損益數字。\n" in part
    assert "沒有填買進成本的持股只列市值與占比：在 `config/holdings.local.yaml` 替它加上 `cost`（每股買進均價）" in part
    assert "損益只算價差" not in part and "未實現損益 +" not in part and "未實現損益 -" not in part
    # 成本與損益那三欄整個不列
    assert "| 標的 | 股數 | 現價 | 市值 | 占比 | AI 評估 | 4週上漲機率 | 全球情勢 | 市場關注度 | 加碼參考價位 | 減碼／停損參考價位 |\n" in part
    line = next(x for x in part.splitlines() if x.startswith("| [2330 台積電"))
    lv = tsmc["levels"]
    assert line == (f"| [2330 台積電](#t-2330) | 1,000 | {last['2330']:.2f} | {1000 * last['2330']:,.0f} | "
                    f"{1000 * last['2330'] / value:.1%} | 續抱 | 0.60 | 有利 | — | "
                    f"60 日均線 {lv['ma60']:.2f}（{lv['ma60'] / last['2330'] - 1:+.1%}） | "
                    f"近 12 週最低收盤 {lv['low_12w']:.2f}（{lv['low_12w'] / last['2330'] - 1:+.1%}） |")
    detail = part.split("### 2330 台積電：續抱")[1].split("### ")[0]
    assert "你的成本" not in detail and "| 60 日均線 |" in detail

    dry = render(cfg, fp, None, None, None, dry_run=True)
    part = dry.split("## 我的持股")[1].split("\n## ")[0]
    assert "| 標的 | 股數 | 現價 | 市值 | 占比 |\n" in part and "每股成本" not in part


def test_holdings_with_some_costs_in_the_report(conn, cfg):
    cfg = with_local(cfg, "holdings", 'holdings:\n  - {code: "2330", shares: 1000, cost: 90.0}\n'
                                      '  - {code: "3024", shares: 2000}\n')
    populate(conn, cfg)
    populate_universe(conn, cfg)
    fp, out = full_report(conn, cfg)
    last = {c: ps.last_close for c, ps in universe.series_bulk(conn, ["2330", "3024"]).items()}
    tsmc_value, other_value = 1000 * last["2330"], 2000 * last["3024"]
    value = tsmc_value + other_value
    total = fp.sections["holdings"]["total"]
    assert (total["n_priced"], total["n_costed"], total["cost_value"]) == (2, 1, 90000.0)
    assert total["costed_value"] == pytest.approx(tsmc_value) and total["pnl"] == pytest.approx(tsmc_value - 90000)
    q3 = next(f.text for f in fp.facts if f.text.startswith("[持股合計]"))
    assert q3.startswith(f"[持股合計] 2 檔，市值合計 {value:,.0f} 元；其中有填買進成本的 1 檔市值 {tsmc_value:,.0f} 元、"
                         f"成本 90,000 元，未實現損益 {tsmc_value - 90000:+,.0f} 元（{tsmc_value / 90000 - 1:+.1%}），"
                         "另外 1 檔沒有填成本、不計入損益；市值最大的是 ")
    rows = {t["code"]: t for t in fp.targets}
    assert "cost" in rows["2330"]["levels"] and "cost" not in rows["3024"]["levels"]

    md = render(cfg, fp, out, None, validate(out, fp), dry_run=False)
    part = md.split("## 我的持股")[1].split("## 逐檔說明")[0]
    assert "另外 1 檔沒有填成本、不計入損益。損益只算價差，沒有算手續費、證交稅，也沒有算持有期間領到的股利。\n" in part
    assert "沒有填買進成本的持股只列市值與占比" in part
    # 有任何一檔填了成本就列出成本與損益欄；沒填的那一檔留空
    assert "| 標的 | 股數 | 每股成本 | 現價 | 市值 | 未實現損益 | 報酬 | 占比 | AI 評估 |" in part
    line = next(x for x in part.splitlines() if x.startswith("| [3024 合成24"))
    assert line.startswith(f"| [3024 合成24](#t-3024) | 2,000 | — | {last['3024']:.2f} | {other_value:,.0f} | — | — | "
                           f"{other_value / value:.1%} | ")
