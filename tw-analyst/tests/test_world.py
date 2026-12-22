"""官方政策聲明與全球事件（2026-12-13 加入）：六個來源的解析、寫成的事實、月指數因子的公布延遲。
全部用合成資料，不連網。

使用者：「我要的是由全球各情勢、政治、氣候、輿論、流行、科學等等全球的各項因數來判斷台灣股市」（不只財經）。"""

import json
from datetime import date, datetime, timedelta, timezone

import pandas as pd
import pytest

from test_journal_e2e import AS_OF, populate
from twanalyst import collect, factpack, report, sensitivity, store, world
from twanalyst.config import ConfigError, Factor
from twanalyst.context import Context
from twanalyst.sources import PartialFailure, arxiv, cbc, fed, gdacs, polymarket, usgs, who
from twanalyst.synthesize import GLOBAL_PREFIXES, SYSTEM_GLOBAL, SYSTEM_STOCKS

T = "2026-12-10T01:00:00+00:00"


def collector():
    facts = []

    def add(prefix, cat, text, code=None):
        fid = f"{prefix}{sum(f['id'][0] == prefix for f in facts) + 1}"
        facts.append({"id": fid, "cat": cat, "text": text, "code": code})
        return fid

    return facts, add


class Resp:
    def __init__(self, body):
        self.content = body if isinstance(body, bytes) else body.encode("utf-8")
        self.text = self.content.decode("latin-1")   # 模擬 requests 在沒有 charset 時用 ISO-8859-1 解

    def json(self):
        return json.loads(self.content.decode("utf-8"))


class Web:
    """假的 HTTP：網址（開頭比對）→ 內容；記下請求過的網址與參數。"""

    def __init__(self, pages: dict):
        self.pages = pages
        self.calls: list[tuple[str, dict]] = []

    def set_min_interval(self, host, seconds):
        pass

    def get(self, url, params=None, **kw):
        self.calls.append((url, dict(params or {})))
        for prefix, body in self.pages.items():
            if url.startswith(prefix):
                return Resp(body(params or {}) if callable(body) else body)
        raise RuntimeError(f"沒有準備這個網址：{url}")


def ctx_for(cfg, conn, web):
    logs: list[str] = []
    return Context(cfg=cfg, conn=conn, http=web, log=logs.append), logs


def ok_run(conn, source: str) -> None:
    store.record_run(conn, source, store.utcnow(), "ok", 1, "")


# ---------- 聯準會 ----------

FED_RSS = """<?xml version="1.0" encoding="UTF-8"?><rss version="2.0"><channel><title>FRB: Press Release - Monetary Policy</title>
<item><title><![CDATA[Federal Reserve issues FOMC statement]]></title>
<link><![CDATA[https://www.federalreserve.gov/newsevents/pressreleases/monetary20261209a.htm]]></link>
<pubDate>Wed, 09 Dec 2026 19:00:00 GMT</pubDate></item>
<item><title>Federal Reserve Board and Federal Open Market Committee release economic projections from the December 8-9 FOMC meeting</title>
<link>https://www.federalreserve.gov/newsevents/pressreleases/monetary20261209b.htm</link>
<pubDate>Wed, 09 Dec 2026 19:00:00 GMT</pubDate></item>
<item><title>Minutes of the Federal Open Market Committee, October 27-28, 2026</title>
<link>https://www.federalreserve.gov/newsevents/pressreleases/monetary20261118a.htm</link>
<pubDate>Wed, 18 Nov 2026 19:00:00 GMT</pubDate></item>
<item><title>Federal Reserve issues FOMC statement</title>
<link>https://www.federalreserve.gov/newsevents/pressreleases/monetary20261028a.htm</link>
<pubDate>Wed, 28 Oct 2026 18:00:00 GMT</pubDate></item>
<item><title>別的網站</title><link>https://example.com/x</link><pubDate>Wed, 09 Dec 2026 19:00:00 GMT</pubDate></item>
</channel></rss>"""

STATEMENT = """<html><body><div id="content"><div id="article"><div class="heading"><h3 class="title">Federal Reserve issues FOMC statement</h3></div>
<p class="releaseTime">For release at 2:00 p.m. EST</p><p>Share</p>
<p>The Committee decided to raise the target range for the federal funds rate by 1/4 percentage point to 4 to 4-1/4 percent.</p>
<p>Inflation remains elevated.</p>
<p>For media inquiries, please email media@example.gov or call 000-000-0000.</p>
<p><a href="/x.htm">Implementation Note issued December 9, 2026</a></p></div></div><div>Last Update: December 09, 2026</div></body></html>"""

OLD_STATEMENT = STATEMENT.replace("raise the target range for the federal funds rate by 1/4 percentage point to 4 to 4-1/4 percent",
                                  "maintain the target range for the federal funds rate at 3-3/4 to 4 percent")

SEP_RELEASE = '<html><body><div id="article"><a href="/monetarypolicy/fomcprojtabl20261209.htm">Projections (HTML)</a></div></body></html>'

SEP_TABLE = """<html><body><table>
<tr><th rowspan="2">Variable</th><th colspan="5">Median 1</th><th colspan="5">Central Tendency 2</th></tr>
<tr><th>2026</th><th>2027</th><th>2028</th><th>2029</th><th>Longer run</th><th>2026</th><th>2027</th><th>2028</th><th>2029</th><th>Longer run</th></tr>
<tr><th>Change in real GDP</th><td>2.9</td><td>2.5</td><td>2.2</td><td>2.3</td><td>2.2</td><td>2.8-3.0</td><td>2.2-2.6</td><td>2.0-2.4</td><td>2.0-2.4</td><td>2.0-2.3</td></tr>
<tr><th>September projection</th><td>2.3</td><td>2.4</td><td>2.2</td><td>2.1</td><td>2.0</td><td>x</td><td>x</td><td>x</td><td>x</td><td>x</td></tr>
<tr><th>Core PCE inflation 4</th><td>3.3</td><td>2.7</td><td>2.3</td><td>2.0</td><td></td><td>x</td><td>x</td><td>x</td><td>x</td><td></td></tr>
<tr><th>Memo: Projected appropriate policy path</th><td></td><td></td><td></td><td></td><td></td><td></td><td></td><td></td><td></td><td></td></tr>
<tr><th>Federal funds rate</th><td>4.1</td><td>4.6</td><td>4.1</td><td>3.6</td><td>3.4</td><td>x</td><td>x</td><td>x</td><td>x</td><td>x</td></tr>
<tr><th>September projection</th><td>4.1</td><td>4.1</td><td>3.9</td><td>3.6</td><td>3.2</td><td>x</td><td>x</td><td>x</td><td>x</td><td>x</td></tr>
</table></body></html>"""

FED_PAGES = {fed.FEED_URL: FED_RSS,
             "https://www.federalreserve.gov/newsevents/pressreleases/monetary20261209a.htm": STATEMENT,
             "https://www.federalreserve.gov/newsevents/pressreleases/monetary20261028a.htm": OLD_STATEMENT,
             "https://www.federalreserve.gov/newsevents/pressreleases/monetary20261209b.htm": SEP_RELEASE,
             "https://www.federalreserve.gov/monetarypolicy/fomcprojtabl20261209.htm": SEP_TABLE}


def test_fed_parsing():
    rows = fed.parse_feed(FED_RSS, T)
    assert [r["category"] for r in rows] == ["statement", "projections", "minutes", "statement"]   # 不是聯準會網址的不收
    assert rows[0]["seendate"] == "20261209T190000Z" and rows[0]["theme"] == "fed" and rows[0]["summary"] is None
    # 聲明本文：「For release」之後、「For media inquiries」之前；原文「1/4」後面的窄空格（U+202F）會收成一般空格
    assert chr(0x202F) in STATEMENT
    assert fed.parse_statement(STATEMENT) == ("The Committee decided to raise the target range for the federal funds rate by "
                                              "1/4 percentage point to 4 to 4-1/4 percent.\nInflation remains elevated.")
    with pytest.raises(ValueError):
        fed.parse_statement("<html><body><p>改版了</p></body></html>")
    assert fed.projections_link(SEP_RELEASE) == "https://www.federalreserve.gov/monetarypolicy/fomcprojtabl20261209.htm"
    p = fed.parse_projections(SEP_TABLE)
    assert p["columns"] == ["2026", "2027", "2028", "2029", "Longer run"]       # 只取第一組（中位數）
    assert [(r["key"], r["median"], r["prev"]) for r in p["rows"]] == [
        ("change in real gdp", ["2.9", "2.5", "2.2", "2.3", "2.2"], ["2.3", "2.4", "2.2", "2.1", "2.0"]),
        ("core pce inflation", ["3.3", "2.7", "2.3", "2.0", ""], None),             # 列名後面的註腳編號去掉；沒有上次預測
        ("federal funds rate", ["4.1", "4.6", "4.1", "3.6", "3.4"], ["4.1", "4.1", "3.9", "3.6", "3.2"])]
    assert fed.projections_text(p) == ("聯邦資金利率：2026 4.1、2027 4.6、2028 4.1、2029 3.6、長期 3.4"
                                       "（上次預測：2026 4.1、2027 4.1、2028 3.9、2029 3.6、長期 3.2）；"
                                       "實質 GDP 成長率：2026 2.9、2027 2.5、2028 2.2、2029 2.3、長期 2.2"
                                       "（上次預測：2026 2.3、2027 2.4、2028 2.2、2029 2.1、長期 2.0）；"
                                       "核心 PCE 通膨：2026 3.3、2027 2.7、2028 2.3、2029 2.0")


def test_fed_collect_fetches_each_body_once_and_facts_show_both_statements(cfg, conn):
    web = Web(FED_PAGES)
    ctx, logs = ctx_for(cfg, conn, web)
    assert fed.collect(ctx) == 4 and "新抓 3 則本文" in logs[-1]
    ok_run(conn, "fed")
    first = len(web.calls)
    assert first == 1 + 2 + 2          # RSS、兩則聲明、預測的新聞稿與預測表
    assert fed.collect(ctx) == 4 and len(web.calls) == first + 1    # 第二次只抓 RSS：本文抓過的不重抓，也沒有被清掉
    facts, add = collector()
    items, warns = world.policy_facts(conn, cfg, date(2026, 12, 12), add)
    text = [f["text"] for f in facts]
    assert warns == ["中央銀行新聞稿還沒有收集成功過：這份報告沒有理監事會議決議"]
    assert [i["kind"] for i in items] == ["statement", "statement_prev", "projections", "titles"]
    # 網頁是 UTF-8 但沒有宣告編號：自己用 UTF-8 解，窄空格不會變成亂碼
    assert text[0] == ("[聯準會] FOMC 會後聲明（2026-12-09 發布，距報告日 3 天；英文原文）：The Committee decided to raise the target "
                       "range for the federal funds rate by 1/4 percentage point to 4 to 4-1/4 percent. Inflation remains elevated.")
    assert text[1].startswith("[聯準會] 上一次的 FOMC 會後聲明（2026-10-28 發布") and "maintain the target range" in text[1]
    assert text[2].startswith("[聯準會] 經濟預測（SEP）裡各與會者預測的中位數（2026-12-09 發布；單位 %；") and "聯邦資金利率：2026 4.1" in text[2]
    assert text[3] == ("[聯準會] 最近 30 天其他貨幣政策新聞稿（只有標題，英文原文）："
                       "11-18 Minutes of the Federal Open Market Committee, October 27-28, 2026")
    assert all(f["cat"] == "policy" and f["id"].startswith("M") for f in facts)
    # 重出舊報告：報告日之後才發布的不放
    facts, add = collector()
    world.policy_facts(conn, cfg, date(2026, 11, 20), add)
    assert facts[0]["text"].startswith("[聯準會] FOMC 會後聲明（2026-10-28 發布，距報告日 23 天") and len(facts) == 2


def test_fed_page_format_change_is_reported_and_retried(cfg, conn):
    web = Web({**FED_PAGES, "https://www.federalreserve.gov/newsevents/pressreleases/monetary20261209a.htm": "<p>改版了</p>"})
    ctx, _ = ctx_for(cfg, conn, web)
    with pytest.raises(PartialFailure) as e:
        fed.collect(ctx)
    assert e.value.rows == 4 and "找不到聲明本文" in e.value.errors[0]
    web.pages = FED_PAGES   # 下次收集：那一則還沒有本文，會再抓
    assert fed.collect(ctx) == 4
    assert conn.execute("SELECT COUNT(*) FROM articles WHERE theme='fed' AND summary IS NOT NULL").fetchone()[0] == 3


# ---------- 中央銀行 ----------

def cbc_rss(now: datetime) -> str:
    def item(title, days_ago, body):
        d = (now - timedelta(days=days_ago)).strftime("%a, %d %b %Y 16:30:00 +0800")
        return (f"<item><title>{title}</title><link>https://www.cbc.gov.tw/tw/cp-302-{days_ago}-1.html</link>"
                f"<description><![CDATA[{body}]]></description><pubDate>{d}</pubDate></item>")

    decision = ("<p>中央銀行新聞稿 115年9月17日發布</p><p>(115)新聞發布第168號</p><p>中央銀行理監事聯席會議決議</p>"
                "<p>一、國際經濟金融情勢&nbsp;全球經濟溫和成長。</p><p>三、本行理事會一致決議：本行重貼現率調升0.125個百分點。</p>")
    return ('<?xml version="1.0" encoding="utf-8"?><rss version="2.0"><channel><title>新聞稿 - 中央銀行-中文版</title>'
            + item("匯率說明（測試新聞稿）", 3, "<p>中央銀行新聞稿</p><p>匯率說明的內文。</p>")
            + item("115年11月底外匯存底", 5, "<p>例行統計</p>")
            + item("中央銀行理監事聯席會議決議新聞稿", 60, decision)
            + item("很久以前的新聞稿", 400, "<p>舊</p>")
            + "</channel></rss>")


def test_cbc_decision_text_and_titles(cfg, conn):
    now = datetime.now(timezone.utc)
    rows = cbc.parse_feed(cbc_rss(now), T, now - timedelta(days=200))
    assert [r["category"] for r in rows] == ["release", "release", "decision"]     # 超過 keep_days 的不存
    assert rows[2]["summary"] == "一、國際經濟金融情勢 全球經濟溫和成長。\n三、本行理事會一致決議：本行重貼現率調升0.125個百分點。"
    assert rows[0]["summary"] == "匯率說明的內文。" and rows[0]["domain"] == "cbc.gov.tw"
    assert cbc.kind_of("第21屆理事會第7次理監事聯席會議貨幣政策議事錄摘要") == "minutes"
    with pytest.raises(ValueError):
        cbc.parse_feed('<?xml version="1.0"?><!DOCTYPE rss [<!ENTITY x "y">]><rss/>', T)

    ctx, logs = ctx_for(cfg, conn, Web({cbc.FEED_URL: cbc_rss(now)}))
    assert cbc.collect(ctx) == 3 and "理監事會議決議 1 則" in logs[-1]
    ok_run(conn, "cbc")
    facts, add = collector()
    today = now.astimezone(world.TAIPEI).date()
    items, warns = world.policy_facts(conn, cfg, today, add)
    assert [i["kind"] for i in items] == ["decision", "titles"] and items[0]["long"]
    day = (now - timedelta(days=60)).astimezone(world.TAIPEI).date()
    assert facts[0]["text"] == (f"[中央銀行] 理監事聯席會議決議（{day} 發布，距報告日 {(today - day).days} 天；新聞稿全文）："
                                "一、國際經濟金融情勢 全球經濟溫和成長。 三、本行理事會一致決議：本行重貼現率調升0.125個百分點。")
    # 例行的統計公布（外匯存底）不列進其他新聞稿
    assert "匯率說明（測試新聞稿）" in facts[1]["text"] and "外匯存底" not in facts[1]["text"]
    assert warns == ["聯準會新聞稿還沒有收集成功過：這份報告沒有 FOMC 聲明與利率預測"]


# ---------- 地震、災害警報、疫情、預印本 ----------

def quake(mag, place, hours_ago, url, depth=10.0, alert=None):
    t = int((datetime.now(timezone.utc) - timedelta(hours=hours_ago)).timestamp() * 1000)
    return {"properties": {"mag": mag, "place": place, "time": t, "url": url, "alert": alert, "tsunami": 0},
            "geometry": {"coordinates": [121.0, 23.0, depth]}}


def test_earthquakes(cfg, conn):
    near = {"features": [quake(5.3, "83 km ESE of Hengchun, Taiwan", 30, "https://earthquake.usgs.gov/e/1"),
                         quake(7.1, "20 km E of Hualien City, Taiwan", 5, "https://earthquake.usgs.gov/e/2", 15.4, "orange")]}
    world_q = {"features": [quake(7.1, "20 km E of Hualien City, Taiwan", 5, "https://earthquake.usgs.gov/e/2", 15.4, "orange"),
                            quake(6.8, "3 km S of Nueva Palestina, Mexico", 50, "https://earthquake.usgs.gov/e/3", 127.0, "green"),
                            {"properties": {"mag": None, "time": 1, "url": "u"}}]}
    web = Web({usgs.URL: lambda p: json.dumps(near if "minlatitude" in p else world_q)})
    ctx, logs = ctx_for(cfg, conn, web)
    assert usgs.collect(ctx) == 3 and "台灣周邊 2 筆、全球 1 筆" in logs[-1]      # 兩邊都查到的那一筆算台灣周邊
    asked = [p for _, p in web.calls]
    assert asked[0]["minmagnitude"] == 5.0 and (asked[0]["minlatitude"], asked[0]["maxlongitude"]) == (20.0, 124.5)
    assert asked[1]["minmagnitude"] == 6.5 and "minlatitude" not in asked[1]
    facts, add = collector()
    assert world.earthquake_fact(conn, cfg, date.today(), add) is None and facts == []   # 沒有成功收集的紀錄：不產生事實
    ok_run(conn, "usgs")
    item = world.earthquake_fact(conn, cfg, datetime.now(world.TAIPEI).date(), add)
    text = facts[0]["text"]
    assert item["n"] == 3 and facts[0]["id"] == "G1" and facts[0]["cat"] == "world"
    assert "台灣周邊（北緯 20～27 度、東經 118～124.5 度）規模 5.0 以上 2 筆：" in text
    assert "M7.1 20 km E of Hualien City, Taiwan（深度 15 公里，PAGER 估計衝擊等級 orange）" in text
    assert "M5.3 83 km ESE of Hengchun, Taiwan（深度 10 公里）" in text and "（台北時間）" in text
    assert "其他地區規模 6.5 以上 1 筆：" in text and "M6.8 3 km S of Nueva Palestina, Mexico（深度 127 公里，PAGER 估計衝擊等級 green）" in text
    assert text.index("M7.1") < text.index("M5.3")       # 新的在前


GDACS_RSS = """<?xml version="1.0" encoding="utf-8"?>
<rss version="2.0" xmlns:gdacs="http://www.gdacs.org"><channel><title>GDACS RSS information</title>
<item><title>Green wildfire alert in Australia</title><link>https://www.gdacs.org/report.aspx?eventid=1&amp;eventtype=WF</link>
<pubDate>Sat, 12 Dec 2026 01:00:00 GMT</pubDate><gdacs:eventtype>WF</gdacs:eventtype><gdacs:alertlevel>Green</gdacs:alertlevel>
<gdacs:country>Australia</gdacs:country></item>
<item><title>Orange alert for tropical cyclone TESTNAME-26. Population affected by Category 1 (120 km/h) wind speeds or higher is 1.2 million</title>
<link>https://www.gdacs.org/report.aspx?eventid=2&amp;eventtype=TC</link><description>&lt;b&gt;From&lt;/b&gt; 10/12/2026 to 13/12/2026</description>
<pubDate>Sat, 12 Dec 2026 02:00:00 GMT</pubDate><gdacs:eventtype>TC</gdacs:eventtype><gdacs:alertlevel>Orange</gdacs:alertlevel>
<gdacs:country>Philippines</gdacs:country><gdacs:fromdate>Thu, 10 Dec 2026 00:00:00 GMT</gdacs:fromdate>
<gdacs:todate>Sun, 13 Dec 2026 00:00:00 GMT</gdacs:todate></item>
<item><title>Drought is on going in Aland, Bolivia, Chile</title><link>https://www.gdacs.org/report.aspx?eventid=3&amp;eventtype=DR</link>
<pubDate>Tue, 01 Dec 2026 00:00:00 GMT</pubDate><gdacs:eventtype>DR</gdacs:eventtype><gdacs:alertlevel>Orange</gdacs:alertlevel></item>
<item><title>Red earthquake alert (Magnitude 7.6M, Depth:10km) in Testland</title><link>https://www.gdacs.org/report.aspx?eventid=4&amp;eventtype=EQ</link>
<pubDate>Sat, 12 Dec 2026 03:00:00 GMT</pubDate><gdacs:eventtype>EQ</gdacs:eventtype><gdacs:alertlevel>Red</gdacs:alertlevel>
<gdacs:country>Testland</gdacs:country></item>
</channel></rss>"""


def test_disaster_alerts(cfg, conn):
    rows = gdacs.parse_feed(GDACS_RSS, T)
    assert [r["category"] for r in rows] == ["TC:Orange", "DR:Orange", "EQ:Red"]        # 綠色的不存
    assert rows[0]["sourcecountry"] == "Philippines" and rows[0]["seendate"] == "20261212T020000Z"
    assert rows[0]["summary"].startswith("Philippines｜Thu, 10 Dec 2026～Sun, 13 Dec 2026｜From 10/12/2026")
    assert len(gdacs.parse_feed(GDACS_RSS, T, "red")) == 1 and len(gdacs.parse_feed(GDACS_RSS, T, "green")) == 4

    ctx, _ = ctx_for(cfg, conn, Web({gdacs.FEED_URL: GDACS_RSS}))
    assert gdacs.collect(ctx) == 3
    # 之前收到、現在已經不在 GDACS 清單上的警報不列
    store.upsert_articles(conn, [{"theme": "gdacs", "url": "https://www.gdacs.org/old", "title": "Orange flood alert in Oldland",
                                  "seendate": "20261101T000000Z", "domain": "gdacs.org", "language": "English",
                                  "sourcecountry": "Oldland", "fetched_at": "2026-11-01T00:00:00+00:00", "category": "FL:Orange"}])
    ok_run(conn, "gdacs")
    facts, add = collector()
    item = world.disaster_fact(conn, cfg, datetime.now(world.TAIPEI).date(), add)
    text = facts[0]["text"]
    assert item["n"] == 3 and "目前橘色以上的警報 3 則" in text and "Oldland" not in text
    # 紅色在前；乾旱排最後
    assert text.index("地震（紅）Red earthquake alert") < text.index("熱帶氣旋（橘）Orange alert for tropical cyclone") < text.index("乾旱（橘）")
    assert "不是對經濟或供應鏈的估計" in text


def test_outbreak_news(cfg, conn):
    now = datetime.now(timezone.utc)
    data = {"value": [{"Id": "a", "Title": " Test fever (T1) -  Testland North ", "ItemDefaultUrl": "/2026-DON600",
                       "PublicationDate": (now - timedelta(days=3)).strftime("%Y-%m-%dT%H:%M:%SZ")},
                      {"Id": "b", "Title": "Sample virus disease - Testland", "ItemDefaultUrl": "/2026-DON590",
                       "PublicationDate": (now - timedelta(days=50)).strftime("%Y-%m-%dT%H:%M:%SZ")},
                      {"Id": "c", "Title": "太舊的", "ItemDefaultUrl": "/2026-DON100",
                       "PublicationDate": (now - timedelta(days=300)).strftime("%Y-%m-%dT%H:%M:%SZ")},
                      {"Id": "d", "Title": "", "PublicationDate": "2026-12-01T00:00:00Z"}]}
    web = Web({who.URL: json.dumps(data)})
    ctx, _ = ctx_for(cfg, conn, web)
    assert who.collect(ctx) == 2                                            # 超過 keep_days 的不存；沒有標題的不存
    assert web.calls[0][1]["$orderby"] == "PublicationDate desc" and web.calls[0][1]["$top"] == 20
    row = conn.execute("SELECT url, title, summary FROM articles WHERE theme='who' ORDER BY seendate DESC").fetchone()
    assert row["url"] == "https://www.who.int/emergencies/disease-outbreak-news/item/2026-DON600"
    assert row["title"] == "Test fever (T1) - Testland North" and row["summary"] is None   # 只存標題
    ok_run(conn, "who")
    facts, add = collector()
    today = datetime.now(world.TAIPEI).date()
    assert world.outbreak_fact(conn, cfg, today, add)["n"] == 1
    assert "最近 30 天的疫情通報" in facts[0]["text"] and "）1 則：" in facts[0]["text"]
    assert "Test fever (T1) - Testland North" in facts[0]["text"] and "Sample virus" not in facts[0]["text"]
    # 最近 30 天沒有新的：說出更早的最新一則
    facts, add = collector()
    world.outbreak_fact(conn, cfg, today + timedelta(days=40), add)
    assert "0 則；更早的最新一則是" in facts[0]["text"] and "注意：已經 40 天沒有更新" in facts[0]["text"]


def test_preprint_counts(cfg, conn):
    def feed(p):
        n = 1501 if "cat:cs.AI" in p["search_query"] else 40
        # 前面 8 週的那個查詢：窗比較長
        if p["search_query"].count("submittedDate") and _span_days(p["search_query"]) > 7:
            n *= 8
        return f'<feed xmlns:opensearch="http://a9.com/-/spec/opensearch/1.1/"><opensearch:totalResults>{n}</opensearch:totalResults></feed>'

    web = Web({arxiv.URL: feed})
    ctx, logs = ctx_for(cfg, conn, web)
    cats = cfg.settings["arxiv"]["categories"]
    assert arxiv.collect(ctx) == len(cats) * 2 and len(web.calls) == len(cats) * 2
    # 提交後要幾天才公告：7 天的窗結束在 4 天前（不然最近幾天還沒公告，篇數會偏低）
    q = web.calls[0][1]["search_query"]
    end = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=arxiv.LAG_DAYS)
    assert q == f"cat:cs.AI AND submittedDate:[{end - timedelta(days=7):%Y%m%d%H%M} TO {end:%Y%m%d%H%M}]"
    assert _span_days(web.calls[1][1]["search_query"]) == 56
    assert arxiv.parse_total('<x><opensearch:totalResults xmlns:o="x">12</opensearch:totalResults></x>') == 12
    with pytest.raises(ValueError):
        arxiv.parse_total("<feed/>")
    facts, add = collector()
    today = datetime.now(timezone.utc).date()
    item = world.science_fact(conn, cfg, today, add)
    text = facts[0]["text"]
    assert item["n"] == len(cats) and f"算到 {end.date() - timedelta(days=1)}" in text and "注意" not in text
    assert "人工智慧（cs.AI）1,501 篇，是之前 8 週平均每週 1,501 篇的 1.00 倍" in text
    assert "不是技術突破的指標" in text
    facts, add = collector()
    world.science_fact(conn, cfg, today + timedelta(days=10), add)
    assert "注意：已經" in facts[0]["text"]


def _span_days(query: str) -> int:
    a, b = query.split("submittedDate:[")[1].rstrip("]").split(" TO ")
    return (datetime.strptime(b, "%Y%m%d%H%M") - datetime.strptime(a, "%Y%m%d%H%M")).days


def test_sources_never_collected_produce_warnings_not_facts(cfg, conn):
    facts, add = collector()
    items, warns = world.event_facts(conn, cfg, AS_OF, add)
    assert items == [] and facts == []
    assert warns == ["USGS 地震還沒有收集成功過：這份報告沒有這一項", "GDACS 災害警報還沒有收集成功過：這份報告沒有這一項",
                     "WHO 疫情通報還沒有收集成功過：這份報告沒有這一項", "arXiv 預印本數量還沒有收集成功過：這份報告沒有這一項"]
    # 收集成功過但沒有事件：照樣產生事實，寫明「沒有」——沒有事實不能讓 AI 讀成沒有事件，反過來也一樣
    for s in ("usgs", "gdacs", "who"):
        ok_run(conn, s)
    items, warns = world.event_facts(conn, cfg, datetime.now(world.TAIPEI).date(), add)
    text = [f["text"] for f in facts]
    assert [i["source"] for i in items] == ["usgs", "gdacs", "who"] and len(warns) == 1
    assert "規模 5.0 以上 0 筆。其他地區規模 6.5 以上 0 筆。" in text[0]
    assert text[1].endswith("：沒有") and "）0 則" in text[2]


# ---------- 接進事實包、提示詞、週報 ----------

def test_everything_reaches_the_fact_pack_the_prompt_and_the_report(cfg, conn):
    populate(conn, cfg)
    for name in ("fed", "cbc", "usgs", "gdacs", "who", "arxiv"):
        assert name in collect.SOURCES
    now = datetime.now(timezone.utc)
    web = Web({**FED_PAGES, cbc.FEED_URL: cbc_rss(now), gdacs.FEED_URL: GDACS_RSS,
               usgs.URL: json.dumps({"features": [quake(5.3, "83 km ESE of Hengchun, Taiwan", 30, "https://earthquake.usgs.gov/e/1")]}),
               who.URL: json.dumps({"value": []}),
               arxiv.URL: '<feed><opensearch:totalResults>10</opensearch:totalResults></feed>'})
    ctx, _ = ctx_for(cfg, conn, web)
    results = collect.run_collect(ctx, only=["fed", "cbc", "usgs", "gdacs", "who", "arxiv"])
    assert [(r["source"], r["status"]) for r in results] == [(s, "ok") for s in ("fed", "cbc", "usgs", "gdacs", "who", "arxiv")]

    today = datetime.now(world.TAIPEI).date()
    fp = factpack.build_global(conn, cfg, today, None)
    policy, events = fp.sections["policy"], fp.sections["world"]
    # 聯準會的假資料日期是寫死的：聲明與預測 2026-12-09、會議紀錄 11-18。「其他新聞稿標題」只列最近 fed_title_days 天的，
    # 所以實際的今天超過 12-18 之後就沒有那一筆——該有幾筆用今天的日期算，不寫死（2026-12-21 起這個測試曾因此失敗）
    titles = (today - date(2026, 11, 18)).days <= int(cfg.s("world", "fed_title_days"))
    assert [p["source"] for p in policy] == ["fed"] * (4 if titles else 3) + ["cbc", "cbc"]
    assert [e["source"] for e in events] == ["usgs", "gdacs", "who", "arxiv"]
    g = [f for f in fp.facts if f.id.startswith("G")]
    assert len(g) == 4 and all(f.cat == "world" and f.stage == "global" for f in g)
    # 第一次呼叫 AI 就看得到；全球情勢的影響可以引用 G 事實
    sent = {f["id"] for f in fp.prompt_global()["facts"]}
    assert {p["id"] for p in policy} | {e["id"] for e in events} <= sent
    assert "G" in GLOBAL_PREFIXES and "M、G、N、H、P、T、F" in SYSTEM_STOCKS
    # 提示詞照使用者要的：不只財經，政治、氣候、輿論、流行、科學都要看
    for word in ("不能只看財經數字", "政治", "氣候", "輿論", "流行", "科學", "G 開頭的事實", "「[GDELT] 收集狀況」"):
        assert word in SYSTEM_GLOBAL

    md = report.render(cfg, fp, None, None, None, dry_run=True)
    assert "## 官方政策聲明" in md and "## 全球事件（天災、疫情、科學）" in md
    part = md.split("## 官方政策聲明")[1].split("## 全球事件")[0]
    assert "<details><summary>聯準會 FOMC 會後聲明（2026-12-09 發布）全文</summary>" in part    # 全文很長的收合
    assert f"[{policy[2]['id']}](#fact-{policy[2]['id']})" in part and "聯邦資金利率：2026 4.1" in part
    ev = md.split("## 全球事件（天災、疫情、科學）")[1].split("## ")[0]
    assert all(f"(#fact-{e['id']})" in ev for e in events) and "USGS 地震" in ev
    # GDELT 沒有資料的主題：事實包與週報都寫明（之前只藏在警示裡）
    gaps = fp.sections["news_gaps"]
    assert gaps["total"] == len(cfg.themes) and len(gaps["missing"]) == len(cfg.themes) - len(fp.sections["news"])
    gap_fact = fp.fact(gaps["id"])
    assert gap_fact.text.startswith("[GDELT] 收集狀況：") and "不代表那個主題沒有新聞或情勢平靜" in gap_fact.text
    assert "**這份報告缺的全球新聞**" in md.split("## 全球新聞主題（GDELT）")[1].split("## ")[0]


def test_non_financial_themes_and_factors_are_configured(cfg):
    keys = [t.key for t in cfg.themes]
    # 使用者：政治、氣候、輿論、流行、科學（不只財經）
    for k in ("war_conflict", "world_politics", "us_politics", "sanctions", "disasters", "climate_energy", "epidemic",
              "social_unrest", "consumer_trends", "science_tech"):
        assert k in keys
    assert len(keys) == len(set(keys)) == 20
    for t in cfg.themes:   # GDELT 的語法：OR 要在括號裡、括號不能巢狀
        depth = 0
        for ch in t.query:
            depth += ch == "("
            depth -= ch == ")"
            assert 0 <= depth <= 1, t.key
        outside = "".join(seg.split(")")[-1] for seg in t.query.split("("))
        assert depth == 0 and " OR " not in outside, t.key
    # 2026-12-21 起這些指數直接向 policyuncertainty.com 取（不再經 FRED）；消費者信心拿掉了
    by_id = {s.id: s for s in cfg.macro_series}
    for sid in ("GLOBAL_EPU", "EMV_TRADE", "EMV_NATSEC", "EMV_ELECTIONS", "EMV_INFECT", "US_EPU"):
        assert by_id[sid].source == "epu"
    assert not any("消費者信心" in s.label for s in cfg.macro_series)
    f = cfg.factors
    assert (f["global_epu"].series, f["global_epu"].lag_days, f["global_epu"].ffill) == ("GLOBAL_EPU", 40, True)
    assert f["trade_policy"].lag_days == f["elections"].lag_days == 40 and f["infect"].lag_days == 0
    assert all(f[k].source == "epu" and f[k].series in by_id for k in ("global_epu", "trade_policy", "elections", "infect"))
    assert "lifehealth" in cfg.settings["cna"]["feeds"]
    assert {"選舉", "疫情", "量子", "抗議", "熱賣", "洪水"} <= set(cfg.settings["news"]["cna_terms"])


def test_monthly_index_is_shifted_to_when_it_was_published(conn, cfg):
    # 月指數記在當月 1 日、下個月才公布：不往後移的話，11 月的數字會算進 11 月第一週的報酬關係裡（當時還不知道）
    f = cfg.factors["global_epu"]
    store.upsert_series(conn, "epu", "GLOBAL_EPU", [("2026-09-01", 280.0), ("2026-10-01", 286.0), ("2026-11-01", 308.0)])
    conn.commit()
    x, last = sensitivity.factor_data(conn, f, date(2026, 12, 13))
    moved = {pd.Timestamp("2026-11-13"): 6.0, pd.Timestamp("2026-12-11"): 22.0}     # 10-01＋40 天＝11-10；11-01＋40 天＝12-11
    assert all(x[d] == v for d, v in moved.items()) and (x.drop(list(moved)) == 0).all()
    assert x.index[-1] == pd.Timestamp("2026-12-11") and last == "2026-12-11"
    # 還沒到公布的時間：那一期不算
    early, _ = sensitivity.factor_data(conn, f, date(2026, 12, 9))
    assert early.index[-1] == pd.Timestamp("2026-12-04") and early.iloc[-1] == 0 and 22.0 not in set(early)
    # 不移（lag_days=0）的話，變化落在月初那一週
    plain = Factor(key="x", label="x", source="epu", series="GLOBAL_EPU", transform="diff", agg="last", ffill=True)
    y, _ = sensitivity.factor_data(conn, plain, date(2026, 12, 13))
    assert y[pd.Timestamp("2026-11-06")] == 22.0
    from conftest import with_local
    with pytest.raises(ConfigError):
        with_local(cfg, "exposure", "factors:\n  bad: {label: x, source: epu, series: X, transform: diff, agg: last, lag_days: -3}\n")


def test_polymarket_dns_block_is_reported_plainly(cfg, conn):
    # 2026-12-13 查到：台灣的 DNS（RPZ）把 gamma-api.polymarket.com 導到封鎖頁，對方拿出來的是自簽憑證
    class Blocked:
        def set_min_interval(self, *a):
            pass

        def get(self, url, params=None, **kw):
            assert kw.get("max_retries") == 1     # 被封鎖時不要每個搜尋詞都照預設重試 4 次
            raise RuntimeError("HTTP None https://gamma-api.polymarket.com/public-search: 連線失敗：SSLError: … "
                               "certificate verify failed: self-signed certificate (_ssl.c:1035)")

    conn.execute("INSERT INTO pm_markets(market_id, event_slug, event_title, question, end_date, volume, prob_yes, "
                 "one_week_change, updated_at, query, active) VALUES ('m1','e','E','舊的市場？','2027-01-31',1000000,0.5,0,'t','taiwan',1)")
    conn.commit()
    ctx, _ = ctx_for(cfg, conn, Blocked())
    with pytest.raises(RuntimeError) as e:
        polymarket.collect(ctx)
    assert "封鎖頁" in str(e.value) and "不繞過" in str(e.value) and "SSLError" not in str(e.value)
    # 舊的機率不再當成現在的數字交給 AI
    assert conn.execute("SELECT active FROM pm_markets WHERE market_id='m1'").fetchone()["active"] == 0
    fp = factpack.build_global(conn, cfg, AS_OF, None)
    assert not fp.sections["pm"] and any("預測市場（Polymarket）這次沒有資料" in w for w in fp.warnings)
