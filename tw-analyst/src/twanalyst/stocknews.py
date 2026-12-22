"""個股新聞標題的整理（純計算，不連網、不呼叫 AI）：從一堆標題裡挑出「這家公司發生什麼事」。

標題來自 FinMind 的 TaiwanStockNews（收集在 sources/stocknews.py，存在 stock_news 表）。2026-12-22 加入：在那之前台灣的媒體
只直接收中央社，一份週報 20 檔候選只有 1 檔有任何個股新聞，推薦的 10 檔全都沒有——AI 看得到營收成長，看不到為什麼成長。

FinMind 給的清單什麼都有，同一則新聞又常被好幾家轉載（2026-12-22 抽 61 檔看一天：375 則裡 93 則是論壇貼文、87 則是個股頁面
與排行），所以交給 AI 之前要：
  1. 丟掉不是新聞的（noise_kind）：論壇貼文、個股頁面、買賣超與漲跌排行、大盤的盤前盤後整理、例行的法說會通知。
  2. 丟掉只報漲跌、沒說原因的（也在 noise_kind）：股價本來就有，「漲停」不是理由。
  3. 標題不是在講這檔的不要（news.StockMatcher.about）：公司名稱剛好含在別的詞裡、或其實是名稱較長的另一家公司。
  4. 同一件事的報導合成一件（group），記下有幾家報導。
  5. 標題有講到原因或事件的排前面（REASON），再看有幾家報導、新的優先。
標題只代表媒體報導了什麼；「法人」「外資」的獲利預估與目標價是券商的看法，不是公司公布的數字（提示詞有寫）。"""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta, timezone
from typing import Iterable

from twanalyst.store import Connection

TAIPEI = timezone(timedelta(hours=8))

# ---------- 名稱 ----------

_SUFFIX = re.compile(r"(?:-KY|-DR|-創|\*)+$")


def bare_name(name: str) -> str:
    """證交所、櫃買的簡稱去掉註記：「世芯-KY」→「世芯」、「國巨*」→「國巨」、「聯友金屬-創」→「聯友金屬」。媒體的標題通常不寫註記。"""
    return _SUFFIX.sub("", str(name or "").strip())


def base_name(name: str) -> str:
    """同 bare_name，但去掉之後只剩三個以下英文字母的不去（「GIS-KY」還是「GIS-KY」）：那幾個字母也是很多別的東西的縮寫，
    拿去比對任何標題會配錯。"""
    bare = bare_name(name)
    return str(name).strip() if bare.isascii() and len(bare) <= 3 else bare


# ---------- 不是新聞的 ----------

# 論壇貼文：連存都不存（網友個人的發言，不是新聞）。論壇的名字只看來源欄，不看標題：新聞標題也會提到它們
FORUM = re.compile(r"爆料同學會|股市爆料|熱門話題｜|討論牆")
FORUM_SOURCES = {"PTT", "批踢踢", "批踢踢實業坊", "Dcard", "Mobile01"}
# 其餘不是「這家公司發生什麼事」的，正規表示式；設定檔 stocknews.noise 可以整份換掉
DEFAULT_NOISE = (
    # 個股頁面與工具
    r"個股概覽|走勢圖|即時行情|個股資訊|歷史股價|個股盤勢解析",
    # 籌碼、排行、名單、權證專欄（「百分點」「零股利」不算）
    r"買賣超|[買賣]超[股前]|法人買超|誰在大[買賣]|起漲訊號|零股(?![利息])|排行榜|今日漲停股|權證|價內外|選逾|鉅額成交|成交量\s*TOP|金包銀之|(?<!百)分點",
    # 大盤的盤前盤後整理
    r"盤前要聞|台股盤[前中後]|台股[開早]盤|台股交易回顧|晨間解析|台股雷達|盤[前後]解析",
    # 例行的法說會通知（內容要等法說會之後的報導）
    r"召開法人說明會|舉辦之法人說明會|法說會時間",
)
_NOISE = re.compile("|".join(DEFAULT_NOISE))
# 名單與整理類的欄目：標題有講到公司發生什麼事（EVENT，光有題材不算）才留
_LISTS = re.compile(r"注意股|處置股|強勢股|漲停股|熱門族群|半導體早報|市場變化日報|受邀參加")
# 大盤的漲跌（「台股收漲 N 點」「指數漲近 N 點」），和電腦自動產生的盤中快報（「【時:分 即時新聞】…漲停」「盤中速報 - …」）
_INDEX = re.compile(r"(?:台股|大盤|指數|加權)[^，。！？!?]{0,14}?\d[\d,.]*\s*點|(?:台股|大盤)[^，。！？!?]{0,6}(?:連\d紅|連\d黑|收漲|收跌)")
_ROBOT = re.compile(r"【\s*\d{1,2}[:：]\d{2}\s*即時新聞\s*】|^盤中速報")

# 股價漲跌的說法。「上漲」「新高」「支撐」「突破」單獨出現時不一定在講股價（合約價上漲、載客數創新高、良率突破），所以不列，
# 或要接著價格的字才算（2026-12-22 用真實標題查過：225 則「只報漲跌」裡只有 14 則是單靠這些字，其中幾則其實在講營運）
PRICE = re.compile(
    r"漲停|跌停|亮燈|大漲|大跌|重挫|崩跌|暴跌|暴漲|狂飆|飆漲|飆破|飆逾|急拉|急殺|強彈|股價|反彈\s*\d|回檔|收漲|收跌|收紅|收黑|翻紅|翻黑|"
    r"站[上回穩]\s*[\d百千萬月季年均]|收復|失守|跌破|突破\s*[\d,.]+\s*元|突破.{0,4}(?:大關|關卡|均線|月線|季線|年線|前高)|"
    r"漲逾|跌逾|漲近|跌近|漲幅|跌幅|漲\s*\d|跌\s*\d|[攻衝]\s*[\d,.]+\s*[元點]|連\s*\d+\s*[漲跌紅黑日上下]|爆量|成交[量值額王]|"
    r"月線|季線|年線|均線|K線|K棒|籌碼|續抱|追高|目標值|多空|強勢[漲反表]|長紅|長黑")
# 公司或它的生意發生什麼事
EVENT = re.compile(
    r"營收|獲利|盈餘|EPS|每股(?:純益|盈餘|賺)|純益|毛利|業外|業內|財測|展望|營運|業績|業務|成長|衰退|銷量|銷售|外銷|出口|市占|訂單|接單|出貨|交貨|產能|良率|"
    r"擴產|減產|擴廠|建廠|設廠|新廠|關廠|遷廠|動土|啟用|投產|量產|資本支出|斥資|砸\S{0,6}億|投資\S{0,8}[億元]|擴大投資|增資|減資|募資|私募|認購|可轉債|"
    r"公司債|CB案|掛牌|併購|收購|合併|入股|買下|股權|處分|出售|標售|轉投資|子公司|合作|結盟|聯手|攜手|簽約|長約|解約|備忘錄|策略|授權|專利|侵權|採用|獲選|"
    r"認證|新藥|臨床|藥證|核准|補助|得標|標案|統包|工程|漲價|調漲|降價|報價|(?:運|合約|現貨|油|鋼|銅|電|紙|面板|原料)價|價格[大上走調下回戰]|匯損|匯兌|"
    r"售罄|賣光|完售|熱賣|搶購|缺貨|缺料|供不應求|缺口|需求|庫存|旺季|淡季|運量|載客|來客|會員|客戶|受惠|商機|布局|佈局|切入|打入|搶攻|新品|新產品|追單|急單|"
    r"轉單|拉貨|成分股|納入|剔除|引擎|推出|發表|開幕|目標價|評等|升評|降評|調升|調降|上修|下修|看好|看旺|看壞|看淡|示警|股利|股息|配息|配股|庫藏股|法說|"
    r"董事會|董座|董事長|總經理|執行長|辭任|請辭|退休|接班|改選|經營權|裁員|徵才|加薪|年終|訴訟|被訴|起訴|判刑|判決|賠償|和解|搜索|內線|掏空|裁罰|罰鍰|開罰|"
    r"違規|澄清|資安|駭客|勒索|外洩|火災|大火|起火|失火|氣爆|爆炸|遇襲|擱淺|工安|故障|停工|停產|罷工|召回|下架|違約|暫停交易|下市|管制|黑名單|關稅|禁令|制裁|"
    r"暫扣|豁免|轉型|轉盈|虧損|轉虧")
# 市場在談的題材與大環境：比只報漲跌多一點，但沒說這家公司怎麼了
THEME = re.compile(
    r"題材|供應鏈|衛星|太空|光通訊|矽光子|CPO|量子|機器人|無人機|軍工|資料中心|伺服器|記憶體|DRAM|NAND|HBM|DDR|電動車|儲能|核能|電網|散熱|先進封裝|"
    r"CoWoS|ASIC|矽晶圓|中東|地緣|戰事|停火")
# 有講到原因：用來分辨「只報漲跌」和排先後。沒有漲跌字樣的標題，有沒有這些詞都會留
REASON = re.compile(f"{EVENT.pattern}|{THEME.pattern}")


def is_forum(title: str, source: str | None = None) -> bool:
    return bool(FORUM.search(title or "")) or str(source or "").strip() in FORUM_SOURCES


def noise_kind(title: str, noise: re.Pattern = _NOISE) -> str | None:
    """這個標題為什麼不算新聞；算新聞就回傳 None。"""
    t = title or ""
    if is_forum(t):
        return "論壇貼文"
    if noise.search(t) or (_LISTS.search(t) and not EVENT.search(t)):
        return "個股頁面、排行與例行整理"
    if _ROBOT.search(t) or _INDEX.search(t):
        return "大盤漲跌與自動快報"
    if PRICE.search(t) and not REASON.search(t):
        return "只報漲跌"
    return None


# ---------- 標題 ----------

# 媒體網站接在標題後面的分類名稱（「… - 頭條新聞 - 新聞 - 某理財網」）
_SECTION = re.compile(r"\s*[-–—]\s*(?:頭條新聞|新聞|上市櫃|證券|產業|日報|財經|股市|科技|國際|要聞|即時|台股|個股|焦點|生活)\s*$")
# 用「|」「｜」接在最後面的一段：像網站的欄目、媒體或記者名字的才切（「…| 個股情報| 股市」「…| 王小明 | 財經」）；
# 很多標題用它隔開兩句話（「…訂單看到明年｜某公司營收創高」），那種要留著
_PIPE = re.compile(r"\s*[|｜]\s*([^|｜]{1,24})$")
_SITE = re.compile(r"(?:豐雲學堂.*|.{0,8}(?:報|網|新聞|快訊|股市|情報|財經|話題|分析|觀點|雜誌|周刊|週刊)|[一-鿿]{2,4})")


def drop_source(title: str, source: str | None) -> str:
    """去掉標題最後面的媒體名稱（另外有 source 欄，不必再出現一次）。"""
    t = " ".join(str(title or "").split())
    src = " ".join(str(source or "").split())
    if src and t.casefold().endswith(src.casefold()) and len(t) > len(src):
        t = t[:-len(src)].rstrip(" -–—|｜")
    return t


def clean_title(title: str, source: str | None = None) -> str:
    """去掉標題後面的媒體名稱與網站分類。"""
    t = drop_source(title, source)
    while True:
        cut = _SECTION.sub("", t)
        m = _PIPE.search(cut)
        if m:
            tail = m.group(1).strip()
            if _SITE.fullmatch(tail) and not REASON.search(tail) and not PRICE.search(tail):
                cut = cut[:m.start()]
        cut = cut.rstrip()
        if cut == t or len(cut) < 4:
            return t
        t = cut


# ---------- 同一件事的報導合成一件 ----------

# 轉載別家文章的平台與券商、自動產生文章的網站：同一件事有原本的媒體時，用原本的那一則
REPOSTERS = {"CMoney", "CMoney投資網誌", "LINE TODAY", "TradingView", "聚財網", "鉅亨號", "口袋證券", "永豐金證券", "Yahoo股市", "Yahoo新聞",
             "Yahoo奇摩股市", "Yahoo奇摩新聞", "MSN", "Google News"}
# 兩個標題共有的「連續兩個字」占比較短那個標題的比例，到這裡就當成同一件事。2026-12-22 用三天的標題人工看過：
# 0.55～0.8 之間併起來的幾乎都是同一件事；併錯的多半隔了兩天以上（每週固定的排行專欄），所以另外限制時間
SAME_EVENT = 0.55
SAME_EVENT_HOURS = 36


def _grams(title: str, drop: Iterable[str] = ()) -> set[str]:
    t = title
    for w in drop:   # 公司名稱與代號每個標題都有，留著會讓短標題看起來都很像
        if w:
            t = t.replace(w, "")
    k = re.sub(r"[^0-9A-Za-z一-鿿]+", "", t).lower()
    return {k[i:i + 2] for i in range(len(k) - 1)}


def _time(published: str) -> datetime | None:
    try:
        return datetime.strptime(str(published)[:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def group(rows: list[dict], drop: Iterable[str] = ()) -> list[dict]:
    """rows 是同一檔股票的標題（每筆有 title、source、link、published）。回傳合併後的清單，每筆多一個 outlets（幾家媒體報導）。
    代表的那一則：有原本媒體的先用原本媒體的，其次用最早的。"""
    drop = list(drop)
    clusters: list[dict] = []
    for r in sorted(rows, key=lambda r: r["published"]):
        g, at = _grams(r["title"], drop), _time(r["published"])
        home = None
        for c in clusters:
            small = min(len(g), len(c["grams"]))
            near = at is None or c["at"] is None or at - c["at"] <= timedelta(hours=SAME_EVENT_HOURS)
            if small and near and len(g & c["grams"]) / small >= SAME_EVENT:
                home = c
                break
        if home is None:
            clusters.append({"grams": g, "at": at, "rows": [r]})
        else:
            home["rows"].append(r)
    out = []
    for c in clusters:
        best = min(c["rows"], key=lambda r: (r.get("source") in REPOSTERS, r["published"]))
        out.append({**best, "outlets": len({r.get("source") for r in c["rows"]})})
    return out


def rank_key(item: dict) -> tuple:
    """有講到原因或事件的先，其次有比較多家報導的，再來是新的。"""
    return (not REASON.search(item["title"]), -min(int(item.get("outlets") or 1), 5), tuple(-ord(ch) for ch in item["published"]))


# ---------- 從資料庫取最近幾天的 ----------

def utc_text(d: datetime) -> str:
    return d.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def taipei_day(published: str) -> str:
    """「2026-12-21 23:56:00」（UTC）→「12-22」（台北）。"""
    t = _time(published)
    return t.astimezone(TAIPEI).strftime("%m-%d") if t else "—"


def window(as_of: date, days: int) -> tuple[str, str]:
    """報告日與之前 days 天的 UTC 起訖（不含結束）。從上週同一天的 00:00 起：週報是週六早上出的，上週六早上以後的新聞
    上一份還沒看到，只往前數 6 天的話就沒有任何一份會看到。"""
    day = datetime(as_of.year, as_of.month, as_of.day, tzinfo=TAIPEI)
    return utc_text(day - timedelta(days=days)), utc_text(day + timedelta(days=1))


def week(conn: Connection, cfg, as_of: date, names: dict[str, str], matcher) -> dict:
    """最近幾天每檔股票的新聞（names：代號 → 名稱，只看這些；matcher：news.matcher_for 的比對器，用來確認標題真的在講那家公司）。回傳：
    {"days", "n_raw": 收到幾則, "dropped": {原因: 則數}, "first"／"last": 資料的起訖（台北日期）,
     "stocks": {代號: [合併後的新聞，重要的在前]}}；沒有新聞的股票不在 stocks 裡。"""
    days = int(cfg.s("stocknews", "days", default=7))
    own = [str(p) for p in cfg.s("stocknews", "noise", default=None) or [] if str(p)]
    noise = re.compile("|".join(own)) if own else _NOISE
    lo, hi = window(as_of, days)
    rows: dict[str, list[dict]] = {}
    dropped: dict[str, int] = {}
    n_raw, first, last = 0, None, None
    for r in conn.execute("SELECT code, published, title, source, link FROM stock_news WHERE published>=? AND published<? "
                          "ORDER BY published", (lo, hi)).fetchall():
        code = r["code"]
        if code not in names:
            continue
        n_raw += 1
        first, last = first or r["published"], r["published"]
        title = clean_title(r["title"], r["source"])
        why = noise_kind(matcher.without_names(title), noise)
        if why is None:
            whole = drop_source(r["title"], r["source"])   # 公司名稱可能寫在被切掉的那一段，所以用沒切過的檢查
            if not matcher.about(code, whole):
                why = "標題不是在講這檔"
        if why:
            dropped[why] = dropped.get(why, 0) + 1
            continue
        rows.setdefault(code, []).append({"title": title, "source": r["source"], "link": r["link"], "published": r["published"]})
    stocks = {code: sorted(group(v, (names[code], bare_name(names[code]), code)), key=rank_key) for code, v in rows.items()}
    return {"days": days, "n_raw": n_raw, "dropped": dropped, "stocks": stocks,
            "first": taipei_day(first) if first else None, "last": taipei_day(last) if last else None}


def item_text(it: dict) -> str:
    """給 AI 看的一件：「12-21 標題（某某網等 3 家）」。"""
    more = f"等 {it['outlets']} 家" if int(it.get("outlets") or 1) > 1 else ""
    return f"{taipei_day(it['published'])} {it['title']}（{it.get('source') or '—'}{more}）"


def stock_text(code: str, name: str, items: list[dict], total: int, days: int, rest: bool = False) -> str:
    """一檔股票一筆事實。rest：前面已經有一筆事實列過幾件，這一筆是其餘的。"""
    shown = sorted(items, key=lambda it: it["published"], reverse=True)
    head = (f"[個股新聞] {code} {name}：" + ("再補 " if rest else f"最近 {days} 天 {total} 件不同的報導" + ("，列出 " if total > len(items) else ""))
            + (f"{len(items)} 件" if rest or total > len(items) else ""))
    return head + "：" + "；".join(item_text(it) for it in shown)
