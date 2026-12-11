"""GDELT 收集流程：持續被限流時提早停止、保留已成功的部分；其他錯誤不觸發提早停止。全部離線。"""

import json

import pytest

from conftest import load_fixture
from twanalyst.context import Context
from twanalyst.http import HttpError
from twanalyst.sources import PartialFailure, gdelt


class Resp:
    def __init__(self, body: str, ctype: str = "application/json; charset=utf-8"):
        self.content = body.encode("utf-8")
        self.text = body
        self.headers = {"Content-Type": ctype}


class FakeHttp:
    """plan：主題 key → "ok" | "throttle"（429）| "invalid"（GDELT 對錯誤查詢回 200 text/html）"""

    def __init__(self, cfg, plan):
        self.by_query = {t.query: t.key for t in cfg.themes}
        self.plan = plan
        self.calls: list[tuple[str, str]] = []
        self.max_retries: set = set()
        self.waits: set = set()

    def set_min_interval(self, host, seconds):
        pass

    def get(self, url, params=None, headers=None, max_retries=None, **kw):
        key = self.by_query[params["query"]]
        self.calls.append((key, params["mode"]))
        self.max_retries.add(max_retries)
        self.waits.add((kw.get("timeout"), kw.get("backoff_base")))
        what = self.plan.get(key, "ok")
        if what == "throttle":
            raise HttpError(url, 429, "Please limit requests to one every 5 seconds")
        if what == "timeout":  # 2026-12-10 在雲端環境實際收到的訊息
            raise HttpError(url, None, "連線失敗：ReadTimeout: HTTPSConnectionPool(host='api.gdeltproject.org', "
                                       "port=443): Read timed out. (read timeout=10)")
        if what == "invalid":
            return Resp("Your query was too short or too long.", "text/html; charset=utf-8")
        if params["mode"] == "timelinevolraw":
            return Resp(json.dumps(load_fixture("gdelt_timelinevolraw.json")))
        if params["mode"] == "timelinetone":
            return Resp(json.dumps(load_fixture("gdelt_timelinetone.json")))
        return Resp(json.dumps({"articles": [{"url": f"https://example.com/{key}", "title": "t",
                                              "seendate": "20261207T120000Z", "domain": "example.com",
                                              "language": "English", "sourcecountry": ""}]}))


def run(cfg, conn, plan):
    http = FakeHttp(cfg, plan)
    logs: list[str] = []
    with pytest.raises(PartialFailure) as e:
        gdelt.collect(Context(cfg=cfg, conn=conn, http=http, log=logs.append))
    return http, logs, e.value


def test_stops_after_consecutive_throttled_themes(cfg, conn):
    keys = [t.key for t in cfg.themes]
    http, logs, err = run(cfg, conn, {keys[1]: "throttle", keys[2]: "throttle"})
    assert [k for k, _ in http.calls] == [keys[0]] * 3 + [keys[1], keys[2]]  # 第 4 個主題之後不再請求
    assert http.max_retries == {2}
    # TLS 交握要將近 10 秒：連線逾時放寬到 30 秒；被限流時第 1 次重試等 30 秒
    assert http.waits == {((30.0, 120.0), 30.0)}
    assert "略過" in err.errors[-1] and keys[3] in err.errors[-1]
    assert any("失敗" in line for line in logs)
    n = conn.execute("SELECT COUNT(*) FROM series_obs WHERE series_id=?", (f"{keys[0]}:count",)).fetchone()[0]
    assert n > 0 and err.rows > 0  # 第一個主題的資料已存檔


def test_other_errors_do_not_stop_collection(cfg, conn):
    keys = [t.key for t in cfg.themes]
    http, logs, err = run(cfg, conn, {keys[0]: "invalid", keys[1]: "invalid", keys[2]: "throttle"})
    assert {k for k, _ in http.calls} == set(keys)  # 每個主題都有嘗試
    assert len(err.errors) == 3 and "查詢無效" in err.errors[0]


def test_throttle_and_timeout_messages_are_short(cfg, conn):
    keys = [t.key for t in cfg.themes]
    http, logs, err = run(cfg, conn, {keys[0]: "timeout", keys[1]: "throttle"})
    assert err.errors[0] == f"{keys[0]}: 沒有回應（ReadTimeout）"
    assert err.errors[1] == f"{keys[1]}: HTTP 429（GDELT 限流）"
    assert "略過" in err.errors[2]  # 沒有回應也算被限流：連續 2 個主題就停止
    assert [k for k, _ in http.calls] == [keys[0], keys[1]]
