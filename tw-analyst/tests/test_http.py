import pytest
import requests

from twanalyst.http import HttpClient, HttpError


class FakeResp:
    def __init__(self, status, text="", headers=None):
        self.status_code = status
        self.text = text
        self.headers = headers or {}


class FakeSession:
    def __init__(self, responses):
        self.responses = list(responses)
        self.headers = {}
        self.calls = 0

    def get(self, url, params=None, headers=None, timeout=None):
        self.calls += 1
        self.timeout = timeout
        r = self.responses.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


def make(responses, sleeps):
    t = [0.0]

    def sleep(s):
        sleeps.append(s)
        t[0] += s

    return HttpClient("ua", session=FakeSession(responses), sleep=sleep, clock=lambda: t[0], backoff_base=1.0)


def test_retries_429_and_honors_retry_after():
    sleeps = []
    c = make([FakeResp(429, "slow down", {"Retry-After": "7"}), FakeResp(200, "ok")], sleeps)
    assert c.get("https://x.test/a").text == "ok"
    assert sleeps == [7.0]


def test_retries_connection_errors_then_succeeds():
    sleeps = []
    c = make([requests.ConnectionError("reset"), FakeResp(200, "ok")], sleeps)
    assert c.get("https://x.test/a").status_code == 200
    assert sleeps == [1.0]


def test_cloudflare_origin_error_is_retried():
    sleeps = []
    c = make([FakeResp(525, "error code: 525"), FakeResp(200, "ok")], sleeps)
    assert c.get("https://x.test/a").text == "ok"
    assert sleeps == [1.0]


def test_4xx_not_retried():
    sleeps = []
    c = make([FakeResp(403, "banned")], sleeps)
    with pytest.raises(HttpError) as e:
        c.get("https://x.test/a")
    assert e.value.status == 403 and sleeps == []


def test_custom_retry_statuses_skip_429():
    c = make([FakeResp(429, "quota")], [])
    with pytest.raises(HttpError):
        c.get("https://x.test/a", retry_statuses=(502, 503, 504))


def test_per_request_timeout_and_backoff():
    sleeps = []
    c = make([requests.Timeout("tls"), FakeResp(429, "slow"), FakeResp(200, "ok")], sleeps)
    assert c.get("https://x.test/a", timeout=(30, 120), backoff_base=30).text == "ok"
    assert sleeps == [30.0, 60.0] and c.session.timeout == (30, 120)
    c = make([FakeResp(200, "ok")], [])
    c.get("https://x.test/a")
    assert c.session.timeout == (10, 60)  # 沒給就用建立時的設定


def test_min_interval_per_host():
    sleeps = []
    c = make([FakeResp(200), FakeResp(200), FakeResp(200)], sleeps)
    c.set_min_interval("slow.test", 6)
    c.get("https://slow.test/1")
    c.get("https://slow.test/2")
    c.get("https://other.test/3")
    assert sleeps == [6.0]
