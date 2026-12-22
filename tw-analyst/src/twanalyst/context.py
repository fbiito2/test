from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from typing import Callable

from twanalyst.config import Config
from twanalyst.http import HttpClient
from twanalyst.store import Connection

# 台灣不實施日光節約時間，固定 UTC+8（避免 Windows 缺少時區資料庫的問題）。
TAIPEI = timezone(timedelta(hours=8), "Asia/Taipei")


def taipei_today() -> date:
    return datetime.now(TAIPEI).date()


@dataclass
class Context:
    cfg: Config
    conn: Connection
    http: HttpClient
    today: date = field(default_factory=taipei_today)
    log: Callable[[str], None] = print
    wait_for_quota: bool = False  # FinMind 每小時額度用完時：True 等到可以繼續，False 停下來等下次收集
    full_run: bool = False        # 這次收全部來源（collect 不帶 --only、report --collect）；run_collect 會設
