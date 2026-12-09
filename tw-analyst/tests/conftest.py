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


@pytest.fixture
def cfg(tmp_path):
    """repo 內的範例設定（只複製 *.yaml，不受使用者本機 *.local.yaml 影響）；資料與報告寫到暫存目錄。"""
    d = tmp_path / "config"
    d.mkdir()
    for name in ("settings", "watchlist", "themes", "exposure"):
        shutil.copy(PROJECT_ROOT / "config" / f"{name}.yaml", d / f"{name}.yaml")
    return load_config(d, tmp_path / "data", tmp_path / "reports")


@pytest.fixture
def conn():
    c = store.connect(PG_TEST_URL or ":memory:")
    yield c
    c.close()
