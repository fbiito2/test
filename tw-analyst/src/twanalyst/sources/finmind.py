"""FinMind（https://finmindtrade.com/）：台股歷史股價、除權息／分割／面額變更／減資參考價、大盤法人與融資；
2026-12-21 起加上美國與國際的總經序列（美股指數、美國公債殖利率、原油、臺幣匯率，見下面的 parse_macro）。

token 是選用的（環境變數 FINMIND_TOKEN）。注意事項（依 FinMind 文件與實測）：
- 流量限制：沒帶 token 每小時 300 次請求，註冊並驗證信箱後帶 token 是 600 次。本模組用到的資料集沒帶 token 也拿得到
  （2026-12-10 實測）；「一次抓全市場某一天」與還原股價（TaiwanStockPriceAdj）是付費等級才有，所以全市場歷史只能逐檔抓。
- 短時間大量 4xx 錯誤會被封鎖 IP，所以 4xx 一律不重試；402 代表額度用完，本次收集立即停止。
- 週日 00:00–03:00 維護。
- 使用條款：僅供研究參考，不可公開即時顯示、轉散布原始資料或做鏡像服務 → 資料只存在本機資料庫。"""

from __future__ import annotations

import os
from datetime import date, timedelta

from twanalyst import store
from twanalyst.context import Context
from twanalyst.http import HttpError
from twanalyst.sources import PartialFailure

URL = "https://api.finmindtrade.com/api/v4/data"
HOST = "api.finmindtrade.com"


class QuotaExceeded(RuntimeError):
    pass


def check_payload(payload: dict, dataset: str) -> list[dict]:
    if not isinstance(payload, dict) or "data" not in payload:
        raise ValueError(f"FinMind {dataset} 回應格式不符")
    status = payload.get("status")
    if status not in (200, None) or str(payload.get("msg", "success")).lower() != "success":
        raise ValueError(f"FinMind {dataset}：status={status} msg={payload.get('msg')}")
    return payload["data"] or []


def parse_prices(rows: list[dict]) -> list[dict]:
    out = []
    for r in rows:
        close = r.get("close")
        if close is None or float(close) <= 0:  # 0 代表當天沒有公布成交價
            continue
        out.append({"code": str(r["stock_id"]), "date": r["date"], "open": r.get("open"), "high": r.get("max"),
                    "low": r.get("min"), "close": float(close), "volume": r.get("Trading_Volume"),
                    "source": "finmind"})
    return out


def parse_dividend_result(rows: list[dict]) -> list[dict]:
    return [{"code": str(r["stock_id"]), "date": r["date"], "kind": "dividend", "source": "finmind",
             "before_price": r.get("before_price"), "ref_price": r.get("after_price"),
             "note": f"{r.get('stock_or_cache_dividend', '')} {r.get('stock_and_cache_dividend', '')}".strip()}
            for r in rows if r.get("after_price")]


def parse_split(rows: list[dict], codes: set[str] | None = None) -> list[dict]:
    """codes=None 表示全部代號都留（這個資料集一次回傳全市場，篩選名單裡的股票也用得到）。"""
    return [{"code": str(r["stock_id"]), "date": r["date"], "kind": "split", "source": "finmind",
             "before_price": r.get("before_price"), "ref_price": r.get("after_price"), "note": r.get("type")}
            for r in rows if (codes is None or str(r.get("stock_id")) in codes) and r.get("after_price")]


def parse_par_value(rows: list[dict], codes: set[str] | None = None) -> list[dict]:
    return [{"code": str(r["stock_id"]), "date": r["date"], "kind": "par_value", "source": "finmind",
             "before_price": r.get("before_close"), "ref_price": r.get("after_ref_close"), "note": "面額變更"}
            for r in rows if (codes is None or str(r.get("stock_id")) in codes) and r.get("after_ref_close")]


def parse_capital_reduction(rows: list[dict]) -> list[dict]:
    return [{"code": str(r["stock_id"]), "date": r["date"], "kind": "capital_reduction", "source": "finmind",
             "before_price": r.get("ClosingPriceonTheLastTradingDay"),
             "ref_price": r.get("PostReductionReferencePrice"), "note": r.get("ReasonforCapitalReduction")}
            for r in rows if r.get("PostReductionReferencePrice")]


def parse_total_institutional(rows: list[dict]) -> dict[str, list[tuple[str, float]]]:
    out: dict[str, list[tuple[str, float]]] = {}
    for r in rows:
        if r.get("buy") is None or r.get("sell") is None:
            continue
        out.setdefault(f"inst:{r['name']}:net", []).append((r["date"], float(r["buy"]) - float(r["sell"])))
    return out


def parse_total_margin(rows: list[dict]) -> dict[str, list[tuple[str, float]]]:
    out: dict[str, list[tuple[str, float]]] = {}
    for r in rows:
        if r.get("TodayBalance") is None:
            continue
        out.setdefault(f"margin:{r['name']}:TodayBalance", []).append((r["date"], float(r["TodayBalance"])))
    return out


def parse_total_return_index(rows: list[dict], index_id: str) -> list[tuple[str, float]]:
    return [(r["date"], float(r["price"])) for r in rows if r.get("price") is not None]


# 期貨三大法人的名稱（FinMind 回中文）→ 序列代號用的英文
FUT_INVESTORS = {"外資": "Foreign", "投信": "Trust", "自營商": "Dealer"}


def parse_futures_institutional(rows: list[dict]) -> dict[str, list[tuple[str, float]]]:
    """期貨三大法人（TaiwanFuturesInstitutionalInvestors）：fut:<契約>:<法人>:long_oi／short_oi（未平倉口數）。"""
    out: dict[str, list[tuple[str, float]]] = {}
    for r in rows:
        fid, who = r.get("futures_id"), r.get("institutional_investors")
        lo, sh = r.get("long_open_interest_balance_volume"), r.get("short_open_interest_balance_volume")
        if not fid or not who or lo is None or sh is None:
            continue
        name = FUT_INVESTORS.get(who, who)
        out.setdefault(f"fut:{fid}:{name}:long_oi", []).append((r["date"], float(lo)))
        out.setdefault(f"fut:{fid}:{name}:short_oi", []).append((r["date"], float(sh)))
    return out


def parse_futures_total_oi(rows: list[dict]) -> list[tuple[str, float]]:
    """期貨每日行情（TaiwanFuturesDaily）：一般交易時段（position）各月份與週契約的未平倉合計。
    價差契約（contract_date 有「/」）不算；盤後時段（after_market）的未平倉欄是 0，也不算。"""
    total: dict[str, float] = {}
    for r in rows:
        if r.get("trading_session") != "position" or "/" in str(r.get("contract_date", "")) or r.get("open_interest") is None:
            continue
        total[r["date"]] = total.get(r["date"], 0.0) + float(r["open_interest"])
    return sorted(total.items())


# ---------- 美國與國際的總經序列（settings.yaml 的 macro_series 裡 source: finmind 的；由 sources/macro.py 呼叫） ----------
# 2026-12-21 加入，取代原本向 FRED 取的那斯達克、VIX、美債殖利率、布蘭特油價、美元兌臺幣。都是不用付費的資料集
# （2026-12-21 實測帶 token 拿得到 2019 年起的每日資料）。dataset → 要取的欄位：
#   USStockPrice          美股與指數的每日行情，data_id 例：^IXIC（那斯達克綜合指數）、^VIX；取收盤 Close
#   GovernmentBondsYield  各國公債殖利率，data_id 例：United States 10-Year；取 value
#   CrudeOilPrices        原油價格，data_id 例：Brent；取 price（2026-12-20 看到的最新一筆是 12-15，晚幾個交易日）
#   TaiwanExchangeRate    外幣兌臺幣（欄位是現金與即期的買入、賣出價），data_id＝幣別（USD）；取即期買入與賣出的中間價
MACRO_FIELDS = {"USStockPrice": "Close", "GovernmentBondsYield": "value", "CrudeOilPrices": "price",
                "TaiwanExchangeRate": None}


def parse_macro(dataset: str, rows: list[dict]) -> list[tuple[str, float]]:
    if dataset not in MACRO_FIELDS:
        raise ValueError(f"FinMind 的 dataset 需為 {sorted(MACRO_FIELDS)}")
    out: dict[str, float] = {}
    for r in rows:
        if dataset == "TaiwanExchangeRate":
            buy, sell = r.get("spot_buy"), r.get("spot_sell")
            if buy is None or sell is None or float(buy) <= 0 or float(sell) <= 0:  # 沒有報價時是 -99
                continue
            v = (float(buy) + float(sell)) / 2
        else:
            raw = r.get(MACRO_FIELDS[dataset])
            if raw is None:
                continue
            v = float(raw)
            if dataset != "GovernmentBondsYield" and v <= 0:  # 價格與指數不會是 0 以下；殖利率可以是負的
                continue
        out[str(r["date"])[:10]] = v
    return sorted(out.items())


def fetch_macro(ctx: Context, entries: list, start: str) -> tuple[dict[str, list[tuple[str, float]]], list[str]]:
    """每個序列一個請求，從資料庫最後一筆往前兩週收起（沒有資料就從 start）。回傳（{序列 id: 資料列}, 錯誤）。"""
    from twanalyst.sources import resume_from

    client = Client(ctx)
    out: dict[str, list[tuple[str, float]]] = {}
    errors: list[str] = []
    try:
        for ms in entries:
            try:
                if ms.dataset not in MACRO_FIELDS or not ms.key:
                    raise ValueError(f"dataset 需為 {sorted(MACRO_FIELDS)}，並用 key 指定 data_id")
                begin = resume_from(ctx.conn, ms.source, ms.id, start)
                out[ms.id] = parse_macro(ms.dataset, client.get(ms.dataset, data_id=ms.key, start_date=begin))
            except QuotaExceeded:
                raise
            except Exception as e:  # 單一序列失敗不影響其他序列
                errors.append(f"{ms.id}: {e}")
    except QuotaExceeded as e:
        errors.append(str(e))
    return out, errors


def _next_start(last: str | None, default: str) -> str:
    if not last:
        return default
    return (date.fromisoformat(last) + timedelta(days=1)).isoformat()


# 這個程序送出 FinMind 請求的時間（HttpClient.clock 的秒數）；各收集器共用，才不會合起來超過每小時上限
_SENT: list[float] = []


class Client:
    """FinMind 請求：帶不帶 token 都能用；自己數請求次數，不超過每小時上限。"""

    def __init__(self, ctx: Context):
        token_env = ctx.cfg.s("finmind", "token_env", default="FINMIND_TOKEN")
        self.ctx = ctx
        self.token = os.environ.get(token_env, "").strip()
        self.headers = {"Authorization": f"Bearer {self.token}"} if self.token else {}
        # 比官方上限（300／600）留一點餘裕：同一個 IP 可能還有別的請求
        self.limit = int(ctx.cfg.s("finmind", "requests_per_hour", default=0) or (560 if self.token else 280))
        ctx.http.set_min_interval(HOST, float(ctx.cfg.s("finmind", "min_interval_seconds", default=1.0)))

    def used(self) -> int:
        """這個程序最近一小時送了幾次請求。"""
        now = self.ctx.http.clock()
        return sum(1 for t in _SENT if now - t < 3600)

    def _take(self) -> None:
        http = self.ctx.http
        now = http.clock()
        while _SENT and now - _SENT[0] >= 3600:
            _SENT.pop(0)
        if len(_SENT) >= self.limit:
            wait = 3600 - (now - _SENT[0]) + 5
            if not self.ctx.wait_for_quota:
                raise QuotaExceeded(f"FinMind 這一小時已送出 {len(_SENT)} 次請求（上限設為 {self.limit}），"
                                    f"約 {wait / 60:.0f} 分鐘後可以繼續；下次收集會接著補")
            self.ctx.log(f"  FinMind 這一小時已送出 {len(_SENT)} 次請求，等 {wait / 60:.0f} 分鐘再繼續")
            http.sleep(wait)
            now = http.clock()
            while _SENT and now - _SENT[0] >= 3600:
                _SENT.pop(0)
        _SENT.append(now)

    def get(self, dataset: str, **params) -> list[dict]:
        self._take()
        try:
            resp = self.ctx.http.get(URL, params={"dataset": dataset, **params}, headers=self.headers or None,
                                     retry_statuses=(502, 503, 504))
        except HttpError as e:
            if e.status == 402:
                raise QuotaExceeded(f"FinMind 額度已用完（402）：{e.message}") from e
            raise
        return check_payload(resp.json(), dataset)


EVENT_DATASETS = (("除權息", "TaiwanStockDividendResult", parse_dividend_result),
                  ("減資", "TaiwanStockCapitalReductionReferencePrice", parse_capital_reduction))


def events_due(ctx: Context, codes: list[str]) -> list[str]:
    """哪些代號該（再）查除權息：沒查過，或上次查是 finmind.events_refresh_days 天以前。"""
    days = int(ctx.cfg.s("finmind", "events_refresh_days", default=6))
    cutoff = (ctx.today - timedelta(days=days)).isoformat()
    checked = store.events_checked(ctx.conn)
    return [c for c in codes if checked.get(c, "") < cutoff]


def fetch_events(ctx: Context, codes: list[str], client: Client | None = None,
                 max_failures: int = 0) -> tuple[int, list[str], list[str]]:
    """補除權息與減資參考價（每檔 2 次請求），最近查過的代號略過。
    給追蹤標的、以及剛被篩選出來還沒有還原資料的候選股用。回傳（筆數, 錯誤, 這次沒查成的代號）。
    max_failures：連續這麼多次請求失敗就停止（0＝不停止）。產生報告時用：FinMind 連不上時不要一檔一檔等下去。"""
    todo = events_due(ctx, codes)
    if not todo:
        return 0, [], []
    client = client or Client(ctx)
    backfill = str(ctx.cfg.s("finmind", "backfill_start", default="2019-01-01"))
    today = ctx.today.isoformat()
    total, errors, done = 0, [], set()
    streak = 0
    try:
        for code in todo:
            ok = True
            for label, dataset, parse in EVENT_DATASETS:
                try:
                    total += store.upsert_events(ctx.conn, parse(client.get(dataset, data_id=code, start_date=backfill)))
                    streak = 0
                except QuotaExceeded:
                    raise
                except Exception as e:
                    ok = False
                    streak += 1
                    errors.append(f"{code} {label}: {e}")
                    if max_failures and streak >= max_failures:
                        break
            if ok:
                store.mark_events_checked(ctx.conn, code, today)
                done.add(code)
            ctx.conn.commit()
            if max_failures and streak >= max_failures:
                errors.append(f"連續 {streak} 次請求失敗，停止這次查詢")
                break
    except QuotaExceeded as e:
        errors.append(str(e))
    ctx.conn.commit()
    return total, errors, [c for c in todo if c not in done]


def collect(ctx: Context) -> int:
    from twanalyst.universe import tracked_codes

    client = Client(ctx)
    backfill = str(ctx.cfg.s("finmind", "backfill_start", default="2019-01-01"))
    today = ctx.today.isoformat()
    codes = sorted(tracked_codes(ctx.conn, ctx.cfg))
    total = 0
    errors: list[str] = []
    get = client.get
    if not client.token:
        ctx.log(f"  FinMind：沒有設定 token，以未註冊的額度執行（每小時上限 {client.limit} 次）")

    def step(label: str, fn) -> None:
        nonlocal total
        try:
            n = fn()
            total += n
            ctx.log(f"  FinMind {label}: {n} 筆")
        except QuotaExceeded:
            raise
        except Exception as e:
            errors.append(f"{label}: {e}")

    try:
        # 分割與面額變更：各一個請求就是全市場，全部存下來（篩選名單裡的股票也要用）
        step("分割", lambda: store.upsert_events(ctx.conn, parse_split(get("TaiwanStockSplitPrice"))))
        step("面額變更", lambda: store.upsert_events(
            ctx.conn, parse_par_value(get("TaiwanStockParValueChange", start_date=max(backfill, "2020-01-01")))))

        due = set(events_due(ctx, codes))
        for code in codes:
            last = store.max_date(ctx.conn, "prices", "code=? AND source='finmind'", (code,))
            start = _next_start(last, backfill)
            if start <= today:
                step(f"{code} 股價", lambda: store.upsert_prices(
                    ctx.conn, parse_prices(get("TaiwanStockPrice", data_id=code, start_date=start, end_date=today))))
            if code in due:
                before = len(errors)
                for label, dataset, parse in EVENT_DATASETS:
                    step(f"{code} {label}", lambda: store.upsert_events(
                        ctx.conn, parse(get(dataset, data_id=code, start_date=backfill))))
                if len(errors) == before:
                    store.mark_events_checked(ctx.conn, code, today)
            ctx.conn.commit()

        for idx in ("TAIEX", "TPEx"):
            last = store.max_date(ctx.conn, "series_obs", "source='finmind' AND series_id=?", (f"TRI:{idx}",))
            start = _next_start(last, backfill)
            if start <= today:
                step(f"報酬指數 {idx}", lambda: store.upsert_series(ctx.conn, "finmind", f"TRI:{idx}", parse_total_return_index(
                    get("TaiwanStockTotalReturnIndex", data_id=idx, start_date=start, end_date=today), idx)))

        last = store.max_date(ctx.conn, "series_obs", "source='finmind' AND series_id LIKE 'inst:%'")
        start = _next_start(last, backfill)
        if start <= today:
            step("大盤法人", lambda: sum(store.upsert_series(ctx.conn, "finmind", k, v) for k, v in parse_total_institutional(
                get("TaiwanStockTotalInstitutionalInvestors", start_date=start, end_date=today)).items()))

        last = store.max_date(ctx.conn, "series_obs", "source='finmind' AND series_id LIKE 'margin:%'")
        start = _next_start(last, backfill)
        if start <= today:
            step("大盤融資券", lambda: sum(store.upsert_series(ctx.conn, "finmind", k, v) for k, v in parse_total_margin(
                get("TaiwanStockTotalMarginPurchaseShortSale", start_date=start, end_date=today)).items()))

        # 期貨部位（2026-12-11 加入）：散戶多空比（小台）與外資期貨淨部位，只當週報的背景資料，不進篩選分數
        for fid in ("TX", "MTX"):
            last = store.max_date(ctx.conn, "series_obs", "source='finmind' AND series_id LIKE ?", (f"fut:{fid}:%:long_oi",))
            start = _next_start(last, backfill)
            if start <= today:
                step(f"期貨法人 {fid}", lambda: sum(store.upsert_series(ctx.conn, "finmind", k, v) for k, v in
                                                   parse_futures_institutional(get("TaiwanFuturesInstitutionalInvestors",
                                                                                   data_id=fid, start_date=start,
                                                                                   end_date=today)).items()))
        # 小台每日行情一天十幾列：一年一個請求；有一年沒抓成就停，下次從那一年接著抓
        last = store.max_date(ctx.conn, "series_obs", "source='finmind' AND series_id='fut:MTX:total_oi'")
        start = _next_start(last, backfill)
        while start <= today:
            end = min(today, f"{start[:4]}-12-31")
            before = len(errors)
            step(f"小台未平倉 {start[:4]}", lambda: store.upsert_series(ctx.conn, "finmind", "fut:MTX:total_oi", parse_futures_total_oi(
                get("TaiwanFuturesDaily", data_id="MTX", start_date=start, end_date=end))))
            if len(errors) > before:
                break
            start = (date.fromisoformat(end) + timedelta(days=1)).isoformat()
    except QuotaExceeded as e:
        errors.append(str(e))
    finally:
        ctx.conn.commit()
    if errors:
        raise PartialFailure(total, errors)
    return total
