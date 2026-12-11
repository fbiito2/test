"""市場關注度：成交占比的百分位、起始日、產業與題材的狀態，以及它在事實包、報告、圖表與命令列裡的樣子。全部離線、合成資料。"""

import re

import numpy as np
import pandas as pd
import pytest

from conftest import with_local
from test_journal_e2e import AS_OF, _argv, full_report, populate, populate_universe
from twanalyst import attention, charts, cli, factpack, screen, store, webpage
from twanalyst.config import ConfigError, parse_groups
from twanalyst.report import render

ST = {"window": 252, "smooth": 5, "hot": 0.9, "min_days": 120, "new_days": 5}
# 丁產業的前五家（3004、3008、3012、3016、3020）放量；題材名單裡四家在放量、一家平常、一家不在篩選名單、一家重複
GROUPS = ('groups:\n'
          '  - {key: demo, label: "示範題材", stocks: ["3004", "3008", "3012", "3016", "3001", "9999", "3004"], note: "測試用的名單"}\n'
          '  - {key: tiny, label: "太小的題材", stocks: ["3002", "8888"]}\n')
HOLDINGS = 'holdings:\n  - {code: "3004", shares: 1000, cost: 40.0}\n  - {code: "2330", shares: 1000}\n'


@pytest.fixture
def db(conn, cfg):
    """丁產業五家最後 8 個交易日放量；乙產業的 3002 只放量最後 3 天（剛開始異常活躍）。"""
    populate(conn, cfg)
    populate_universe(conn, cfg, surge="丁產業")
    conn.execute("UPDATE universe_prices SET value=value*10 WHERE code=? AND date>=?", ("3002", "2026-12-04"))
    conn.commit()
    return conn


def test_binom_tail():
    assert attention.binom_tail(0, 5, 0.2) == 1.0 and attention.binom_tail(6, 5, 0.2) == 0.0
    assert attention.binom_tail(1, 5, 0.0) == 0.0 and attention.binom_tail(1, 5, 1.0) == 1.0
    assert attention.binom_tail(1, 10, 0.2) == pytest.approx(1 - 0.8 ** 10)
    assert attention.binom_tail(5, 5, 0.5) == pytest.approx(0.5 ** 5)
    # 11 檔裡 5 檔、全部成員 19%：湊巧的機率不到 5%；4 檔就超過了
    assert attention.binom_tail(5, 11, 0.19) < 0.05 < attention.binom_tail(4, 11, 0.19)


def test_run_start_bridges_short_dips():
    t, f = True, False
    assert attention.run_start([], []) is None
    assert attention.run_start([t, t, f], [t, t, t]) is None                      # 今天不算，就沒有這一段
    assert attention.run_start([f, f, t, t], [f, f, t, t]) == (2, False)
    assert attention.run_start([f, t, f, t], [f, t, t, t]) == (1, False)          # 中間回落但還在寬鬆的門檻內：同一段
    assert attention.run_start([f, t, f, t], [f, t, f, t]) == (3, False)          # 掉出寬鬆的門檻：重新起算
    assert attention.run_start([f, f, t], [t, t, t]) == (2, True)                 # 起點是第一個達標的日子；一路走到開頭
    assert attention.run_start([t, t, t], [t, t, t]) == (0, True)


def test_stage_of():
    assert attention.stage_of(True, False, 0.6, 0.1) == "hot" and attention.stage_of(True, True, 0.5, 0.9) == "hot"
    assert attention.stage_of(True, False, 0.4, 0.2) == "rising"
    assert attention.stage_of(True, True, 0.3, 0.3) == "elevated" and attention.stage_of(True, False, 0.3, None) == "elevated"
    assert attention.stage_of(False, True, 0.1, 0.4) == "cooling" and attention.stage_of(False, False, 0.1, 0.1) == "normal"


def frame(n: int = 300) -> pd.DataFrame:
    days = pd.bdate_range("2025-10-01", periods=n)
    return pd.DataFrame({"A": 100.0, "B": 300.0, "C": 600.0}, index=days)


def test_measure_ranks_each_stock_against_its_own_history():
    v = frame()
    v.iloc[-10:, 0] *= 5            # A 最後十天放量
    v.iloc[:200, 2] = np.nan        # C 只有一百天的歷史
    pct, total = attention.measure(v, ST)
    assert total.iloc[-1] == 100 * 5 + 300 + 600
    assert pct["A"].iloc[-1] >= 0.9 and pct["B"].iloc[-1] < 0.1     # 別人放量，B 的占比掉到自己一年來最低
    assert pct["C"].iloc[:-1].isna().all() or pct["C"].iloc[-1] is not None
    assert pct["C"].notna().sum() == 0                              # 歷史不到 min_days：不判斷
    # 占比完全沒變的日子同名次（不讓浮點誤差決定），落在中間
    flat, _ = attention.measure(frame(), ST)
    assert flat.iloc[-1].between(0.45, 0.55).all()


def test_marketwide_surge_is_not_attention():
    v = frame()
    v.iloc[-10:] *= 3               # 全部一起放量三倍：占比沒變，沒有誰特別被注意
    pct, _ = attention.measure(v, ST)
    assert (pct.iloc[-1] < 0.9).all()


def test_incomplete_days_are_left_out():
    v = pd.DataFrame(1.0, index=pd.bdate_range("2026-01-01", periods=80), columns=[f"S{i}" for i in range(10)])
    v.iloc[-1, :5] = np.nan         # 最後一天只有一半的股票有資料
    v.iloc[10, 0] = np.nan          # 少一檔不算缺
    ok = attention.complete_days(v)
    assert not ok.iloc[-1] and ok.iloc[:-1].all()


def test_parse_groups():
    warns: list[str] = []
    groups = parse_groups([{"key": "a", "label": "甲", "stocks": ["2330", "2454", "2330"], "note": " 出處  一 ", "theme": "x"},
                           {"key": "b", "stocks": ["0050"], "theme": "ai_semis"}], {"ai_semis"}, warns)
    assert [(g.key, g.label, g.stocks, g.note, g.theme) for g in groups] == [
        ("a", "甲", ("2330", "2454"), "出處 一", ""), ("b", "b", ("0050",), "", "ai_semis")]
    assert warns == ["groups a：主題 x 不在 themes.yaml 中，已忽略"]
    assert parse_groups(None, set(), []) == []
    for bad, msg in (({"groups": 1}, "必須是清單"), ([{"label": "沒有 key"}], "每筆要寫成"),
                     ([{"key": "a", "stocks": []}], "至少一個"), ([{"key": "a", "stocks": [2330]}], "必須加引號"),
                     ([{"key": "a", "stocks": ["1"]}, {"key": "a", "stocks": ["2"]}], "重複")):
        with pytest.raises(ConfigError, match=msg):
            parse_groups(bad, set(), [])


def test_groups_file_is_loaded(cfg):
    assert cfg.groups == []
    loaded = with_local(cfg, "groups", GROUPS)
    assert [(g.key, len(g.stocks)) for g in loaded.groups] == [("demo", 6), ("tiny", 2)]


def test_surging_industry_and_group(db, cfg):
    cfg = with_local(cfg, "groups", GROUPS)
    att = attention.build(db, cfg, screen.prepare(db, cfg, AS_OF))
    assert att["ready"] and att["as_of"] == "2026-12-08" and att["ago"] == "2026-11-10" and att["warnings"] == []
    assert att["base"]["n"] == 24 and att["base"]["n_active"] == 6 and att["base"]["active_4w"] == 0.0
    assert "2330" not in att["stocks"]                      # 只有 25 天的成交金額：不判斷
    assert len(att["days"]) == attention.SPARK_DAYS == len(att["base"]["series"])

    ind = {g["label"]: g for g in att["industries"]}
    assert [g["label"] for g in att["industries"]][0] == "丁產業" and set(ind) == {"甲產業", "乙產業", "丙產業", "丁產業"}
    d = ind["丁產業"]
    assert (d["stage"], d["n"], d["n_active"], d["n_active_4w"], d["since"], d["open"]) == ("hot", 6, 5, 0, "2026-12-01", False)
    assert d["p"] == pytest.approx(attention.binom_tail(5, 6, 0.25)) and d["p"] < 0.05
    assert d["first"] == {"code": "3004", "name": "合成04", "since": "2026-12-01", "open": False}
    assert d["share"] > 3 * d["share_4w"] and d["share_pct"] > 0.95 and d["series"][-1] == pytest.approx(5 / 6, abs=1e-3)
    # 乙產業只有一檔剛開始放量：不算
    assert (ind["乙產業"]["stage"], ind["乙產業"]["n_active"], ind["乙產業"]["since"]) == ("normal", 1, None)

    demo, tiny = att["groups"]
    assert (demo["stage"], demo["n_listed"], demo["n"], demo["n_active"], demo["since"]) == ("hot", 6, 5, 4, "2026-12-01")
    assert demo["codes"] == ["3004", "3008", "3012", "3016", "3001"] and demo["missing"] == ["9999"]
    assert (tiny["stage"], tiny["n"], tiny["missing"], tiny["since"]) == (None, 1, ["8888"], None)

    s = att["stocks"]
    assert s["3004"]["active"] and s["3004"]["since"] == "2026-12-01" and not s["3004"]["new"] and s["3004"]["ratio"] > 3
    assert s["3004"]["name"] == "合成04" and s["3004"]["industry"] == "丁產業"      # 題材裡的股票附上名稱與漲跌
    assert not s["3001"]["active"] and "since" not in s["3001"] and s["3001"]["pct"] < 0.1
    assert s["3002"]["new"] and s["3002"]["since"] == "2026-12-08"
    assert att["new"] == ["3002"] and att["n_new"] == 1

    # 文字
    assert "可以判斷的 24 檔裡有 6 檔（25%）異常活躍，20 個交易日前（2026-11-10）是 0%" in attention.summary_text(att)
    text = attention.group_text(demo, att)
    assert text.startswith("[關注度｜題材] 示範題材（使用者設定的 6 檔名單；測試用的名單）：可以判斷的 5 檔裡 4 檔異常活躍（80%；4 週前 0 檔）")
    assert "狀態：高度關注，整組從 2026-12-01 起明顯偏高；最早開始的是 合成04(3004)，2026-12-01 起" in text
    assert text.endswith("沒有納入：9999")
    assert "不到 3 檔，無法判斷" in attention.group_text(tiny, att)
    assert attention.new_text(att).startswith("[關注度] 最近 5 個交易日才開始異常活躍的有 1 檔；") and "合成02(3002，乙產業)" in attention.new_text(att)
    assert attention.groups_of(att) == {c: ["示範題材"] for c in demo["codes"]} | {"3002": ["太小的題材"]}


def test_facts_reach_both_ai_calls(db, cfg):
    cfg = with_local(with_local(cfg, "groups", GROUPS), "holdings", HOLDINGS)
    fp, out = full_report(db, cfg)
    att = fp.sections["attention"]
    a = [f for f in fp.facts if f.cat == "attention"]
    assert all(f.id.startswith("A") for f in a) and "warnings" not in att
    glob = [f for f in a if f.stage == "global"]
    # 摘要、兩個題材、一個明顯偏高的產業、剛開始的股票；平常範圍的產業不佔事實
    assert [f.id for f in glob] == ["A1", "A2", "A3", "A4", "A5"] == [att["id"], att["groups"][0]["id"], att["groups"][1]["id"],
                                                                      att["industries"][0]["id"], att["new_id"]]
    assert glob[3].text.startswith("[關注度｜產業] 丁產業：") and all("id" not in g for g in att["industries"][1:])
    sent = {f["id"] for f in fp.prompt_global()["facts"]}
    assert {f.id for f in glob} <= sent and not {f.id for f in a if f.stage == "stock"} & sent

    rows = {t["code"]: t for t in fp.targets}
    by_code = {f.code: f for f in a if f.stage == "stock"}
    # 持股 3004：異常活躍、在題材名單裡；相關事實連到題材與所屬產業
    held = by_code["3004"]
    assert "屬於異常活躍（2026-12-01 起）" in held.text and held.text.endswith("在使用者追蹤的題材名單裡：示範題材")
    assert {held.id, "A2", "A4"} <= set(rows["3004"]["related_fact_ids"])
    assert rows["3004"]["attention"] == {"pct": att["stocks"]["3004"]["pct"], "active": True,
                                         "ratio": att["stocks"]["3004"]["ratio"], "since": "2026-12-01", "open": False}
    # 候選：異常活躍的才有逐檔事實；同產業但平常的 3024 只連到產業那一筆
    assert rows["3008"]["role"] == "candidate" and "3008" in by_code
    assert rows["3024"]["role"] == "candidate" and "3024" not in by_code and "A4" in rows["3024"]["related_fact_ids"]
    assert "2330" not in by_code and "attention" not in rows["2330"]      # 歷史太短：沒有這筆
    # 第二次呼叫看得到全部的關注度事實，以及逐檔列為相關的每一筆
    second = {f["id"] for f in fp.prompt_stocks(out)["facts"]}
    assert {f.id for f in a} <= second
    assert {fid for t in fp.targets for fid in t["related_fact_ids"]} <= second


def test_report_section_and_tilt_column(db, cfg):
    cfg = with_local(with_local(cfg, "groups", GROUPS), "holdings", HOLDINGS)
    fp, out = full_report(db, cfg)
    assert out["industry_tilts"][0]["industry"] == "丁產業"
    text = render(cfg, fp, out, None, None, dry_run=False)
    # 依據在前、結論在後（2026-12-11 起）：全球情勢 → 市場關注度 → 持股
    assert text.index("## 全球情勢") < text.index("## 市場關注度（產業與題材）") < text.index("## 我的持股")
    # 持股表多兩欄：AI 判斷的全球情勢方向、程式算的關注度狀態；各檔段落是兩項依據的全文，再接動作的理由
    mine = text.split("## 我的持股")[1].split("## 逐檔說明")[0]
    assert "| 全球情勢 | 市場關注度 |" in mine
    hot = next(line for line in mine.splitlines() if line.startswith("| [3004 "))
    assert "| 有利 | 異常活躍（2026-12-01 起） |" in hot
    assert "| 有利 | — |" in next(line for line in mine.splitlines() if line.startswith("| [2330 "))  # 不在篩選名單內，沒有關注度
    assert "**全球情勢的影響（有利）：** 測試：全球情勢對 2330 有利 〔[" in mine
    assert "**市場關注度：** 測試：2330 的關注度 〔[A" in mine and "**動作的理由：** 測試理由" in mine
    sec = text.split("## 市場關注度（產業與題材）")[1].split("\n## ")[0]
    assert "到 2026-12-08，可以判斷的 24 檔裡有 6 檔（25%）異常活躍，4 週前（2026-11-10）是 0%" in sec
    assert "<!-- chart:attention -->" in sec and "<!-- chart:attrend -->" in sec
    assert ("| 題材｜示範題材 | 高度關注 | 4／5 檔 | 0／5 檔 |" in sec and "| 題材｜太小的題材 | 檔數太少 | 1／1 檔 | 0／1 檔 |" in sec
            and "| 丁產業 | 高度關注 | 5／6 檔 | 0／6 檔 |" in sec)
    assert "| 丁產業 | 高度關注 | 5／6 檔 | 0／6 檔 | 2026-12-01 起 | 3004 合成04（2026-12-01 起） |" in sec
    assert "<details><summary>其餘 3 個產業（在平常範圍）</summary>" in sec and "| 乙產業 | 1／6 檔 |" in sec
    # 占成交金額與它在這組自己過去一年的百分位：放量的產業排到最高一段，被擠掉占比的產業排到最低
    assert "| 占成交金額 | 占比百分位 |" in sec and "資金集中在少數幾檔" in sec
    hot = next(line for line in sec.splitlines() if line.startswith("| 丁產業 |"))
    assert hot.endswith("| 34.29%（4 週前 6.06%） | 99 | +4.1% | — | [A4](#fact-A4) |")
    assert "| 4.06%（4 週前 6.15%） | 0 |" in next(line for line in sec.splitlines() if line.startswith("| 甲產業 |"))
    demo = sec.split("### 題材：示範題材")[1].split("### ")[0]
    assert "你設定的 6 檔名單（測試用的名單）。目前 5 檔裡 4 檔異常活躍，狀態：高度關注，整組從 2026-12-01 起明顯偏高。" in demo
    assert "名單裡 1 檔不在篩選名單內或歷史不夠長，沒有納入：9999。" in demo
    listed = re.findall(r"^\| (\d{4}) 合成\d+ \| (\S+) \| (\d+) \|", demo, re.M)
    assert [c for c, _, _ in listed] == ["3004", "3008", "3012", "3016", "3001"]      # 異常活躍的在前，平常的在後
    assert "無法判斷整組的狀態" in sec.split("### 題材：太小的題材")[1].split("### ")[0]
    fresh = sec.split("### 剛開始異常活躍的股票")[1]
    assert "最近 5 個交易日才開始異常活躍的有 1 檔（[A5](#fact-A5)）" in fresh and "| 3002 合成02 | 乙產業 |" in fresh
    assert "不是預測" in fresh
    # 產業傾向表多一欄：程式算的關注度
    tilt = text.split("## 因子展望、產業傾向與新聞輿論")[1].split("\n## ")[0]
    assert "| 產業 | 看法 | 信心 | 市場關注度 | 理由 | 依據 |" in tilt
    assert "| 丁產業 | 看好 | 0.50 | 高度關注（5／6 檔異常活躍） |" in tilt and "不是 AI 的判斷" in tilt
    # 逐檔說明：異常活躍的標了起始日
    assert "成交異常活躍（2026-12-01 起）" in text.split("## 逐檔說明")[1]
    # 網頁版：狀態、計數與起始日各自不拆成兩行
    page = webpage.build(text)
    assert all(f'<td class="nw">{cell}</td>' in page
               for cell in ("高度關注", "檔數太少", "5／6 檔", "2026-12-01 起", "34.29%（4 週前 6.06%）"))
    # dry-run 也有這一段
    dry = render(cfg, fp, None, None, None, dry_run=True)
    assert "## 市場關注度（產業與題材）" in dry and "| 丁產業 | 高度關注 |" in dry


def test_charts(db, cfg):
    cfg = with_local(cfg, "groups", GROUPS)
    fp, out = full_report(db, cfg)
    dots = charts.attention(fp)
    names = re.findall(r'<div class="db-name">(.*?)</div>', dots)
    assert names == ["<b>題材</b> 示範題材", "丁產業", "乙產業", "丙產業", "甲產業"]      # 題材、明顯偏高的產業，再補平常的當對照
    assert dots.count('class="db-dot ') == 5 + 2 and dots.count('class="db-base"') == 5 + 1      # 每列一個點、一個圈；另有圖例
    assert dots.count('<i class="db-grid" style="left:25.00%">') == 5                              # 全部成員 25%
    assert 'style="left:80.00%"' in dots and "<b>80%</b> 高度關注" in dots and "<b>83%</b> 高度關注" in dots
    assert "示範題材：5 檔裡 4 檔異常活躍（80%），全部成員是 25%" in dots and "整組從 2026-12-01 起明顯偏高" in dots
    trend = charts.attention_trend(fp)
    assert trend.count('<div class="sp">') == 2 and trend.count('<polyline class="ln"') == 2
    assert trend.count('<line class="axis"') == 2 and "<b>4／5 檔</b>　12-01 起" in trend
    assert "最近 60 個交易日異常活躍的比例" in trend
    # 整頁：兩張圖都在「市場關注度」一節，頁首有捷徑
    html = webpage.build(render(cfg, fp, out, None, None, dry_run=False), charts.build_all(cfg, fp, out))
    assert '<h2 id="attention">' in html and '<a href="#attention">市場關注度</a>' in html
    assert html.index('<h2 id="global">') < html.index('<h2 id="attention">') < html.index('id="chart-attention"') < html.index(
        'id="chart-attrend"') < html.index('<h2 id="picks">')
    assert '<a href="#chart-attention">市場關注度</a><a href="#chart-attrend">關注度走勢</a>' in html
    # 沒有明顯偏高的產業或題材：走勢圖不畫，點圖只剩對照
    quiet = factpack.FactPack.from_json(fp.to_json())
    quiet.sections["attention"]["groups"] = []
    for g in quiet.sections["attention"]["industries"]:
        g["stage"] = "normal"
    assert charts.attention_trend(quiet) == "" and charts.attention(quiet).count('class="db-row"') == 4
    quiet.sections["attention"] = {"ready": False, "reason": "資料不足"}
    assert charts.attention(quiet) == charts.attention_trend(quiet) == ""
    del quiet.sections["attention"]      # 加入這一節之前存下來的報告
    assert charts.attention(quiet) == "" and "市場關注度" not in render(cfg, quiet, None, None, None, dry_run=True)


def test_disabled_or_not_enough_history(db, cfg):
    off = with_local(cfg, "settings", "attention: {enabled: false}\n")
    fp = factpack.build_global(db, off, AS_OF, screen.prepare(db, off, AS_OF))
    assert "attention" not in fp.sections and not [f for f in fp.facts if f.cat == "attention"]
    assert "市場關注度" not in render(off, fp, None, None, None, dry_run=True)

    short = with_local(cfg, "settings", "attention: {min_days: 5000}\n")
    fp = factpack.build_global(db, short, AS_OF, screen.prepare(db, short, AS_OF))
    att = fp.sections["attention"]
    assert not att["ready"] and "至少要 5005 個" in att["reason"] and not [f for f in fp.facts if f.cat == "attention"]
    text = render(short, fp, None, None, None, dry_run=True)
    assert "這次沒有算市場關注度：成交金額的歷史只有" in text

    # 最後一天只收到一部分股票：那天不用，並留下警示
    db.execute("DELETE FROM universe_prices WHERE date=? AND code>=?", ("2026-12-08", "3005"))
    db.commit()
    att = attention.build(db, cfg, screen.prepare(db, cfg, AS_OF))
    assert att["as_of"] == "2026-12-07" and len(att["warnings"]) == 1 and "2026-12-08" in att["warnings"][0]


def test_cli_prints_attention(cfg, monkeypatch, capsys):
    cfg = with_local(cfg, "groups", GROUPS)
    c = store.connect(cfg.database)
    populate(c, cfg)
    populate_universe(c, cfg, surge="丁產業")
    c.close()
    monkeypatch.setattr(cli, "taipei_today", lambda: AS_OF)
    assert cli.main(_argv(cfg, "attention")) == 0
    out = capsys.readouterr().out
    assert "[關注度｜題材] 示範題材" in out and "[關注度｜產業] 丁產業：可以判斷的 6 檔裡 5 檔異常活躍" in out
    assert "  3004 合成04：第 99 百分位，異常活躍（2026-12-01 起），近 5 日成交金額是近 60 日平均的" in out
    assert "  3001 合成01：第 " in out and "平常" in out
