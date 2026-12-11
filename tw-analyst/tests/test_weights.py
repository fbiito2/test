"""權重檢討（2026-12-11 加入）：每份正式週報存整份篩選的分數、期滿後算報酬、累積到門檻在週報出一節。
全部離線、合成資料。"""

import random
from datetime import date, timedelta

import pytest

from test_cli_flow import query, seed, stored, use_fake_finmind
from test_journal_e2e import END, _argv, fake_ai
from twanalyst import cli, store, universe, weights

FIRST = date(2027, 1, 1)


def add_report(conn, as_of: str, dry: int = 0) -> int:
    rid = store.insert_returning_id(conn, "INSERT INTO reports(created_at, as_of, dry_run) VALUES (?,?,?)",
                                    (store.utcnow(), as_of, dry))
    conn.commit()
    return rid


def fake_week(conn, start: date, rng: random.Random, effect: dict, dry: int = 0, scored: bool = True, n: int = 60) -> int:
    """一週的整份篩選（報告在隔天）。scored：直接存成已經算好報酬，報酬 ＝ Σ effect[項目] × 分數 ＋ 雜訊。"""
    rid = add_report(conn, (start + timedelta(days=1)).isoformat(), dry)
    rows, rets = [], {}
    for i in range(n):
        parts = {"macro": rng.gauss(0, 1), "momentum": rng.gauss(0, 1), "revenue": rng.gauss(0, 1),
                 "industry": rng.choice([-0.5, 0.0, 0.0, 0.0, 0.8]), "news": rng.choice([-3.0] + [0.0] * 6 + [3.0])}
        code = str(1000 + i)
        rows.append({"code": code, "rank": i + 1, "score": sum(parts.values()), **parts})
        rets[code] = sum(effect.get(p, 0.0) * v for p, v in parts.items()) + rng.gauss(0, 0.05)
    assert weights.save(conn, rid, {"market_last": start.isoformat(), "all": rows}, 28) == n
    if scored:
        for code, ret in rets.items():
            conn.execute("UPDATE screen_scores SET outcome_return=?, scored_at=? WHERE report_id=? AND code=?",
                         (ret, store.utcnow(), rid, code))
        conn.commit()
    return rid


def test_review_tells_which_part_works(conn, cfg):
    rng = random.Random(3)
    for w in range(20):
        fake_week(conn, FIRST + timedelta(weeks=w), rng, {"momentum": 0.02, "macro": -0.02, "news": 0.01})
    rv = weights.review(conn, cfg, FIRST + timedelta(weeks=19, days=29), full=True)
    assert (rv["saved"], rv["scored"], rv["matured"]) == (20, 20, 20)
    by = {p["part"]: p for p in rv["parts"]}
    assert list(by) == ["macro", "industry", "news", "momentum", "revenue", "score"]
    assert by["momentum"]["verdict"] == "有效" and by["momentum"]["spread"] > 0.03 and by["momentum"]["hit"] >= 0.8
    assert by["macro"]["verdict"] == "反向，建議檢討" and by["macro"]["spread"] < -0.03
    assert by["news"]["verdict"] == "有效"           # AI 看好的減看壞的
    assert by["revenue"]["verdict"] == "還看不出來"  # 沒有關係的那一項
    assert by["momentum"]["weight"] == 0.16 and by["score"]["weight"] is None and by["momentum"]["weeks"] == 20
    # 不到門檻的不下結論
    assert weights.verdict(12, 9.0, 13) == "樣本還不夠"
    assert weights.verdict(60, 0.3, 13) == "一年看不出效果，建議檢討" and weights.verdict(30, 0.3, 13) == "還看不出來"


def test_section_is_due_once_every_13_matured_weeks(conn, cfg):
    rng = random.Random(5)
    for w in range(17):   # 第 13 週以後的還沒期滿：還沒有報酬
        fake_week(conn, FIRST + timedelta(weeks=w), rng, {}, scored=w < 13)
    today = FIRST + timedelta(weeks=16, days=1)   # 第 17 份週報：第 13 週剛好期滿，上一份週報時只有 12 週
    rv = weights.review(conn, cfg, today)
    assert (rv["matured"], rv["scored"], rv["due"]) == (13, 13, True)
    assert len(rv["parts"]) == 6 and all(p["weeks"] <= 13 for p in rv["parts"])
    fake_week(conn, FIRST + timedelta(weeks=17), rng, {}, scored=False)
    nxt = weights.review(conn, cfg, today + timedelta(weeks=1))
    assert (nxt["matured"], nxt["due"], nxt["parts"]) == (14, False, None)
    # 跳過一份週報（12 → 14）也不會漏；之後每 13 週一次
    assert weights.is_due(14, 12, 13, 13) and weights.is_due(26, 25, 13, 13)
    assert not weights.is_due(25, 14, 13, 13) and not weights.is_due(12, 11, 13, 13)


def test_only_formal_reports_and_the_last_one_of_each_week_count(conn, cfg):
    rng = random.Random(9)
    fake_week(conn, FIRST, rng, {})
    redo = fake_week(conn, FIRST, rng, {})                                  # 同一週重做：用這一份
    fake_week(conn, FIRST + timedelta(weeks=1), rng, {}, dry=1)             # dry-run 不算
    gone = fake_week(conn, FIRST + timedelta(weeks=2), rng, {})             # 報告刪掉了就不算
    conn.execute("DELETE FROM reports WHERE id=?", (gone,))
    conn.commit()
    assert [w["report_id"] for w in weights._weeks(conn)] == [redo]


def test_returns_are_filled_in_once_the_window_is_over(cfg):
    seed(cfg)
    c = store.connect(cfg.database)
    try:
        codes = [r["code"] for r in c.execute("SELECT code FROM universe WHERE member=1 ORDER BY code").fetchall()]
        end = date.fromisoformat(END)
        start = end - timedelta(days=35)
        rows = [{"code": code, "rank": i + 1, "score": 0.0} for i, code in enumerate(codes)]
        old = add_report(c, (start + timedelta(days=1)).isoformat())
        new = add_report(c, END)
        weights.save(c, old, {"market_last": start.isoformat(), "all": rows}, 28)   # 期滿日的行情已經有了
        weights.save(c, new, {"market_last": END, "all": rows}, 28)                 # 還沒期滿
        assert weights.score_pending(c) == len(codes)
        got = {r["code"]: r["outcome_return"] for r in
               c.execute("SELECT code, outcome_return FROM screen_scores WHERE report_id=?", (old,)).fetchall()}
        series = universe.series_bulk(c, codes)
        want = {code: series[code].ret_between(start, start + timedelta(days=28), 10) for code in codes}
        assert all(v is not None for v in want.values()) and got == pytest.approx(want)
        left = c.execute("SELECT COUNT(*) AS n FROM screen_scores WHERE report_id=? AND scored_at IS NULL", (new,)).fetchone()
        assert left["n"] == len(codes) and weights.score_pending(c) == 0   # 算過的不重算
    finally:
        c.close()


def test_report_saves_the_whole_screen_and_says_where_the_review_stands(cfg, monkeypatch, capsys):
    seed(cfg)
    use_fake_finmind(monkeypatch)
    fake_ai(monkeypatch)
    assert cli.main(_argv(cfg, "report")) == 0
    assert "存下整份篩選的分數：26 檔" in capsys.readouterr().out
    rows = query(cfg, "SELECT start_date, horizon_days, rank, macro, momentum, revenue, scored_at FROM screen_scores "
                      "WHERE report_id=1 ORDER BY rank")
    assert len(rows) == 26 and {r["start_date"] for r in rows} == {END} and {r["horizon_days"] for r in rows} == {28}
    assert [r["rank"] for r in rows] == list(range(1, 27)) and all(r["scored_at"] is None for r in rows)
    assert all(r["macro"] is not None and r["momentum"] is not None for r in rows)
    fp, _ = stored(cfg, 1)
    assert "all" not in fp["sections"]["screen"]                 # 整份分數不放進事實包
    assert fp["sections"]["weight_review"]["saved"] == 1
    md = (cfg.reports_dir / "2026-12-09.md").read_text(encoding="utf-8")
    assert "- 權重檢討：已存 1 週的整份篩選分數，其中 0 週已滿 4 週" in md and "## 權重檢討" not in md

    assert cli.main(_argv(cfg, "report", "--dry-run")) == 0
    assert len(query(cfg, "SELECT 1 AS x FROM screen_scores")) == 26   # dry-run 不存
    capsys.readouterr()
    assert cli.main(_argv(cfg, "weights")) == 0
    out = capsys.readouterr().out
    assert "已存 1 週的整份篩選分數（正式週報），0 週已經算好 4 週後的報酬" in out and "還沒有可以算成績的週" in out


def test_due_section_is_rendered(cfg):
    from twanalyst import report

    rv = {"due": True, "scored": 13, "saved": 17, "matured": 13, "min_weeks": 13, "every": 13, "horizon_days": 28,
          "first": "2027-01-01", "last_scored": "2027-03-26",
          "parts": [{"part": "momentum", "label": "12週動能", "weight": 0.16, "weeks": 13, "spread": 0.031, "hit": 0.85,
                     "ic": 0.12, "t": 2.4, "verdict": "有效"}]}
    status = report.weight_review_status(rv)
    section = "\n".join(report.weight_review_section(rv))
    assert status == ["- 權重檢討：這一期到了，見下一節（13 週的整份篩選分數）。"]
    assert section.startswith("## 權重檢討") and "| 12週動能 | 0.16 | 13 | +3.10% | 85% | +0.12 | +2.4 | 有效 |" in section
    assert "13 週大約只相當於 3 段不重疊的期間" in section
    assert report.weight_review_section(dict(rv, due=False)) == [] and report.weight_review_status(None) == []
