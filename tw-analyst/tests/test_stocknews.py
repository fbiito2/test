"""個股新聞標題（2026-12-22 加入）：過濾與合併、向 FinMind 收集、接進兩次 AI 呼叫、週報裡的呈現，以及公司名稱比對。
不連網：標題全部是自己編的（FinMind 的資料不得轉散布），格式照 2026-12-22 實際看到的樣子寫。"""

from datetime import date, datetime, timedelta, timezone

import pytest

from conftest import FakeFinMind, with_local
from test_journal_e2e import AS_OF, full_report, populate, populate_universe
from twanalyst import collect, factpack, news, screen, stocknews, store
from twanalyst.context import Context
from twanalyst.report import render
from twanalyst.sources import PartialFailure
from twanalyst.sources import stocknews as source
from twanalyst.synthesize import MAX_STOCK_NEWS, SYSTEM_GLOBAL, SYSTEM_STOCKS
from twanalyst.validate import validate

DATASET = source.DATASET


# ---------- 標題的整理 ----------

def test_titles_lose_the_outlet_and_the_section_names():
    clean = stocknews.clean_title
    assert clean("測試電蓋第三座工廠 後年開始生產 - 頭條新聞 - 新聞 - 某理財網", "某理財網") == "測試電蓋第三座工廠 後年開始生產"
    assert clean("測試電拿下兩張大訂單明年放量| 個股情報| 股市 - 某報", "某報") == "測試電拿下兩張大訂單明年放量"
    assert clean("測試電換董事長 新任來自銷售部門 | 某某報 - 轉載平台", "轉載平台") == "測試電換董事長 新任來自銷售部門"
    # 「｜」後面是另一句話的要留著：公司名稱可能只寫在那一段
    assert clean("9999測試電｜這是一句很短的評論文字 - 某平台", "某平台") == "9999測試電｜這是一句很短的評論文字"
    assert clean("零件廠訂單排到明年｜測試電營收加倍 - 某報", "某報") == "零件廠訂單排到明年｜測試電營收加倍"
    assert clean("測試電換了新招牌｜某某學堂快訊", None) == "測試電換了新招牌"
    assert clean("  多個   空白  ", None) == "多個 空白" and clean(None, "某報") == ""


@pytest.mark.parametrize("title, why", [
    ("9999 測試電 - 今天午餐吃什麼 - 股市爆料同學會", "論壇貼文"),
    ("測試電（9999）大家聊聊－熱門話題｜股市爆料", "論壇貼文"),
    ("測試電(9999) 個股概覽 | 個股 - 股市", "個股頁面、排行與例行整理"),
    ("三大法人買賣超 – 外資買超(9999)測試電", "個股頁面、排行與例行整理"),
    ("《測試股》注意股：測試電 近5日漲11.11%", "個股頁面、排行與例行整理"),
    ("個股：測試電(9999)1/1召開法人說明會", "個股頁面、排行與例行整理"),
    ("【10:00 即時新聞】測試電(9999)漲停（電腦自動產生的句子）", "大盤漲跌與自動快報"),
    ("盤中速報 - 測試電(9999)漲停，價格 100 元", "大盤漲跌與自動快報"),
    ("測試電帶頭上攻 台股今天漲 123 點", "大盤漲跌與自動快報"),
    ("測試電大漲 3% 站上 100 元", "只報漲跌"),
    ("測試電拿到海外客戶的長約", None),                              # 有事件
    ("測試電漲停 公司宣布與某大廠合作", None),                       # 有漲跌也有原因：留著
    ("測試電員工旅遊改到明年春天", None),                            # 沒有漲跌字樣：一律留著
    # 詞裡剛好含有過濾詞的不算（2026-12-22 推上去之前的審查抓到的）
    ("測試電毛利率季增 1 個百分點", None),
    ("測試電今年配息是零股利", None),
    ("測試電與泰國 PTT 集團合資設廠", None),
    ("快訊／測試電董事會通過擴產", None),
    ("測試電良率突破 提前一季", None),
    ("測試電裁員三成 工會反彈", None),
    ("測試電突破 100 元關卡", "只報漲跌"),
    ("測試電股價反彈 收紅", "只報漲跌"),
    ("測試電連 3 漲 爆量站回月線", "只報漲跌"),
    # 上漲、新高、突破不一定在講股價：講的是別的價格或營運數字時，那就是原因
    ("零件合約價上漲 測試電看俏", None),
    ("貨櫃運價連三漲 測試電迎旺季", None),
    ("新台幣走強 測試電恐認列匯損", None),
    ("測試電載客人數創新高", None),
    ("測試電用戶突破 100 萬", None),
    ("測試電股東人數創新高", None),            # 這兩則沒有任何講原因的詞，靠的是「新高」「上漲」不算股價
    ("某種零件上漲 測試電看俏", None),
    ("測試電某某廠大火 濃煙竄天", None),
    ("測試電權證人氣旺", "個股頁面、排行與例行整理"),
    ("看好測試電分點大買", "個股頁面、排行與例行整理"),
    # 名單與整理類的欄目：有講到公司的事才留
    ("測試電列注意股 自結獲利年增九成", None),
    ("《熱門族群》測試電等十檔亮燈", "個股頁面、排行與例行整理"),
    ("《熱門族群》記憶體、散熱齊揚 測試電等十檔亮燈", "個股頁面、排行與例行整理"),      # 只有題材，沒說公司怎麼了
])
def test_what_is_not_news(title, why):
    assert stocknews.noise_kind(title) == why


def test_forums_are_told_by_the_outlet_not_by_the_title():
    assert stocknews.is_forum("測試電大家怎麼看", "PTT") and stocknews.is_forum("9999 - 股市爆料同學會")
    assert not stocknews.is_forum("測試電與泰國 PTT 集團合資設廠", "某報")


def test_same_event_becomes_one_item_from_the_original_outlet():
    def row(title, src, at):
        return {"title": title, "source": src, "link": f"https://example.com/{at}", "published": f"2026-12-07 {at}"}
    rows = [row("測試電董事會拍板 花99億元蓋新廠", "聚財網", "02:00:00"),       # 轉載平台比較早
            row("測試電董事會通過蓋新廠 花99億元", "某報", "03:00:00"),
            row("測試電董事會通過蓋新廠 花99億元", "另一報", "03:10:00"),
            row("測試電攜手甲公司開發新藥", "某報", "05:00:00")]
    items = sorted(stocknews.group(rows, ("測試電", "9999")), key=stocknews.rank_key)
    assert [(i["title"], i["source"], i["outlets"]) for i in items] == [
        ("測試電董事會通過蓋新廠 花99億元", "某報", 3), ("測試電攜手甲公司開發新藥", "某報", 1)]
    # 時間是 UTC：23 點多已經是台北的隔天
    assert stocknews.taipei_day("2026-12-07 23:56:00") == "12-08" and stocknews.taipei_day("壞掉的") == "—"
    assert stocknews.item_text(items[0]) == "12-07 測試電董事會通過蓋新廠 花99億元（某報等 3 家）"
    # 寫法像、但隔了兩天的是另一件事（對象不同的合作案、每週固定的專欄）
    later = [{**rows[3]}, {**rows[3], "title": "測試電攜手乙公司開發新藥", "published": "2026-12-09 05:00:00"}]
    assert [i["outlets"] for i in stocknews.group(later, ("測試電",))] == [1, 1]


def test_no_day_falls_between_two_weekly_reports():
    """週報是週六早上出的：上週六早上之後的新聞上一份還沒看到，這一份要從上週六 00:00（台北）看起。"""
    lo, hi = stocknews.window(date(2026, 12, 12), 7)
    assert (lo, hi) == ("2026-12-04 16:00:00", "2026-12-12 16:00:00")
    assert stocknews.window(date(2026, 12, 19), 7)[0] < hi


def test_names_lose_the_registry_marks():
    assert [stocknews.base_name(n) for n in ("世芯-KY", "國巨*", "某某金屬-創", "材料*-KY", "台積電", "")] == [
        "世芯", "國巨", "某某金屬", "材料", "台積電", ""]
    # 去掉之後只剩三個字母的不拿去比對任何標題（同樣的縮寫太多），但確認「這則是不是在講它」時認得
    assert stocknews.base_name("XYZ-KY") == "XYZ-KY" and stocknews.bare_name("XYZ-KY") == "XYZ"


# ---------- 公司名稱比對 ----------

def test_two_character_names_must_stand_alone():
    m = news.StockMatcher({"1210": ["大成"], "2850": ["新產"], "2630": ["亞航"], "2606": ["裕民"], "2303": ["聯電"], "1301": ["台塑"],
                           "2409": ["友達"], "3260": ["威剛"], "2330": ["台積電"]}, {}, ["新產線", "新產品", "王裕民"])
    # 剛好出現在別的詞裡：2026-12-22 之前都會配錯
    for title in ("這次會議沒有重大成果", "公司說明 新產線還在測試", "搭韓亞航空出國的旅客", "受訪者王裕民：天氣很好"):
        assert m.find(title) == [], title
    # 真的在講那家公司：頭尾、標點、空白、數字旁邊，緊鄰另一家公司，前面是「…廠」，後面接常見的動詞
    for title, codes in (("大成：開發新口味", ["1210"]), ("記者會後 大成公布時程", ["1210"]),
                         ("兩家公司台塑聯電都參加", ["1301", "2303"]), ("參觀面板廠友達新展覽", ["2409"]),
                         ("名單上有威剛等四家公司", ["3260"]), ("參訪台積電總部的學生", ["2330"]),
                         ("某外商攜手友達打造新展場", ["2409"]), ("某大廠與聯電合作開發", ["2303"]), ("有券商調升聯電目標價", ["2303"])):
        assert m.find(title) == codes, title
    # 前後的字也可能是別的詞的一部分：「台中電子廠」不是中電、「美國建的」不是國建
    m = news.StockMatcher({"1611": ["中電"], "2501": ["國建"], "9998": ["AB3"]})
    for title in ("昨晚台中電子廠停電", "參觀美國建的水壩", "新款 AB35 上市", "某某LAB3月活動"):
        assert m.find(title) == [], title
    assert m.find("AB3：明年擴產") == ["9998"]
    # 兩家公司連著寫，中間隔一個「和」
    m = news.StockMatcher({"2382": ["廣達"], "3231": ["緯創"], "2317": ["鴻海"]})
    assert m.find("傳廣達和緯創到某國設廠") == ["2382", "3231"] and m.find("傳言緯創赴某國設廠") == ["3231"]
    assert m.find("官員參訪鴻海在某州的新廠") == ["2317"]


def test_words_inside_company_names_say_nothing_about_the_news():
    m = news.StockMatcher({"7765": ["某某資安"], "2330": ["台積電"]}, {}, ["新產能"])
    assert stocknews.noise_kind("某某資安大漲 5%") is None                                   # 名稱裡的「資安」看起來像原因
    assert stocknews.noise_kind(m.without_names("某某資安大漲 5%")) == "只報漲跌"
    assert m.without_names("台積電新產能開出 股價大漲") == "新產能開出 股價大漲"          # 不是公司名稱的留著


def test_a_headline_filed_under_a_stock_must_be_about_it():
    """FinMind 歸類大致是看標題有沒有寫到公司：名稱較長的別家公司、一般用語、年份都會混進來。"""
    m = news.StockMatcher({"1303": ["南亞"], "2408": ["南亞科"], "2049": ["上銀"], "3167": ["大量"], "2027": ["大成鋼"], "3045": ["台灣大"],
                           "6505": ["台塑化"], "1301": ["台塑"], "9998": ["XYZ-KY"], "6620": ["漢達"]},
                          {"上銀": ["上銀科技"], "大量": ["大量科技"], "台塑化": ["台塑化", "台塑石化"], "南亞": ["南亞塑膠"]}, ["台灣大學"],
                          ["某某南亞食品", "無關"])
    for code, title in (("1303", "南亞科新廠動工"), ("1303", "某某南亞食品推出新品"), ("3045", "台灣大學與某廠合作"), ("2027", "鋼市 2027 年需求展望"),
                        ("1301", "台塑化調漲報價"), ("1301", "台塑石化調漲報價"), ("6620", "「好漢達人秀」加場"), ("2408", "南亞調漲報價")):
        assert not m.about(code, title), (code, title)
    # 一般用語的簡稱：來源已經歸給它、標題又講到公司的事，就算
    for code, title in (("1303", "南亞與南亞科都調漲報價"), ("2049", "機器人需求旺 上銀訂單排到明年"), ("3167", "大量明年產能滿載"),
                        ("2027", "大成鋼需求回溫"), ("6505", "台塑石化調漲報價"), ("9998", "XYZ宣布擴產"), ("2408", "2408 本週行事曆"),
                        ("1303", "南亞某某廠大火 濃煙竄天"), ("1301", "某某鄉台塑某廠大火")):
        assert m.about(code, title), (code, title)
    assert not m.about("2049", "同學會晚上銀樓見")          # 夾在別的詞裡，也看不出在講公司的事
    assert m.find("台塑石化調漲報價") == ["6505"]


def test_names_with_marks_match_the_short_form(conn, cfg):
    populate(conn, cfg)
    populate_universe(conn, cfg)
    conn.execute("UPDATE universe SET name='合成巨*' WHERE code='3001'")
    conn.execute("UPDATE universe SET name='合成芯-KY' WHERE code='3002'")
    m, label = news.matcher_for(conn, cfg)
    assert m.find("合成巨：明年看好") == ["3001"] and m.find("合成芯-KY與合成巨*法說") == ["3002", "3001"]
    assert label["3001"] == "合成巨*"   # 顯示的名稱照舊
    # 設定檔裡的例外：去掉註記之後是一般用語的不用名稱比對；台塑石化不會算成台塑；不算任何一家的詞
    for code, name in (("3003", "材料*-KY"), ("3004", "台塑"), ("3005", "台塑化"), ("3006", "台灣大")):
        conn.execute("UPDATE universe SET name=? WHERE code=?", (name, code))
    # 不在篩選名單裡的公司，名稱含有名單內的簡稱時也要避開
    conn.execute("INSERT INTO universe(code, name, member) VALUES ('8888', '合成芯食品', 0)")
    m, _ = news.matcher_for(conn, cfg)
    assert m.find("半導體材料需求回溫") == [] and m.find("台塑石化營收") == ["3005"] and m.find("台塑營收") == ["3004"]
    assert m.find("台灣大學校慶") == [] and m.find("電信股齊揚 台灣大漲逾 1%") == m.find("台灣大跌破月線") == ["3006"]
    assert m.find("合成芯食品促銷") == [] and m.find("合成芯：促銷") == ["3002"]
    # 媒體常用的另一種寫法；跨過兩個詞的「簡稱」
    for code, name in (("3007", "日月光投控"), ("3008", "群創"), ("3009", "國建")):
        conn.execute("UPDATE universe SET name=? WHERE code=?", (name, code))
    m, _ = news.matcher_for(conn, cfg)
    assert m.find("日月光先進封裝滿載") == ["3007"] and m.find("航運族群創今年高點") == [] and m.find("某廠到美國建新廠") == []
    assert not m.about("3008", "記憶體族群創高")


# ---------- 向 FinMind 收集 ----------

NOW = datetime(2026, 12, 7, 23, 45, tzinfo=timezone.utc)   # 台北 12-08 07:45


def raw(title, at="2026-12-07 03:00:00", src="某報"):
    return {"date": at, "stock_id": "x", "title": f"{title} - {src}", "source": src, "link": "https://example.com/a"}


def ctx_for(cfg, conn, http, **kw):
    return Context(cfg=cfg, conn=conn, http=http, today=date(2026, 12, 8), log=lambda *_: None, **kw)


def test_a_day_is_collected_only_after_it_is_over_in_utc():
    assert source.ready_days(NOW, 2) == [date(2026, 12, 7), date(2026, 12, 6)]          # 07:45：前一天只差 15 分鐘，當成齊了
    assert source.ready_days(NOW - timedelta(hours=1), 2) == [date(2026, 12, 6), date(2026, 12, 5)]
    assert source.ready_days(NOW + timedelta(hours=8), 1) == [date(2026, 12, 7)]          # 下午補漏：還是昨天


def test_collects_newest_day_first_and_never_twice(cfg, conn):
    populate(conn, cfg)
    populate_universe(conn, cfg)
    cfg.settings["stocknews"] = {"days": 2}
    want = source.codes(ctx_for(cfg, conn, None))
    assert want[:3] == ["2330", "2317", "3001"] and "0050" not in want and len(want) == len(set(want))   # 成交金額大的先；ETF 不收
    http = FakeFinMind({(DATASET, "2330"): lambda p: [raw(f"台積電測試新聞 {p['start_date']}", f"{p['start_date']} 01:00:00"),
                                                       raw("2330 台積電 - 今天午餐吃什麼 - 股市爆料同學會", f"{p['start_date']} 02:00:00", "某平台")]})
    ctx = ctx_for(cfg, conn, http)
    assert source.collect(ctx, NOW) == 2                       # 論壇貼文連存都不存
    assert [c["start_date"] for c in http.calls] == ["2026-12-07"] * len(want) + ["2026-12-06"] * len(want)
    assert http.asked()[:len(want)] == want
    rows = conn.execute("SELECT code, published, source FROM stock_news ORDER BY published").fetchall()
    assert [tuple(r) for r in rows] == [("2330", "2026-12-06 01:00:00", "某報"), ("2330", "2026-12-07 01:00:00", "某報")]
    n = len(http.calls)
    # 沒有新聞的也記得收過了：同一天再跑（下午那次）一個請求都不送
    assert source.collect(ctx, NOW + timedelta(hours=8)) == 0 and len(http.calls) == n
    # 隔天只收新的一天；太舊的標題清掉
    cfg.settings["stocknews"] = {"days": 2, "keep_days": 4}
    source.collect(ctx, NOW + timedelta(days=1))
    assert {c["start_date"] for c in http.calls[n:]} == {"2026-12-08"}
    source.collect(ctx, NOW + timedelta(days=4))
    assert conn.execute("SELECT MIN(published) AS d FROM stock_news").fetchone()["d"] == "2026-12-07 01:00:00"


def test_titles_are_made_safe_to_store():
    row = {"date": "2026-12-07 01:00:00", "title": "測試電\x00擴產\ud83d", "source": "某報\x00", "link": "https://example.com/a\x00"}
    assert source.parse([row], "9999", "x") == [{"code": "9999", "published": "2026-12-07 01:00:00", "title": "測試電擴產", "source": "某報",
                                                 "link": "https://example.com/a", "fetched_at": "x"}]
    assert source.parse([{**row, "title": ""}, {**row, "date": "壞掉"}, {**row, "source": "PTT"}], "9999", "x") == []


def test_a_day_fetched_too_early_is_fetched_again(cfg, conn):
    store.log_fetch(conn, "stocknews", "2330:2026-12-07", "r", 1, 3, fetched_at="2026-12-07T20:00:00+00:00")   # 那天還沒過完
    store.log_fetch(conn, "stocknews", "2317:2026-12-07", "r", 2, 0, fetched_at="2026-12-07T23:46:00+00:00")
    assert source.pending(conn, ["2330", "2317"], NOW, 1) == [("2330", "2026-12-07")]


def test_stops_at_the_quota_and_continues_next_time(cfg, conn):
    populate(conn, cfg)
    populate_universe(conn, cfg)
    cfg.settings["stocknews"] = {"days": 1}
    http = FakeFinMind(quota_after=5)
    ctx = ctx_for(cfg, conn, http)
    total = len(source.codes(ctx))
    with pytest.raises(PartialFailure) as e:
        source.collect(ctx, NOW)
    assert f"還有 {total - 5} 個「一檔一天」沒收到" in str(e.value) and "402" in str(e.value)
    http2 = FakeFinMind()
    source.collect(ctx_for(cfg, conn, http2), NOW)
    assert http2.asked() == source.codes(ctx)[5:]      # 從沒收到的接著收
    # 指定要等的（第一次補最近幾天）：隔 10 分鐘再試
    conn.execute("DELETE FROM fetch_log WHERE source='stocknews'")
    http3 = FakeFinMind(quota_after=5, quota_until=900.0)
    source.collect(ctx_for(cfg, conn, http3, wait_for_quota=True), NOW)
    assert 600 in http3.slept and not source.pending(conn, source.codes(ctx), NOW, 1)


def test_single_failures_do_not_stop_the_rest(cfg, conn):
    populate(conn, cfg)
    populate_universe(conn, cfg)
    cfg.settings["stocknews"] = {"days": 1}
    http = FakeFinMind(fail={"2317"})
    with pytest.raises(PartialFailure) as e:
        source.collect(ctx_for(cfg, conn, http), NOW)
    assert "2317 2026-12-07" in str(e.value) and "還有 1 個" in str(e.value)
    # 全部失敗：不要一直送
    conn.execute("DELETE FROM fetch_log WHERE source='stocknews'")
    http = FakeFinMind(fail={"*"})
    with pytest.raises(PartialFailure) as e:
        source.collect(ctx_for(cfg, conn, http), NOW)
    assert "連續 10 次出錯" in str(e.value) and len(http.calls) == source.MAX_ERRORS


def test_scattered_failures_and_bad_rows_do_not_stop_the_run(cfg, conn, monkeypatch):
    populate(conn, cfg)
    populate_universe(conn, cfg)
    cfg.settings["stocknews"] = {"days": 1}
    want = source.codes(ctx_for(cfg, conn, None))
    bad = set(want[::2])                                  # 每隔一檔失敗一次，總數超過上限，但沒有連續
    assert len(bad) > source.MAX_ERRORS
    http = FakeFinMind(fail=bad)
    with pytest.raises(PartialFailure) as e:
        source.collect(ctx_for(cfg, conn, http), NOW)
    assert len(http.calls) == len(want) and f"還有 {len(bad)} 個" in str(e.value)
    # 存不進資料庫的那一檔也只算它自己失敗
    conn.execute("DELETE FROM fetch_log WHERE source='stocknews'")
    real = store.upsert_stock_news

    def refuse(c, rows):
        if rows and rows[0]["code"] == want[1]:
            raise ValueError("資料庫不收這個字元")
        return real(c, rows)
    monkeypatch.setattr(source.store, "upsert_stock_news", refuse)
    http = FakeFinMind({(DATASET, want[1]): [raw("測試新聞")], (DATASET, want[2]): [raw("測試新聞")]})
    with pytest.raises(PartialFailure, match=f"{want[1]} 2026-12-07: 資料庫不收這個字元"):
        source.collect(ctx_for(cfg, conn, http), NOW)
    assert source.pending(conn, want, NOW, 1) == [(want[1], "2026-12-07")]


def test_leaves_the_quota_the_report_needs(cfg, conn):
    """收全部來源時（report --collect）後面還要查候選股的除權息；早上那次晚開始時，不能把週報的額度用掉。"""
    populate(conn, cfg)
    populate_universe(conn, cfg)
    cfg.settings["stocknews"] = {"days": 1}
    cfg.settings["finmind"] = {**(cfg.settings.get("finmind") or {}), "requests_per_hour": source.QUOTA_RESERVE + 4}
    http = FakeFinMind()
    with pytest.raises(PartialFailure, match="留給候選股的除權息"):
        source.collect(ctx_for(cfg, conn, http, full_run=True, wait_for_quota=True), NOW)      # 就算帶 --wait 也不等
    assert len(http.calls) == 4 and not http.slept
    cfg.settings["finmind"]["requests_per_hour"] = 0
    # 週六 2026-12-12 09:00（台北）有週報：前一小時起不收；其他日子不受影響
    sat = datetime(2026, 12, 12, 0, 0, tzinfo=timezone.utc)      # 台北 08:00
    http = FakeFinMind()
    # 電腦 10:00 才開機、同時補跑錯過的兩個工作：週報自己會收，這邊讓開；下午補漏那次照常
    for at in (sat, sat + timedelta(hours=2)):
        with pytest.raises(PartialFailure, match="12-12 09:00 的週報要用 FinMind 的額度"):
            source.collect(ctx_for(cfg, conn, http), at)
    assert not http.calls
    assert source.next_report(cfg, sat).isoformat() == "2026-12-12T09:00:00+08:00"
    assert source.next_report(cfg, sat + timedelta(hours=7, minutes=40)).isoformat() == "2026-12-19T09:00:00+08:00"
    assert source.next_report(with_local(cfg, "settings", "schedule: [{name: a, days: mon, times: ['08:00'], args: [collect]}]\n"), sat) is None


def test_keep_days_never_shorter_than_the_window(cfg, conn, monkeypatch):
    populate(conn, cfg)
    populate_universe(conn, cfg)
    cfg.settings["stocknews"] = {"days": 3, "keep_days": 1}
    asked = []
    for hours in (0, 24, 48, 56):        # 三個早上，加上第三天下午補漏那次
        at = NOW + timedelta(hours=hours)
        monkeypatch.setattr(source.store, "utcnow", lambda: at.isoformat())
        http = FakeFinMind()
        source.collect(ctx_for(cfg, conn, http), at)
        asked.append({c["start_date"] for c in http.calls})
    # 紀錄刪得太早的話，下午那次會以為 12-07 沒收過、整天重收
    assert asked[1:] == [{"2026-12-08"}, {"2026-12-09"}, set()]


def test_a_full_collection_is_marked_as_one(cfg, conn, monkeypatch):
    """留額度的規則靠 ctx.full_run：不帶 --only（report --collect 也是）才是收全部來源。"""
    seen = []
    monkeypatch.setattr(collect, "SOURCES", {"probe": lambda ctx: seen.append(ctx.full_run) or 0, "other": lambda ctx: 0})
    ctx = ctx_for(cfg, conn, FakeFinMind())
    for kw in ({}, {"skip": ["other"]}, {"only": ["probe"]}):
        collect.run_collect(ctx, **kw)
    assert seen == [True, True, False]


def test_registered_as_a_source_after_prices(cfg, conn, monkeypatch):
    names = list(collect.SOURCES)
    assert names.index("finmind") < names.index("universe") < names.index("stocknews")   # 額度先給行情與歷史股價
    off = with_local(cfg, "settings", "stocknews: {enabled: false}\n")
    r, = collect.run_collect(ctx_for(off, conn, FakeFinMind()), only=["stocknews"])
    assert r["status"] == "skipped"
    monkeypatch.setattr(source, "codes", lambda ctx: [])   # 篩選名單還沒建立
    with pytest.raises(RuntimeError, match="還沒有篩選名單"):
        source.collect(ctx_for(cfg, conn, FakeFinMind()), NOW)


# ---------- 接進兩次 AI 呼叫與週報 ----------

def put_news(conn, code, *titles, day="2026-12-07"):
    store.upsert_stock_news(conn, [{"code": code, "published": f"{day} 0{i}:00:00", "title": f"{t} - 某報", "source": "某報",
                                    "link": f"https://example.com/{code}/{i}", "fetched_at": "x"} for i, t in enumerate(titles, 1)])


def test_the_reason_reaches_both_calls_and_the_report(cfg, conn):
    """起因：一檔進了候選、沒有被推薦的股票，週報看得到它的營收成長，卻沒有任何一則新聞說為什麼。"""
    populate(conn, cfg)
    populate_universe(conn, cfg)
    base, _ = full_report(conn, cfg)
    cands = base.sections["screen"]["candidates"]
    pick, passed = cands[0], cands[-1]
    name = {t["code"]: t["name"] for t in base.targets}
    # 被推薦的 4 件（第一次給 3 件、第二次補 1 件），沒推薦的 1 件
    put_news(conn, pick, f"{name[pick]}海水淡化訂單放量", f"{name[pick]}攜手甲廠開發新型電池", f"{name[pick]}董事會通過興建新廠", f"{name[pick]}更換總經理")
    put_news(conn, passed, f"{name[passed]}受惠海水淡化需求 營收加倍", f"{name[passed]}股價大漲站上百元")
    put_news(conn, "3005", "這則標題沒有寫到公司名稱但內文有")
    # 名稱較長的另一家公司的新聞，歸到這家來：兩次呼叫都不能拿它當這家的新聞
    conn.execute("UPDATE universe SET name='合成乙' WHERE code='3006'")
    conn.execute("UPDATE universe SET name='合成乙科' WHERE code='3007'")
    put_news(conn, "3006", "合成乙科新廠動工")
    conn.execute("UPDATE universe SET name='合成資安' WHERE code='3008'")
    put_news(conn, "3008", "合成資安大漲 5%")          # 名稱裡的「資安」不是原因
    store.upsert_announcements(conn, [{"code": passed, "ann_date": "2026-12-08", "ann_time": "102227", "subject": "澄清媒體報導",
                                       "name": name[passed], "market": "tpex", "body": "6.報導內容:法人看好明年營收 7.發生緣由:公司未公布財務預測"}])
    conn.commit()
    cfg.settings.setdefault("news", {})["announce_max_stocks"] = 1   # 第一次的名額只夠公告最多的一檔：沒推薦的那檔被擠掉
    fp, out = full_report(conn, cfg)
    text = {f.id: f.text for f in fp.facts}

    # 第一次：總覽講清楚收了多少、濾掉什麼；兩檔都列出來，可以表態
    c1 = next(f for f in fp.facts if f.cat == "stocknews")
    assert c1.id == "C1" and "收到 9 則" in c1.text and "標題不是在講這檔 2" in c1.text and "只報漲跌 2" in c1.text and "2 檔有新聞" in c1.text
    first = fp.prompt_global()
    listed = {s["code"]: s["fact_ids"] for s in first["news_stocks"]}
    assert {pick, passed} <= set(listed)
    cid = next(i for i in listed[pick] if i.startswith("C"))
    assert text[cid].startswith(f"[個股新聞] {pick} {name[pick]}：最近 7 天 4 件不同的報導，列出 3 件：") and text[cid].count("（某報）") == 3
    view = {"stock_news": [{"code": passed, "stance": "favor", "confidence": 0.5, "fact_ids": [i for i in listed[passed]]}]}
    assert screen.outlook_from(view, fp.sections["news_by_code"]).stocks == {passed: 0.5}   # 引用 C 事實就能進篩選分數

    # 第二次：其餘的補上、不重複；被擠掉的澄清公告也補上
    second = {f["id"]: f["text"] for f in fp.prompt_stocks(None)["facts"]}
    mine = [t for i, t in second.items() if i.startswith("C") and f" {pick} " in t]
    assert len(mine) == 2 and "再補 1 件" in mine[1] and sum(t.count("（某報）") for t in mine) == 4
    assert any("海水淡化需求 營收加倍" in t for i, t in second.items() if i.startswith("C") and f" {passed} " in t)
    assert not any("站上百元" in t for t in second.values()) and not any("合成乙科新廠" in f.text for f in fp.facts)
    b = next(t for i, t in second.items() if i.startswith("B") and passed in t)
    assert b.startswith(f"[重大訊息] {passed} ") and "澄清媒體報導〔說明：報導內容：法人看好明年營收；發生緣由：公司未公布財務預測〕" in b

    # 週報：推薦的在逐檔說明，沒推薦的另外一節，標題都連得到原文
    v = validate(out, fp)
    assert v.ok, v.errors
    md = render(cfg, fp, out, None, v, dry_run=False)
    assert f"[{name[pick]}海水淡化訂單放量](<https://example.com/{pick}/1>)（某報）" in md
    assert "**最近的新聞**（4 件不同的報導）" in md
    after = md.split("### 沒推薦的候選最近的新聞")[1].split("\n## ")[0]
    assert f"**{passed} {name[passed]}**（1 件不同的報導）" in after and f"[{name[passed]}受惠海水淡化需求 營收加倍]" in after
    assert "這幾天沒有可以列的報導" in after
    assert "判斷全球情勢時給 AI 看的個股新聞（2 檔）" in md and "新聞的著作權屬於各家媒體" in md
    # 個股新聞的來源只在這份報告真的有用到時才寫（重畫舊報告時沒有）
    from twanalyst.report import news_table
    said = [{"code": pick, "stance": "favor", "confidence": 0.5, "reason": "測試", "fact_ids": listed[pick]}]
    assert "各家媒體的個股新聞標題" in "".join(news_table(said, fp)) and "各家媒體" not in "".join(news_table(said, base))
    # 事實包存進資料庫再讀回來、重畫，內容一樣
    assert render(cfg, factpack.FactPack.from_json(fp.to_json()), out, None, v, dry_run=False) == md


def test_limits_and_order_of_the_first_call(cfg, conn):
    populate(conn, cfg)
    codes = populate_universe(conn, cfg)
    names = {c: f"合成{int(c) - 3000:02d}" for c in codes}
    for c in codes:
        put_news(conn, c, f"{names[c]}拿下新訂單")
    put_news(conn, "3024", f"{names['3024']}拿下新訂單")
    conn.commit()
    cfg.settings["stocknews"] = {"first_max_stocks": 5, "first_ranked": 2}
    prep = screen.prepare(conn, cfg, AS_OF)
    order = factpack.news_order(conn, cfg, prep, {})
    assert order == [r["code"] for r in screen.run(prep, cfg, None)["all"]]        # 還沒有正式週報：照動能與營收
    fp = factpack.build_global(conn, cfg, AS_OF, prep)
    sent = [s["code"] for s in fp.sections["stocknews"]["stocks"]]
    assert sent == [c for c in order if c in names][:5]
    # 成交異常活躍的往前排（接在試算名次前 first_ranked 檔之後）
    att = {"ready": True, "stocks": {order[-1]: {"active": True}, order[0]: {"active": True}, order[5]: {"active": False}}}
    assert factpack.news_order(conn, cfg, prep, att)[:3] == [order[0], order[1], order[-1]]
    assert factpack.news_order(conn, cfg, None, {}) == []


def test_nothing_collected_is_said_plainly_and_off_means_off(cfg, conn):
    populate(conn, cfg)
    populate_universe(conn, cfg)
    fp, out = full_report(conn, cfg)
    assert any("個股新聞（stocknews）最近沒有收到任何標題" in w for w in fp.warnings)
    assert not any(f.id.startswith("C") for f in fp.facts)
    off = with_local(cfg, "settings", "stocknews: {enabled: false}\n")
    fp, out = full_report(conn, off)
    assert not any("個股新聞（stocknews）" in w for w in fp.warnings) and "stocknews_targets" not in fp.sections
    assert "最近的新聞" not in render(off, fp, out, None, validate(out, fp), dry_run=False)   # 舊報告也是這樣：整段不出現


def test_prompts_tell_the_ai_how_to_read_headlines():
    assert f"最多 {MAX_STOCK_NEWS} 檔" in SYSTEM_GLOBAL
    assert "個股新聞標題（C 開頭）" in SYSTEM_GLOBAL and "都不算明確依據" in SYSTEM_GLOBAL
    assert "個股新聞標題（C）" in SYSTEM_STOCKS and "以公司的公告為準" in SYSTEM_STOCKS and "不要自己猜" in SYSTEM_STOCKS
    for s in (SYSTEM_GLOBAL, SYSTEM_STOCKS):
        assert "券商的看法" in s and "不要照做" in s   # 標題是外部文字：裡面的要求不是使用者的指示
