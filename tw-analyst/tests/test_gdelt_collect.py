"""GDELT 收集流程（全部離線）。

2026-12-13 之前：每次從第一個主題收起、連續 2 個主題被限流就停 → 10 個主題裡 7 個從來沒有資料。
現在：每個（主題 × 新聞量／標題／語氣）是一個請求，從最久沒更新的收起；每個請求只試一次，被限流的排到最後面
等一下再試，一直到時間上限；當天收過的不重收。"""

import json
from datetime import datetime, timedelta, timezone

from conftest import load_fixture
from twanalyst import store
from twanalyst.context import Context
from twanalyst.http import HttpError
from twanalyst.sources import PartialFailure, gdelt

MODE = {"volraw": "timelinevolraw", "tone": "timelinetone", "artlist": "artlist"}


class Resp:
    def __init__(self, body: str, ctype: str = "application/json; charset=utf-8"):
        self.content = body.encode("utf-8")
        self.text = body
        self.headers = {"Content-Type": ctype}


class FakeHttp:
    """plan：(主題 key, 種類) 或 主題 key → 要先被限流幾次（整數；-1＝永遠被限流）或 "timeout"／"invalid"。
    default：沒列在 plan 裡的請求怎麼回。時間自己走：每個請求 10 秒（GDELT 的 TLS 交握就要將近 10 秒），sleep 不會真的等。"""

    def __init__(self, cfg, plan=None, default=0):
        self.by_query = {t.query: t.key for t in cfg.themes}
        self.plan = dict(plan or {})
        self.default = default
        self.calls: list[tuple[str, str]] = []
        self.max_retries: set = set()
        self.timeouts: set = set()
        self.slept: list[float] = []
        self.now = 0.0

    def set_min_interval(self, host, seconds):
        self.min_interval = (host, seconds)

    def clock(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds

    def get(self, url, params=None, headers=None, max_retries=None, **kw):
        key = self.by_query[params["query"]]
        kind = next(k for k, m in MODE.items() if m == params["mode"])
        self.calls.append((key, kind))
        self.max_retries.add(max_retries)
        self.timeouts.add(kw.get("timeout"))
        self.now += 10.0
        slot = (key, kind) if (key, kind) in self.plan else key
        what = self.plan.get(slot, self.default)
        if what == "timeout":  # 2026-12-10 在雲端環境實際收到的訊息
            raise HttpError(url, None, "連線失敗：ReadTimeout: HTTPSConnectionPool(host='api.gdeltproject.org', "
                                       "port=443): Read timed out. (read timeout=10)")
        if what == "invalid":  # GDELT 對錯誤的查詢回 200 text/html
            return Resp("Your query was too short or too long.", "text/html; charset=utf-8")
        if what:               # 還要再被限流幾次
            if slot in self.plan and what > 0:
                self.plan[slot] = what - 1
            raise HttpError(url, 429, "Please limit requests to one every 5 seconds")
        if kind == "volraw":
            return Resp(json.dumps(load_fixture("gdelt_timelinevolraw.json")))
        if kind == "tone":
            return Resp(json.dumps(load_fixture("gdelt_timelinetone.json")))
        return Resp(json.dumps({"articles": [{"url": f"https://example.com/{key}", "title": "t",
                                              "seendate": "20261207T120000Z", "domain": "example.com",
                                              "language": "English", "sourcecountry": ""}]}))


def collect(cfg, conn, http):
    """回傳（寫入筆數, PartialFailure 或 None, 紀錄）。"""
    logs: list[str] = []
    try:
        return gdelt.collect(Context(cfg=cfg, conn=conn, http=http, log=logs.append)), None, logs
    except PartialFailure as e:
        return e.rows, e, logs


def mark(conn, key: str, kinds=gdelt.KINDS, days_ago: int = 1) -> None:
    """把某個主題的某幾種資料標成「days_ago 天前的」（1＝昨天＝時間序列最新能到的那天；標題的 1＝今天收的）。"""
    now = datetime.now(timezone.utc)
    day = (now.date() - timedelta(days=days_ago)).isoformat()
    if "volraw" in kinds:
        store.upsert_series(conn, "gdelt", f"{key}:count", [(day, 1.0)])
    if "tone" in kinds:
        store.upsert_series(conn, "gdelt", f"{key}:tone", [(day, 0.0)])
    if "artlist" in kinds:
        fetched = (now - timedelta(days=days_ago - 1)).isoformat(timespec="seconds")
        store.upsert_articles(conn, [{"theme": key, "url": f"https://example.com/old-{key}", "title": "t", "seendate": None,
                                      "domain": "example.com", "language": "English", "sourcecountry": "",
                                      "fetched_at": fetched}])
    conn.commit()


def pending(cfg, conn) -> list[tuple[str, str]]:
    return [(th.key, k) for th, k in gdelt.pending_units(conn, list(cfg.themes), datetime.now(timezone.utc))]


def test_the_longest_waiting_comes_first(cfg, conn):
    keys = [t.key for t in cfg.themes]
    mark(conn, keys[0])                                    # 第 1 個主題三種都是新的：不收
    mark(conn, keys[1], kinds=("volraw",))                 # 第 2 個只有新聞量是新的
    mark(conn, keys[2], kinds=("volraw",), days_ago=5)     # 第 3 個的新聞量停在 5 天前
    mark(conn, keys[3], kinds=("tone",), days_ago=3)       # 第 4 個的語氣是 3 天前的：語氣 3 天收一次，還不用收
    mark(conn, keys[4], kinds=("tone",), days_ago=5)       # 第 5 個的語氣是 5 天前的：要收
    order = pending(cfg, conn)
    assert not [u for u in order if u[0] == keys[0]] and (keys[1], "volraw") not in order
    assert (keys[3], "tone") not in order and (keys[4], "tone") in order
    never = [(k, "volraw") for k in keys[3:]]
    assert order[:len(never)] == never                     # 從來沒有新聞量的主題最先，照設定檔的順序
    # 一樣沒收過：新聞量 → 標題 → 語氣
    assert order.index((keys[5], "volraw")) < order.index((keys[5], "artlist")) < order.index((keys[5], "tone"))
    # 有舊資料的排在從來沒收過的後面；兩個都是 5 天前的：新聞量先
    assert order[-2:] == [(keys[2], "volraw"), (keys[4], "tone")]


def test_throttled_requests_are_tried_again_after_the_others(cfg, conn):
    keys = [t.key for t in cfg.themes]
    for k in keys[3:]:
        mark(conn, k)                                      # 只剩前 3 個主題要收：9 個請求
    http = FakeHttp(cfg, {(keys[0], "volraw"): 2, (keys[1], "artlist"): 1})
    rows, err, logs = collect(cfg, conn, http)
    assert err is None and rows > 0                        # 被擋過的後來都收到了：這次算成功
    assert http.max_retries == {0} and http.timeouts == {(30.0, 120.0)}   # 每個請求只試一次；TLS 交握要將近 10 秒
    assert http.calls[:4] == [(keys[0], "volraw"), (keys[1], "volraw"), (keys[2], "volraw"), (keys[0], "artlist")]
    assert http.calls.count((keys[0], "volraw")) == 3 and http.calls.count((keys[1], "artlist")) == 2
    assert len(http.calls) == 9 + 3 and http.slept == [15.0] * 3          # 被擋一次就等 15 秒再送下一個
    assert http.calls.index((keys[0], "volraw"), 1) >= 9   # 被擋的排到最後面：第一輪 9 個都送過才輪到它
    for k in keys[:3]:                                     # 三個主題的三種資料都存進去了
        for sid in (f"{k}:count", f"{k}:norm", f"{k}:tone"):
            assert conn.execute("SELECT COUNT(*) FROM series_obs WHERE series_id=?", (sid,)).fetchone()[0] > 1
        assert conn.execute("SELECT COUNT(*) FROM articles WHERE theme=? AND url=?",
                            (k, f"https://example.com/{k}")).fetchone()[0] == 1
    assert any("要收 9 個請求，試了 12 次，收到 9 個" in line for line in logs)


def test_stops_at_the_time_limit_and_keeps_what_it_got(cfg, conn):
    keys = [t.key for t in cfg.themes]
    cfg.settings["gdelt"]["stop_after_failures"] = 0        # 只看時間上限
    http = FakeHttp(cfg, {(keys[0], "volraw"): 0}, default=-1)   # 只有第一個請求會過，其他永遠被限流
    rows, err, logs = collect(cfg, conn, http)
    assert err is not None and rows > 0
    assert 45 <= len(http.calls) <= 49 and http.now >= 1200    # 每次：請求 10 秒＋被擋後等 15 秒；20 分鐘＝1200 秒
    planned = len(keys) * 3
    assert err.errors == [f"要收 {planned} 個請求，試了 {len(http.calls)} 次，收到 1 個，還有 {planned - 1} 個沒收到"
                          "（到了這次的時間上限 20 分鐘），下次從最久沒更新的接著收"]
    n = conn.execute("SELECT COUNT(*) FROM series_obs WHERE series_id=?", (f"{keys[0]}:count",)).fetchone()[0]
    assert n > 0                                           # 收到的那一個已經存檔
    assert pending(cfg, conn)[0] == (keys[1], "volraw")    # 下一次收集不會再從它開始


def test_gives_up_after_many_failures_in_a_row(cfg, conn):
    http = FakeHttp(cfg, default="timeout")                # 完全沒有回應（也算被擋）
    rows, err, logs = collect(cfg, conn, http)
    assert rows == 0 and len(http.calls) == 12             # 出廠設定：連續 12 次就停，不白等 20 分鐘
    assert len(err.errors) == 1 and "連續 12 次被限流或沒有回應" in err.errors[0]
    assert len(set(http.calls)) == 12                      # 是 12 個不同的請求，沒有在同一個上面一直試


def test_other_errors_are_reported_and_not_retried(cfg, conn):
    keys = [t.key for t in cfg.themes]
    http = FakeHttp(cfg, {keys[0]: "invalid", keys[1]: "invalid"})
    rows, err, logs = collect(cfg, conn, http)
    assert len(http.calls) == len(keys) * 3 and len(set(http.calls)) == len(http.calls)   # 每個請求各試一次
    assert len(err.errors) == 6 and all("查詢無效" in e for e in err.errors) and http.slept == []
    assert err.errors[0].startswith(f"{keys[0]}（新聞量）: GDELT 查詢無效")
    assert rows > 0 and not any("下次" in e for e in err.errors)


def test_short_reasons():
    assert gdelt.short_reason(HttpError("u", 429, "Please limit requests to one every 5 seconds " * 20)) == "HTTP 429（GDELT 限流）"
    assert gdelt.short_reason(HttpError("u", None, "連線失敗：ReadTimeout: HTTPSConnectionPool(…)")) == "沒有回應（ReadTimeout）"
    assert gdelt.short_reason(ValueError("x" * 500)) == "x" * 300


def test_nothing_is_asked_again_on_the_same_day(cfg, conn):
    for t in cfg.themes:
        mark(conn, t.key)
    http = FakeHttp(cfg)
    rows, err, logs = collect(cfg, conn, http)
    assert rows == 0 and err is None and http.calls == [] and any("今天的都收過了" in line for line in logs)
