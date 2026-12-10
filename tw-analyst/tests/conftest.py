import json
import os
import shutil
from pathlib import Path

import pytest

from twanalyst import store
from twanalyst.config import PROJECT_ROOT, load_config

FIXTURES = Path(__file__).parent / "fixtures"

# 設定這個環境變數就改用 PostgreSQL 跑整套測試（每個測試開始前清空資料庫）。
# 例：TWANALYST_TEST_DATABASE_URL=postgresql://twanalyst@127.0.0.1/twanalyst_test PGPASSWORD=... pytest
# 注意：這個資料庫的內容會被刪掉，不要指到正式資料庫。
PG_TEST_URL = os.environ.get("TWANALYST_TEST_DATABASE_URL", "").strip()


def load_fixture(name: str):
    text = (FIXTURES / name).read_text(encoding="utf-8")
    return json.loads(text) if name.endswith(".json") else text


def reset_pg(url: str) -> None:
    import psycopg

    with psycopg.connect(url, autocommit=True) as c:
        c.execute("DROP SCHEMA IF EXISTS public CASCADE")
        c.execute("CREATE SCHEMA public")


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for k in ("TWANALYST_MODEL", "FINMIND_TOKEN", "TWANALYST_DATABASE_URL"):
        monkeypatch.delenv(k, raising=False)  # 也避免測試寫進使用者設定的正式資料庫
    if PG_TEST_URL:
        reset_pg(PG_TEST_URL)
        monkeypatch.setenv("TWANALYST_DATABASE_URL", PG_TEST_URL)


@pytest.fixture(autouse=True)
def _offline(monkeypatch):
    """測試一律不連網：真的送出請求就直接失敗（要測的回應由假的 HTTP 物件提供）。
    順便清掉 FinMind 的請求計數（整個程序共用一份，不清的話上一個測試送的次數會算到下一個）。"""
    import requests

    from twanalyst.sources import finmind

    def refuse(self, method, url, *args, **kwargs):
        raise RuntimeError(f"測試不可連網：{method} {url}")

    monkeypatch.setattr(requests.Session, "request", refuse)
    finmind._SENT.clear()
    yield
    finmind._SENT.clear()


class FakeResp:
    def __init__(self, payload):
        self._payload = payload

    def json(self):
        return self._payload


class FakeFinMind:
    """假的 HTTP 客戶端，只回 FinMind 的資料集；時間自己走（sleep 不會真的等）。

    data：(資料集, 代號) → 資料列，或一個函式（收到請求參數，回傳資料列）；沒列到的回空清單。
    fail：這些代號的請求連線失敗（"*" 表示全部）。
    quota_after：送出這麼多次請求之後，伺服器開始回 402；quota_until：時間走到這一秒之後恢復正常（None＝一直 402）。"""

    def __init__(self, data=None, fail=(), quota_after=None, quota_until=None):
        self.data = dict(data or {})
        self.fail = set(fail)
        self.quota_after = quota_after
        self.quota_until = quota_until
        self.calls: list[dict] = []
        self.headers: list[dict | None] = []
        self.slept: list[float] = []
        self.now = 0.0

    def set_min_interval(self, host, seconds):
        self.min_interval = (host, seconds)

    def clock(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds

    def get(self, url, params=None, headers=None, **kw):
        from twanalyst.http import HttpError

        self.calls.append(dict(params))
        self.headers.append(headers)
        self.now += 1.0  # 每個請求算一秒
        code = params.get("data_id", "")
        if (self.quota_after is not None and len(self.calls) > self.quota_after
                and (self.quota_until is None or self.now < self.quota_until)):
            raise HttpError(url, 402, "Requests reach the upper limit.")
        if "*" in self.fail or code in self.fail:
            raise HttpError(url, None, "連線失敗：ConnectionError: 測試用的假錯誤")
        rows = self.data.get((params["dataset"], code), [])
        return FakeResp({"msg": "success", "status": 200, "data": rows(params) if callable(rows) else rows})

    def asked(self, dataset: str | None = None) -> list[str]:
        """依序列出請求過的代號（可只看某個資料集）。"""
        return [c.get("data_id", "") for c in self.calls if dataset is None or c["dataset"] == dataset]


def with_local(cfg, name: str, text: str):
    """在測試的設定目錄寫一份 <name>.local.yaml 再重新載入（和使用者覆蓋設定的方式相同）。"""
    (cfg.config_dir / f"{name}.local.yaml").write_text(text, encoding="utf-8")
    return load_config(cfg.config_dir, cfg.data_dir, cfg.reports_dir)


@pytest.fixture
def cfg(tmp_path):
    """repo 內的範例設定（只複製 *.yaml，不受使用者本機 *.local.yaml 影響）；資料與報告寫到暫存目錄。
    觀察清單用 tests/fixtures/watchlist.yaml（十檔）：repo 預設的清單只有大盤代表，測試需要多幾檔。"""
    d = tmp_path / "config"
    d.mkdir()
    for name in ("settings", "themes", "exposure", "holdings"):
        shutil.copy(PROJECT_ROOT / "config" / f"{name}.yaml", d / f"{name}.yaml")
    shutil.copy(FIXTURES / "watchlist.yaml", d / "watchlist.yaml")
    return load_config(d, tmp_path / "data", tmp_path / "reports")


@pytest.fixture
def conn():
    c = store.connect(PG_TEST_URL or ":memory:")
    yield c
    c.close()
