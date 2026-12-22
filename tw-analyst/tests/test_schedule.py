"""常駐排程：設定解析、下一次執行時間、補跑規則，以及 schedule 指令啟動時的檢查。"""

import signal
from datetime import datetime, timedelta, timezone

import pytest
import yaml

from twanalyst import cli, schedule, store
from twanalyst.config import ConfigError
from twanalyst.context import TAIPEI

DEFAULT = schedule.parse_jobs(schedule.DEFAULT_JOBS)


def at(y, mo, d, h, mi=0):
    return datetime(y, mo, d, h, mi, tzinfo=TAIPEI)


def test_weekdays_used_below():
    assert [at(2026, 12, d, 0).strftime("%a") for d in (7, 9, 10, 11, 12, 13)] == ["Mon", "Wed", "Thu", "Fri", "Sat",
                                                                                   "Sun"]


def test_shipped_settings_match_the_defaults(cfg):
    jobs = schedule.parse_jobs(cfg.s("schedule"))
    assert jobs == DEFAULT
    collect, news_job, world_job, stocknews_job, ptt_job, report, gdelt_job, backup = jobs
    assert collect.days == {0, 1, 2, 3, 4} and [t.strftime("%H:%M") for t in collect.times] == ["08:00", "20:00"]
    assert collect.args == ("collect", "--only", "twse,tpex") and collect.run_at_start
    # 中央社 RSS 每個分類只列最新的 20 則、重大訊息只給最近一個發言日：每天每 2 小時收一次
    assert news_job.days == set(range(7)) and [t.strftime("%H:%M") for t in news_job.times] == [
        f"{h:02d}:00" for h in range(0, 24, 2)]
    assert news_job.args == ("collect", "--only", "cna,mops") and news_job.run_at_start
    # 官方政策聲明與全球事件：每天兩次（2026-12-13 加入）
    assert world_job.days == set(range(7)) and [t.strftime("%H:%M") for t in world_job.times] == ["07:30", "19:30"]
    assert world_job.args == ("collect", "--only", "fed,cbc,usgs,gdacs,who,arxiv") and world_job.run_at_start
    # 個股新聞（2026-12-22 加入）：早上那次和週六 09:00 的週報隔一小時以上（FinMind 的額度算每小時，兩邊加起來會超過）
    assert stocknews_job.days == set(range(7)) and [t.strftime("%H:%M") for t in stocknews_job.times] == ["07:45", "15:40"]
    assert stocknews_job.args == ("collect", "--only", "stocknews") and not stocknews_job.run_at_start
    assert stocknews_job.times[0].hour * 60 + stocknews_job.times[0].minute + 60 < 9 * 60
    assert ptt_job.days == set(range(7)) and [t.strftime("%H:%M") for t in ptt_job.times] == ["08:30", "20:30"]
    assert ptt_job.args == ("collect", "--only", "ptt") and not ptt_job.run_at_start
    assert report.days == {5} and report.args == ("report", "--collect") and not report.run_at_start
    # GDELT 大部分請求會被限流：自己每 2 小時收一次（奇數整點，和新聞錯開）；2026-12-13 之前和 collect 一起平日收兩次，
    # 10 個主題裡 7 個從來沒收到。排在週報後面：週六 09:00 同時到的時候週報先跑
    assert gdelt_job.days == set(range(7)) and [t.strftime("%H:%M") for t in gdelt_job.times] == [
        f"{h:02d}:00" for h in range(1, 24, 2)]
    assert gdelt_job.args == ("collect", "--only", "gdelt") and gdelt_job.run_at_start
    assert jobs.index(report) < jobs.index(gdelt_job)
    assert backup.days == {6} and backup.args == ("backup",) and not backup.run_at_start
    # 排程裡收集的來源都是真的存在的來源
    from twanalyst.collect import SOURCES
    for j in jobs:
        if j.args[:2] == ("collect", "--only"):
            assert set(j.args[2].split(",")) <= set(SOURCES)


def test_a_job_that_runs_too_long_is_stopped(cfg, monkeypatch, capsys):
    # 2026-12-12 起每個工作有時限：週報卡住時，後面的收集與備份才不會一直被擋住
    import subprocess
    from types import SimpleNamespace

    asked = []

    def too_long(cmd, timeout=None):
        asked.append(timeout)
        raise subprocess.TimeoutExpired(cmd, timeout)

    monkeypatch.setattr(schedule.subprocess, "run", too_long)
    assert schedule.subprocess_runner(["--config-dir", "x"], 180)(["report"]) == schedule.TIMEOUT_RC == 124
    assert asked == [180 * 60] and "超過 180 分鐘還沒有結束，已中止" in capsys.readouterr().out

    def fine(cmd, timeout=None):
        asked.append(timeout)
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(schedule.subprocess, "run", fine)
    assert schedule.subprocess_runner([])(["collect"]) == 0 and asked[-1] is None   # 沒設時限就不限
    assert cfg.s("job_timeout_minutes") == 180 and cfg.s("ai_call_timeout_minutes") == 60   # 出廠設定


def test_days_times_and_args_formats():
    assert schedule.parse_days("sat-mon") == {5, 6, 0}
    assert schedule.parse_days("mon, wed,FRI") == {0, 2, 4}
    assert schedule.parse_days(["tue", "thu"]) == {1, 3}
    job, = schedule.parse_jobs([{"days": "sun", "times": ["20:00", "7:05"], "args": "collect --only 'twse,tpex'"}])
    assert job.name == "job1" and job.args == ("collect", "--only", "twse,tpex")
    assert [t.strftime("%H:%M") for t in job.times] == ["07:05", "20:00"]


@pytest.mark.parametrize("entry, words", [
    ({"days": "mon", "times": [1200], "args": ["status"]}, "加引號"),  # YAML 把不加引號的 20:00 讀成 1200
    ({"days": "mon", "times": ["24:00"], "args": ["status"]}, '"HH:MM"'),
    ({"days": "monday", "times": ["08:00"], "args": ["status"]}, "mon..sun"),
    ({"days": "mon", "times": ["08:00"], "args": []}, "不可以是空的"),
    ({"days": "mon", "times": ["08:00"]}, "KeyError"),
])
def test_bad_entries_are_rejected(entry, words):
    with pytest.raises(ConfigError) as e:
        schedule.parse_jobs([entry])
    assert "第 1 項" in str(e.value) and words in str(e.value)


def test_unquoted_yaml_time_is_rejected_not_misread():
    raw = yaml.safe_load("- {days: mon, times: [20:00], args: [status]}")
    assert raw[0]["times"] == [1200]
    with pytest.raises(ConfigError):
        schedule.parse_jobs(raw)


def test_a_schedule_that_never_runs_is_rejected():
    for raw in ([], None, [{"days": [], "times": ["08:00"], "args": ["status"]}]):
        with pytest.raises(ConfigError):
            schedule.parse_jobs(raw)


def test_next_runs():
    collect, news_job, world_job, stocknews_job, ptt_job, report, gdelt_job, backup = DEFAULT
    # 同一時間到的工作一起回傳，依設定順序
    assert schedule.next_runs(at(2026, 12, 11, 19), DEFAULT) == (at(2026, 12, 11, 19, 30), [world_job])
    assert schedule.next_runs(at(2026, 12, 11, 19, 30), DEFAULT) == (at(2026, 12, 11, 20), [collect, news_job])
    # 正好在執行時間上不算「之後」
    assert schedule.next_runs(at(2026, 12, 11, 20), DEFAULT) == (at(2026, 12, 11, 20, 30), [ptt_job])
    assert schedule.next_runs(at(2026, 12, 11, 20, 30), DEFAULT) == (at(2026, 12, 11, 21), [gdelt_job])
    assert schedule.next_runs(at(2026, 12, 11, 21), DEFAULT) == (at(2026, 12, 11, 22), [news_job])
    # 週六 09:00 週報和 GDELT 同時到：週報排前面
    assert schedule.next_runs(at(2026, 12, 12, 8, 30), DEFAULT) == (at(2026, 12, 12, 9), [report, gdelt_job])
    assert schedule.next_runs(at(2026, 12, 13, 5), DEFAULT) == (at(2026, 12, 13, 6), [news_job, backup])
    assert schedule.next_runs(at(2026, 12, 14, 7, 30), DEFAULT) == (at(2026, 12, 14, 7, 45), [stocknews_job])
    assert schedule.next_runs(at(2026, 12, 14, 7, 45), DEFAULT) == (at(2026, 12, 14, 8), [collect, news_job])
    # 其他時區的時間先換算成台北時間（UTC 11:30 = 台北 19:30）
    assert schedule.next_runs(datetime(2026, 12, 11, 11, 30, tzinfo=timezone.utc), DEFAULT)[0] == at(2026, 12, 11, 20)
    # 同一時間的工作一起回傳，依設定順序
    both = schedule.parse_jobs([{"name": "a", "days": "mon-sun", "times": ["08:00"], "args": ["score"]},
                                {"name": "b", "days": "fri", "times": ["08:00"], "args": ["status"]}])
    assert [j.name for j in schedule.next_runs(at(2026, 12, 11, 7), both)[1]] == ["a", "b"]
    assert [j.name for j in schedule.next_runs(at(2026, 12, 12, 7), both)[1]] == ["a"]


class FakeClock:
    def __init__(self, start, jumps=()):
        self.t = start
        self.jumps = list(jumps)  # 每次 sleep 額外跳過的時間（模擬 NAS 休眠）
        self.sleeps = []

    def now(self):
        return self.t

    def sleep(self, seconds):
        assert 0 < seconds <= 300
        self.sleeps.append(seconds)
        self.t += timedelta(seconds=seconds)
        if self.jumps:
            self.t += self.jumps.pop(0)


def label(args):
    """collect --only x 記成 x（預設排程裡有好幾個 collect），其他記指令名稱。"""
    return args[2] if args[:2] == ["collect", "--only"] else args[0]


DAILY = "twse,tpex"
NEWS = "cna,mops"
WORLD = "fed,cbc,usgs,gdacs,who,arxiv"
GDELT = "gdelt"


def run(jobs, clock, rounds, durations=None):
    calls, logs = [], []

    def runner(args):
        calls.append((label(args), clock.t))
        clock.t += (durations or {}).get(args[0], timedelta(minutes=2))
        return 0

    schedule.run_forever(jobs, runner, logs.append, now=clock.now, sleep=clock.sleep, max_rounds=rounds)
    return calls, logs


def test_runs_follow_the_schedule():
    clock = FakeClock(at(2026, 12, 11, 19))
    calls, logs = run(DEFAULT, clock, rounds=6)
    assert calls == [(DAILY, at(2026, 12, 11, 19)), (NEWS, at(2026, 12, 11, 19, 2)),   # run_at_start 的四項，
                     (WORLD, at(2026, 12, 11, 19, 4)), (GDELT, at(2026, 12, 11, 19, 6)),  # 依設定的順序一個接一個
                     (WORLD, at(2026, 12, 11, 19, 30)),
                     (DAILY, at(2026, 12, 11, 20)), (NEWS, at(2026, 12, 11, 20, 2)),   # 同時到：一個接一個跑
                     ("ptt", at(2026, 12, 11, 20, 30)),
                     (GDELT, at(2026, 12, 11, 21)),
                     (NEWS, at(2026, 12, 11, 22)),
                     (GDELT, at(2026, 12, 11, 23))]
    assert any("下一次：2026-12-11 20:00（台北時間）collect、news" in m for m in logs)
    assert not any("錯過" in m or "補跑" in m for m in logs)
    # 週六 09:00 週報先跑、GDELT 接在後面；週日 06:00 新聞與備份同時到
    clock = FakeClock(at(2026, 12, 12, 8, 45))
    calls, logs = run(DEFAULT, clock, rounds=25)
    assert [c for c in calls if c[0] in ("report", "backup")] == [("report", at(2026, 12, 12, 9)),
                                                                  ("backup", at(2026, 12, 13, 6, 2))]
    assert calls[4:6] == [("report", at(2026, 12, 12, 9)), (GDELT, at(2026, 12, 12, 9, 2))]
    assert calls[-2:] == [(NEWS, at(2026, 12, 13, 6)), ("backup", at(2026, 12, 13, 6, 2))]
    # 一天裡 GDELT 每 2 小時一次（奇數整點）、全球事件兩次
    day = [c for c in calls if at(2026, 12, 12, 9, 30) < c[1] < at(2026, 12, 13, 6)]
    assert [c[1].hour for c in day if c[0] == GDELT] == [11, 13, 15, 17, 19, 21, 23, 1, 3, 5]
    assert [c[1].strftime("%H:%M") for c in day if c[0] == WORLD] == ["19:30"]
    assert not any("錯過" in m or "補跑" in m for m in logs)


def test_slots_late_by_up_to_an_hour_are_caught_up_and_older_ones_skipped():
    jobs = schedule.parse_jobs([{"name": "a", "days": "mon-sun", "times": ["08:00"], "args": ["collect"]},
                                {"name": "b", "days": "mon-sun", "times": ["09:00"], "args": ["score"]},
                                {"name": "c", "days": "mon-sun", "times": ["10:00"], "args": ["status"]}])
    clock = FakeClock(at(2026, 12, 9, 7))
    calls, logs = run(jobs, clock, rounds=3, durations={"collect": timedelta(minutes=150)})  # a 跑到 10:30
    assert calls == [("collect", at(2026, 12, 9, 8)),
                     ("status", at(2026, 12, 9, 10, 30)),  # 10:00 晚了 30 分鐘：補跑
                     ("collect", at(2026, 12, 10, 8))]     # 09:00 晚了 90 分鐘：不補跑
    assert any("錯過 2026-12-09 09:00 到 2026-12-09 09:30" in m for m in logs)
    assert any("補跑 2026-12-09 10:00 的 c（晚了 30 分鐘）" in m for m in logs)


def test_after_a_long_sleep_only_the_last_hour_is_caught_up():
    clock = FakeClock(at(2026, 12, 7, 7), jumps=[timedelta(days=3, hours=13, minutes=25)])  # 醒來時是星期四 20:38
    calls, logs = run(DEFAULT, clock, rounds=2)
    assert calls == [(DAILY, at(2026, 12, 7, 7)), (NEWS, at(2026, 12, 7, 7, 2)),
                     (WORLD, at(2026, 12, 7, 7, 4)), (GDELT, at(2026, 12, 7, 7, 6)),
                     (DAILY, at(2026, 12, 10, 20, 38)), (NEWS, at(2026, 12, 10, 20, 40)),   # 星期四 20:00 的補跑
                     ("ptt", at(2026, 12, 10, 20, 42))]                                      # 星期四 20:30 的補跑
    # 星期四 19:00 的 GDELT 與 19:30 的全球事件晚了超過 1 小時：不補跑（下一個時段會收）
    assert any("錯過 2026-12-07 07:30 到 2026-12-10 19:38" in m for m in logs)


def test_a_failing_job_does_not_stop_the_schedule():
    jobs = schedule.parse_jobs([{"name": "x", "days": "mon-sun", "times": ["08:00", "09:00"], "args": ["score"],
                                 "run_at_start": True}])
    results = iter([OSError("找不到程式"), 3, 0])
    logs = []

    def runner(args):
        r = next(results)
        if isinstance(r, Exception):
            raise r
        return r

    clock = FakeClock(at(2026, 12, 9, 7))
    schedule.run_forever(jobs, runner, logs.append, now=clock.now, sleep=clock.sleep, max_rounds=2)
    assert any("x 無法執行：找不到程式" in m for m in logs)
    assert any("x 結束（代碼 3，有錯誤" in m for m in logs)
    assert any("x 結束（代碼 0）" in m for m in logs)


def _argv(cfg):
    return ["--config-dir", str(cfg.config_dir), "--data-dir", str(cfg.data_dir), "--reports-dir", str(cfg.reports_dir)]


def _set_schedule(cfg, jobs):
    (cfg.config_dir / "settings.local.yaml").write_text(yaml.safe_dump({"schedule": jobs}), encoding="utf-8")


@pytest.mark.parametrize("args, words", [(["colect"], "不是有效的 twanalyst 指令：colect"),
                                         (["--data-dir", "x", "schedule"], "不能再執行 schedule"),
                                         (["report", "--dryrun"], "不是有效的 twanalyst 指令")])
def test_schedule_command_checks_jobs_at_startup(cfg, capsys, monkeypatch, args, words):
    monkeypatch.setattr(schedule, "run_forever", lambda *a, **k: pytest.fail("不該開始排程"))
    _set_schedule(cfg, [{"name": "x", "days": "mon", "times": ["08:00"], "args": args}])
    assert cli.main([*_argv(cfg), "schedule"]) == 2
    assert words in capsys.readouterr().err


def test_schedule_command_runs_jobs_with_the_same_settings(cfg, monkeypatch, capfd):
    monkeypatch.setattr(signal, "signal", lambda *a: None)  # 不要換掉 pytest 的訊號處理
    _set_schedule(cfg, [{"name": "check", "days": "mon-sun", "times": ["08:00"], "args": ["status"]}])
    seen = {}

    def fake_run_forever(jobs, runner, log, **kw):
        seen["rc"] = runner(list(jobs[0].args))  # 真的開子程序跑 twanalyst status

    monkeypatch.setattr(schedule, "run_forever", fake_run_forever)
    assert cli.main([*_argv(cfg), "schedule"]) == 0
    assert seen["rc"] == 0
    out = capfd.readouterr().out
    assert "[排程] check：mon、tue、wed、thu、fri、sat、sun 08:00 → twanalyst status" in out
    # 子程序用的是同一份設定與資料庫（--config-dir 等參數、環境變數都有傳下去）
    assert f"\n資料庫：{store.describe(cfg.database)}\n" in out
