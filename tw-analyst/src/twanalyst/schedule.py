"""常駐排程：`twanalyst schedule` 一直執行，依台北時間定時跑收集與週報。

給 NAS 的容器用（不必另外設定系統排程）。每個工作在獨立的子程序執行，
某次失敗只會記錄下來，不會讓排程停掉。設定在 settings.yaml 的 schedule。
"""

from __future__ import annotations

import re
import shlex
import subprocess
import sys
import time as _time
from dataclasses import dataclass
from datetime import datetime, time, timedelta
from typing import Callable

from twanalyst.config import ConfigError
from twanalyst.context import TAIPEI

DAY_NAMES = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]

# 錯過的時間點在這段時間內就補跑（前一個工作跑太久）；更早的（停機、休眠）不補，只記錄
CATCH_UP = timedelta(hours=1)

_TIME = re.compile(r"([01]?\d|2[0-3]):([0-5]\d)")

# settings.yaml 沒有 schedule 時使用；和 README「排程」一節相同
DEFAULT_JOBS = [
    {"name": "collect", "days": "mon-fri", "times": ["08:00", "20:00"],
     "args": ["collect", "--only", "twse,tpex"], "run_at_start": True},
    # 中央社 RSS 每個分類只列最新 20 則；重大訊息的開放資料只給最近一個發言日（櫃買會落後一兩天）：兩個都常收
    {"name": "news", "days": "mon-sun", "times": [f"{h:02d}:00" for h in range(0, 24, 2)],
     "args": ["collect", "--only", "cna,mops"], "run_at_start": True},
    # 官方政策聲明（聯準會、中央銀行）與全球事件（地震、災害警報、疫情、預印本數量）：2026-12-13 加入
    {"name": "world", "days": "mon-sun", "times": ["07:30", "19:30"],
     "args": ["collect", "--only", "fed,cbc,usgs,gdacs,who,arxiv"], "run_at_start": True},
    # 個股新聞標題（FinMind）：07:45 收前一天（UTC）的，和週六 09:00 的週報隔一小時以上，FinMind 每小時的額度才不會互相擠掉；
    # 15:40 是補漏用的，平常沒有東西要收（2026-12-22 加入）
    {"name": "stocknews", "days": "mon-sun", "times": ["07:45", "15:40"], "args": ["collect", "--only", "stocknews"]},
    {"name": "ptt", "days": "mon-sun", "times": ["08:30", "20:30"], "args": ["collect", "--only", "ptt"]},
    {"name": "report", "days": "sat", "times": ["09:00"], "args": ["report", "--collect"]},
    # GDELT 大部分請求會被限流，一次只收得到一部分：每 2 小時收一次、每次最多 20 分鐘，從最久沒更新的接著收
    # （2026-12-13 之前和 collect 一起平日收兩次，10 個主題裡 7 個從來沒收到）。排在週報後面：週六 09:00 同時到時週報先跑
    {"name": "gdelt", "days": "mon-sun", "times": [f"{h:02d}:00" for h in range(1, 24, 2)],
     "args": ["collect", "--only", "gdelt"], "run_at_start": True},
    {"name": "backup", "days": "sun", "times": ["06:00"], "args": ["backup"]},
]


@dataclass(frozen=True)
class Job:
    name: str
    days: frozenset[int]          # 0 = 星期一
    times: tuple[time, ...]
    args: tuple[str, ...]
    run_at_start: bool = False    # 排程啟動時先跑一次（NAS 重開機後補收當天的快照）


def parse_days(spec) -> frozenset[int]:
    parts = spec if isinstance(spec, list) else str(spec).split(",")
    out: set[int] = set()
    for part in parts:
        p = str(part).strip().lower()
        if "-" in p:
            a, b = (DAY_NAMES.index(x.strip()) for x in p.split("-", 1))
            out.update(range(a, b + 1) if a <= b else [*range(a, 7), *range(0, b + 1)])
        else:
            out.add(DAY_NAMES.index(p))
    return frozenset(out)


def parse_time(v) -> time:
    # YAML 不加引號的 20:00 會被讀成整數 1200，而 time.fromisoformat("1200") 是 12:00，所以只收 "HH:MM" 字串
    m = _TIME.fullmatch(v.strip()) if isinstance(v, str) else None
    if not m:
        raise ValueError(f'時間 {v!r} 要寫成加引號的 "HH:MM"（YAML 不加引號時 20:00 會被讀成數字 1200）')
    return time(int(m[1]), int(m[2]))


def parse_args(v) -> tuple[str, ...]:
    args = tuple(shlex.split(v) if isinstance(v, str) else (str(a) for a in v))
    if not args:
        raise ValueError("args 不可以是空的")
    return args


def parse_jobs(raw) -> list[Job]:
    jobs = []
    for i, j in enumerate(raw or [], 1):
        try:
            jobs.append(Job(name=str(j.get("name") or f"job{i}"), days=parse_days(j["days"]),
                            times=tuple(sorted(parse_time(t) for t in j["times"])),
                            args=parse_args(j["args"]), run_at_start=bool(j.get("run_at_start", False))))
        except (KeyError, ValueError, TypeError, AttributeError) as e:
            raise ConfigError(f"settings 的 schedule 第 {i} 項格式不對（{type(e).__name__}: {e}）；"
                              'days 用 mon..sun（可寫 mon-fri），times 用 "HH:MM"，args 是 twanalyst 的參數清單') from e
    if not jobs or not any(j.days and j.times for j in jobs):
        raise ConfigError("settings 的 schedule 沒有任何會執行的時間")
    return jobs


def next_runs(now: datetime, jobs: list[Job]) -> tuple[datetime, list[Job]]:
    """now 之後（不含 now）最早的執行時間，以及那個時間要跑的所有工作（依設定順序）。"""
    local = now.astimezone(TAIPEI)
    for offset in range(8):
        d = local.date() + timedelta(days=offset)
        found: dict[datetime, list[Job]] = {}
        for job in jobs:
            if d.weekday() in job.days:
                for t in job.times:
                    when = datetime.combine(d, t, tzinfo=TAIPEI)
                    if when > local:
                        found.setdefault(when, []).append(job)
        if found:
            first = min(found)
            return first, found[first]
    raise ConfigError("settings 的 schedule 沒有任何會執行的時間")


TIMEOUT_RC = 124   # 工作超過時限被中止時回傳的代碼（和 GNU timeout 相同）


def subprocess_runner(cli_args: list[str], timeout_minutes: float | None = None) -> Callable[[list[str]], int]:
    """timeout_minutes：一個工作最多跑多久（settings 的 job_timeout_minutes，2026-12-12 起）。超過就中止子程序、
    回傳 TIMEOUT_RC，排程繼續；週報卡住時（例如 AI 一直沒有回完），後面的收集與備份才不會一直被擋住。"""
    def run(args: list[str]) -> int:
        cmd = [sys.executable, "-m", "twanalyst.cli", *cli_args, *args]
        try:
            return subprocess.run(cmd, timeout=timeout_minutes * 60 if timeout_minutes else None).returncode
        except subprocess.TimeoutExpired:  # subprocess.run 已經把子程序結束掉了
            print(f"[排程] 超過 {timeout_minutes:g} 分鐘還沒有結束，已中止（settings 的 job_timeout_minutes）", flush=True)
            return TIMEOUT_RC
    return run


def run_forever(jobs: list[Job], runner: Callable[[list[str]], int], log: Callable[[str], None],
                now: Callable[[], datetime] = lambda: datetime.now(TAIPEI),
                sleep: Callable[[float], None] = _time.sleep, max_rounds: int | None = None) -> None:
    def execute(job: Job) -> None:
        log(f"[排程] {now():%Y-%m-%d %H:%M:%S} 開始 {job.name}：twanalyst {' '.join(job.args)}")
        try:
            rc = runner(list(job.args))
        except Exception as e:  # 子程序起不來等：記下來，排程繼續
            log(f"[排程] {job.name} 無法執行：{e}")
            return
        log(f"[排程] {now():%Y-%m-%d %H:%M:%S} {job.name} 結束（代碼 {rc}{'，有錯誤，見上方輸出' if rc else ''}）")

    for job in jobs:
        if job.run_at_start:
            execute(job)
    last = now()  # 已處理到的時間點；下一次從它之後找
    rounds = 0
    while max_rounds is None or rounds < max_rounds:
        when, due = next_runs(last, jobs)
        names = "、".join(j.name for j in due)
        if when > now():
            log(f"[排程] 下一次：{when:%Y-%m-%d %H:%M}（台北時間）{names}")
            while (wait := (when - now()).total_seconds()) > 0:
                sleep(min(wait, 300))  # 分段睡：系統校時或休眠醒來後能及時發現
        late = now() - when
        if late > CATCH_UP:  # 停機、休眠或前一個工作跑太久：太久以前的不補跑
            last = now() - CATCH_UP
            log(f"[排程] 錯過 {when:%Y-%m-%d %H:%M} 到 {last:%Y-%m-%d %H:%M} 之間的排程，不補跑（需要的話請手動執行）")
            continue
        if late > timedelta(minutes=1):
            log(f"[排程] 補跑 {when:%Y-%m-%d %H:%M} 的 {names}（晚了 {int(late.total_seconds() // 60)} 分鐘）")
        for job in due:
            execute(job)
        last = when
        rounds += 1
