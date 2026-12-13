"""新聞與輿論（2026-12-11 加入）：股票名稱比對、例行公告過濾、交給 AI 的事實與檢查、月資料因子的週序列，
以及中央社、重大訊息、國發會、NOAA 四個來源的解析。全部用合成資料，不連網。"""

import io
import zipfile
from datetime import date

import pandas as pd
import pytest

from conftest import with_local
from test_journal_e2e import AS_OF, global_output_for, populate
from twanalyst import factpack, news, screen, sensitivity, store
from twanalyst.sources import cna, mops, ndc, noaa
from twanalyst.synthesize import global_schema
from twanalyst.validate import validate


# ---------- 比對標題裡提到的股票 ----------

def test_stock_matcher():
    m = news.StockMatcher({"2618": ["長榮航"], "2603": ["長榮"], "3443": ["創意"], "1303": ["南亞"],
                           "2330": ["台積電", "TSMC"], "8086": ["宏捷科"], "2027": ["大成鋼"]},
                          {"創意": ["創意電子"], "南亞": ["南亞塑膠"], "宏捷科": []})
    # 像年份的代號只認名稱（2026-12-11 實際遇到「2027學年」被當成大成鋼）
    assert m.find("某國2027學年起實施新課綱（測試標題）") == [] and m.find("大成鋼（2027）") == ["2027"]
    assert m.find("長榮航第三季獲利") == ["2618"]                        # 長的優先：不會同時算成長榮
    assert m.find("長榮、長榮航同步上漲") == ["2603", "2618"]
    assert m.find("文化創意產業") == [] and m.find("創意電子法說") == ["3443"]   # 容易混淆的簡稱改用全名比對
    assert m.find("南亞地區需求") == [] and m.find("南亞塑膠調漲報價") == ["1303"]
    assert m.find("宏捷科營收") == [] and m.find("8086 宏捷科") == ["8086"]      # 空清單：只認代號
    assert m.find("TSMC（2330）、台積電") == ["2330"]                            # 同一檔只算一次
    # 代號要像獨立的一個詞；後面接點數、金額等單位的不算；不在名單裡的代號不算
    assert m.find("加權指數 2330點") == [] and m.find("每股 2603元") == [] and m.find("A2330") == []
    assert m.find("2330.TW 與 2618") == ["2330", "2618"] and m.find("1101 台泥") == []


def test_routine_announcements_and_times():
    r = news.DEFAULT_ROUTINE
    assert news.is_routine("公告本公司115年11月份自結合併營收", r) and news.is_routine("本公司受邀參加法人說明會", r)
    assert news.is_routine("代子公司公告資金貸與達應公告標準", r)
    assert news.is_routine("本公司有價證券近期多次達公布注意交易資訊標準，故公告相關訊息", r)
    assert news.is_routine("本公司有價證券近期股價異常，故公告相關訊息", r)
    assert not news.is_routine("代子公司公告取得機器設備", r) and not news.is_routine("澄清媒體報導", r)
    assert news.taipei_time("20261210T231000Z") == "2026-12-11 07:10"
    assert news.taipei_time(None) == news.taipei_time("壞掉的") == "—"


# ---------- 交給 AI 的事實 ----------

def collector():
    facts = []

    def add(prefix, cat, text, code=None):
        fid = f"{prefix}{sum(f['id'][0] == prefix for f in facts) + 1}"
        facts.append({"id": fid, "cat": cat, "text": text, "code": code})
        return fid

    return facts, add


def test_global_facts(conn, cfg):
    populate(conn, cfg)  # 中央社 2 則（台積電、關稅）、台積電重大訊息 2 則（1 則例行）、PTT 兩天
    # 同一天同主旨的兩則公告（分批取得設備）：合併成一項
    store.upsert_announcements(conn, [{"code": "2330", "ann_date": "2026-12-07", "ann_time": t, "subject": "取得營業用機器設備（測試）",
                                       "name": "台積電", "market": "twse"} for t in ("090000", "100000")])
    conn.commit()
    facts, add = collector()
    out = news.global_facts(conn, cfg, AS_OF, add)
    text = {f["id"]: f["text"] for f in facts}
    assert list(text) == ["N1", "H1", "H2", "B1", "B2", "R1", "R2"]
    assert "最近 7 天收到的中央社新聞標題 2 則" in text["N1"] and "2330 台積電 1 則" in text["N1"]
    # 提到股票的標題在前，和關鍵詞有關的在後；都標示中央社與分類、台北時間
    assert text["H1"] == "[中央社｜產經] 2026-12-08 09:00：台積電擴充先進製程產能（測試標題）（提到：2330 台積電）"
    assert text["H2"] == "[中央社｜國際] 2026-12-08 07:00：美國宣布新一輪關稅措施（測試標題）（關鍵詞：關稅）"
    # 例行的自結營收不列
    assert "非例行公告的 1 檔" in text["B1"] and "1 則不列" in text["B1"]
    # 2026-12-13 起：公告的「說明」欄摘錄接在主旨後面（沒有說明的那兩則不加）；總覽那一筆說明〔說明：…〕是什麼
    assert text["B2"] == ("[重大訊息] 2330 台積電：3 則非例行公告：12-08 代子公司公告取得機器設備（測試）〔說明：測試〕；"
                          "12-07 取得營業用機器設備（測試）（2 則）")
    assert "〔說明：…〕是公告「說明」欄的原文摘錄" in text["B1"]
    # PTT 只有篇數
    assert "2026-12-07～2026-12-08（2 天" in text["R1"] and "共 620 篇" in text["R1"] and "還沒有更早的資料" in text["R1"]
    assert text["R2"] == ("[PTT 股票板] 2330 台積電：2026-12-07～2026-12-08 標題提到的有 27 篇"
                          "（其中「[標的]」文標示看多 1 篇、看空 0 篇）")
    assert [f["code"] for f in facts if f["id"] in ("B2", "R2")] == ["2330", "2330"]
    assert out["news_by_code"] == {"2330": ["H1", "B2", "R2"]}
    assert out["news_stocks"] == [{"code": "2330", "name": "台積電", "fact_ids": ["H1", "B2", "R2"]}]

    # PTT 關掉：沒有 R 事實
    facts, add = collector()
    off = news.global_facts(conn, with_local(cfg, "settings", "ptt: {enabled: false}\n"), AS_OF, add)
    assert off["ptt"] is None and [f["id"] for f in facts] == ["N1", "H1", "H2", "B1", "B2"]
    # 七天之後：全部過期，沒有可以表態的股票
    facts, add = collector()
    late = news.global_facts(conn, cfg, date(2026, 12, 20), add)
    assert facts == [] and late["news_stocks"] == [] and late["ptt"] is None


def test_announcement_note_keeps_what_the_ai_asked_for(conn, cfg):
    # 2026-12-12 的週報裡 AI 列的資料缺口：「公司澄清媒體報導，但沒有被澄清的報導內容」「受裁罰，但沒有原因」——內容就在說明欄
    clarify = ("1.事實發生日:115/12/10 2.公司名稱:測試公司 3.與公司關係(請輸入本公司或子公司):本公司 4.相互持股比例:不適用 "
               "5.傳播媒體名稱:某報 6.報導內容:報載本公司明年將調降資本支出三成。 "
               "7.發生緣由:本公司未曾對外發布相關資訊，資本支出規劃以公開資訊觀測站公告為準。 8.因應措施:無 9.其他應敘明事項:無")
    note = news.announcement_note(clarify, 200)
    assert note == ("傳播媒體名稱：某報；報導內容：報載本公司明年將調降資本支出三成。；"
                    "發生緣由：本公司未曾對外發布相關資訊，資本支出規劃以公開資訊觀測站公告為準。")
    # 表頭欄位（日期、公司名稱、關係、持股）與「無／不適用」的欄位不摘；太長就截斷
    assert "公司名稱" not in note and "因應措施" not in note and "115/12/10" not in note
    assert news.announcement_note(clarify, 20) == "傳播媒體名稱：某報；報導內容：報載本公…" and len(news.announcement_note(clarify, 20)) == 20
    # 內文裡的小數（1.5 億元）不會被當成欄位編號；沒有編號的內文照原樣
    fine = "1.事實發生日:115/12/09 2.發生緣由:主管機關裁處罰鍰新台幣 1.5 億元，因未依規定申報。 3.因應措施:依規定繳納並改善"
    assert news.announcement_note(fine, 200) == "發生緣由：主管機關裁處罰鍰新台幣 1.5 億元，因未依規定申報。；因應措施：依規定繳納並改善"
    assert news.announcement_note("公司說明  如下：沒有編號的內文", 200) == "公司說明 如下：沒有編號的內文"
    assert news.announcement_note(None, 200) == news.announcement_note("  ", 200) == news.announcement_note(clarify, 0) == ""

    # 接進事實：澄清公告的報導內容與公司的回應都在；設定成 0 就不摘
    store.upsert_announcements(conn, [{"code": "2330", "ann_date": "2026-12-08", "ann_time": "190000", "subject": "澄清媒體報導（測試）",
                                       "name": "台積電", "market": "twse", "body": clarify}])
    conn.commit()
    facts, add = collector()
    news.global_facts(conn, cfg, AS_OF, add)
    b = next(f["text"] for f in facts if f["id"] == "B2")
    assert "12-08 澄清媒體報導（測試）〔說明：傳播媒體名稱：某報；報導內容：報載本公司明年將調降資本支出三成。；發生緣由：" in b
    facts, add = collector()
    news.global_facts(conn, with_local(cfg, "settings", "news: {announce_body_chars: 0}\n"), AS_OF, add)
    assert not any("〔說明" in f["text"] or "說明」欄" in f["text"] for f in facts)


def test_stock_news_is_checked_and_only_cited_entries_count(conn, cfg):
    populate(conn, cfg)
    fp = factpack.build_global(conn, cfg, AS_OF, None)
    assert any(f.text.startswith("[國發會] 景氣指標") for f in fp.facts)
    assert any(f.text.startswith("[NOAA] 聖嬰指數 ONI") for f in fp.facts)
    prompt = fp.prompt_global()
    assert [s["code"] for s in prompt["news_stocks"]] == ["2330"]
    view = global_output_for(prompt)
    assert validate(view, fp).ok and screen.outlook_from(view, fp.sections["news_by_code"]).stocks == {"2330": 0.5}
    h = prompt["news_stocks"][0]["fact_ids"][0]
    bad = dict(view, stock_news=[
        {"code": "2317", "stance": "favor", "confidence": 0.5, "reason": "測試", "fact_ids": [h]},     # 不在清單裡
        {"code": "2330", "stance": "favor", "confidence": 0.5, "reason": "測試", "fact_ids": ["M1"]},  # 沒引用相關事實
    ])
    errors = validate(bad, fp).errors
    assert any(e.startswith("新聞輿論 2317：不在可以表態的清單裡") for e in errors)
    assert any(e.startswith("新聞輿論 2330：沒有引用提到這檔的") for e in errors)
    assert screen.outlook_from(bad, fp.sections["news_by_code"]).stocks == {}  # 兩筆都不放進篩選分數

    schema = global_schema(["nasdaq"], ["半導體業"], ["2330", "2317"])
    item = schema["properties"]["stock_news"]["items"]
    # 代號不寫成 enum（2026-12-13：定義太大會被 API 整個拒絕）；不在清單裡的代號由上面那兩道檢查擋下
    code = item["properties"]["code"]
    assert "enum" not in code and code["type"] == "string" and "news_stocks 清單裡的股票代號" in code["description"]
    assert item["properties"]["stance"]["enum"] == ["favor", "avoid"]
    assert "stock_news" not in global_schema(["nasdaq"], ["半導體業"])["properties"]  # 沒有可以表態的股票：不問


# ---------- 月資料因子 ----------

def test_monthly_factor_is_carried_forward_to_the_latest_week(conn, cfg):
    f = cfg.factors["ndc_score"]
    assert f.ffill and (f.source, f.series, f.transform) == ("ndc", "score", "diff")
    store.upsert_series(conn, "ndc", "score", [("2026-10-01", 30.0), ("2026-11-01", 32.0), ("2026-12-01", 29.0)])
    conn.commit()
    x, last = sensitivity.factor_data(conn, f, date(2026, 12, 16))
    # 每週五一筆，延伸到 12-16 之前的最後一個週五；只有公布那一週有變化，其他週是 0
    assert x.index[-1] == pd.Timestamp("2026-12-11") and len(x) == 10 and last == "2026-12-01"
    moved = {pd.Timestamp("2026-11-06"): 2.0, pd.Timestamp("2026-12-04"): -3.0}
    assert all(x[d] == v for d, v in moved.items()) and (x.drop(list(moved)) == 0).all()
    # 不延伸的話，最近一週沒有值，和其他因子對齊時會把所有因子的最近幾週一起丟掉
    assert sensitivity.factor_weekly(conn, f, date(2026, 12, 4)).index[-1] == pd.Timestamp("2026-12-04")


# ---------- 來源的解析 ----------

RSS = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel><title>中央社 產經</title>
<item><title>  台積電 擴產  </title><link>https://www.cna.com.tw/news/afe/202612110001.aspx</link>
<description>（中央社記者台北11日電）導言內容。</description><pubDate>Fri, 11 Dec 2026 09:16:10 +0800</pubDate></item>
<item><title>別站的文章</title><link>https://example.com/x</link><pubDate>Fri, 11 Dec 2026 09:00:00 +0800</pubDate></item>
<item><title>沒有時間</title><link>https://www.cna.com.tw/news/afe/202612110002.aspx</link></item>
</channel></rss>"""


def test_cna_feed():
    rows = cna.parse_feed(RSS.encode("utf-8"), "finance", "2026-12-11T01:20:00+00:00")
    assert [r["title"] for r in rows] == ["台積電 擴產", "沒有時間"]   # 不是中央社網址的不收
    assert rows[0]["seendate"] == "20261211T011610Z" and rows[1]["seendate"] is None
    assert (rows[0]["theme"], rows[0]["category"], rows[0]["domain"]) == ("cna", "finance", "cna.com.tw")
    assert rows[0]["summary"] == "（中央社記者台北11日電）導言內容。"
    with pytest.raises(ValueError):
        cna.parse_feed('<?xml version="1.0"?><!DOCTYPE rss [<!ENTITY x "y">]><rss/>', "finance", "")


def test_announcements():
    recs = [{"出表日期": "1151211", "發言日期": "1151210", "發言時間": "173005", "公司代號": "2330", "公司名稱": "台積電",
             "主旨 ": "本公司代子公司公告取得  機器設備", "符合條款": "第20款", "事實發生日": "1151210", "說明": "1.內容"},
            {"發言日期": "1151210", "公司代號": "", "主旨 ": "沒有代號"},
            {"SecuritiesCompanyCode": "6488", "CompanyName": "環球晶", "發言日期": "115/12/09", "發言時間": "90000",
             "主旨": "澄清媒體報導"}]
    rows = mops.parse(recs, "twse", "t")
    assert [(r["code"], r["ann_date"], r["ann_time"]) for r in rows] == [("2330", "2026-12-10", "173005"),
                                                                         ("6488", "2026-12-09", "090000")]
    assert rows[0]["subject"] == "本公司代子公司公告取得 機器設備" and rows[0]["name"] == "台積電"
    assert rows[0]["fact_date"] == "2026-12-10" and rows[1]["name"] == "環球晶" and rows[1]["fact_date"] is None


def test_ndc_zip():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("schema-景氣指標與燈號.csv", "欄位,說明\n")
        z.writestr("景氣指標與燈號.csv", "﻿" + "\n".join([
            "Date,領先指標綜合指數,景氣對策信號綜合分數,外銷訂單動向指數(以家數計),其他欄",
            "202609,101.5,31,55.2,x", "202610,102.0,33,,x", "說明,,,,"]))
    assert ndc.parse_zip(buf.getvalue()) == {"leading": [("2026-11-01", 101.5), ("2026-12-01", 102.0)],
                                             "score": [("2026-11-01", 31.0), ("2026-12-01", 33.0)],
                                             "export_orders": [("2026-11-01", 55.2)]}
    assert ndc.stored_date("202611") == "2027-01-01" and ndc.data_month("2027-01-01") == "2026-11"
    meta = {"result": {"distribution": [{"resourceFormat": "CSV", "resourceDownloadUrl": "a"},
                                        {"resourceFormat": "ZIP", "resourceDownloadUrl": "b"}]}}
    assert ndc.download_url(meta) == "b"
    with pytest.raises(ValueError):
        ndc.download_url({"result": {"distribution": []}})


def test_noaa_oni():
    text = "   SEAS  YR   TOTAL   ANOM\n   DJF 1950   24.72   -1.53\n   NDJ 2025   26.10   -0.42\n   SON 2026   29.44    2.73\n"
    assert noaa.parse(text) == [("1950-03-01", -1.53), ("2026-02-01", -0.42), ("2026-12-01", 2.73)]
    assert noaa.season_label("2026-02-01") == "NDJ 2025" and noaa.season_text("2026-02-01") == "NDJ 2025（2025/11～2026/01）"
    assert noaa.season_text("2026-12-01") == "SON 2026（2026/09～2026/11）"
