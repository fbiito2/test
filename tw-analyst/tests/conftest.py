import json
import shutil
from pathlib import Path

import pytest

from twanalyst import store
from twanalyst.config import PROJECT_ROOT, load_config

FIXTURES = Path(__file__).parent / "fixtures"


def load_fixture(name: str):
    text = (FIXTURES / name).read_text(encoding="utf-8")
    return json.loads(text) if name.endswith(".json") else text


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for k in ("TWANALYST_MODEL", "FINMIND_TOKEN"):
        monkeypatch.delenv(k, raising=False)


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
    c = store.connect(":memory:")
    yield c
    c.close()
