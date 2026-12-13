"""命令列的 report 流程（全市場篩選 → 兩次 AI 呼叫 → 記錄判斷）與 status。
全部離線：資料是合成的，FinMind 與 AI 都換成假的。"""

import json

import pytest

from conftest import FakeFinMind, with_local
from test_finmind_flow import DIVIDEND, REDUCTION, dividend
from test_journal_e2e import (AS_OF, END, PICKS_HEADING, _argv, fake_ai, global_output_for, populate, populate_universe,
                              result, stocks_output_for)
from twanalyst import cli, store
from twanalyst.synthesize import SynthesisError

HOLDINGS = 'holdings:\n  - {code: "2330", shares: 1000, cost: 90.0}\n  - {code: "3024", shares: 2000, cost: 80.0}\n'


def seed(cfg, universe: bool = True) -> None:
    c = store.connect(cfg.database)
    populate(c, cfg)
    if universe:
        populate_universe(c, cfg)
    c.close()


def use_fake_finmind(monkeypatch, fake: FakeFinMind | None = None) -> FakeFinMind:
    fake = fake or FakeFinMind()
    monkeypatch.setattr(cli, "HttpClient", lambda *a, **k: fake)
    monkeypatch.setattr(cli, "taipei_today", lambda: AS_OF)
    return fake


def query(cfg, sql: str, params=()) -> list[dict]:
    c = store.connect(cfg.database)
    try:
        return [dict(r) for r in c.execute(sql, params).fetchall()]
    finally:
        c.close()


def stored(cfg, report_id: int) -> tuple[dict, dict | None]:
    row = query(cfg, "SELECT factpack_json, output_json FROM reports WHERE id=?", (report_id,))[0]
    return json.loads(row["factpack_json"]), json.loads(row["output_json"]) if row["output_json"] else None


def test_report_ranks_picks_and_records_every_role(cfg, monkeypatch, capsys):
    with_local(cfg, "holdings", HOLDINGS)
    seed(cfg)
    # 3023 在 7 月除息 1 元（除息前一天的收盤價從資料庫查，參考價＝收盤價 − 1）
    prev = query(cfg, "SELECT close FROM universe_prices WHERE code='3023' AND date='2026-07-14'")[0]["close"]
    fake = use_fake_finmind(monkeypatch, FakeFinMind({(DIVIDEND, "3023"): [dividend("3023", "2026-07-15", prev, prev - 1.0)]}))
    fake_ai(monkeypatch)

    assert cli.main(_argv(cfg, "report")) == 0
    out = capsys.readouterr().out
    assert "篩選：26 家公司 → 成交金額前 26 檔 → 有足夠歷史的 26 檔 → 候選 20 檔" in out
    assert "補候選股的除權息資料：20 檔" in out and "記錄 31 筆判斷，4 週後可驗證" in out

    fp, output = stored(cfg, 1)
    scr = fp["sections"]["screen"]
    cands, picks = scr["candidates"], output["picks"]
    assert len(cands) == 20 and picks == cands[:10] and scr["used_outlook"]
    assert scr["excluded"] == ["2317", "2330", "3024"]  # 持股與固定追蹤的不佔候選名額

    # 每一筆判斷都記下身分：推薦、進了候選但沒推薦、持股、固定追蹤（同時是持股的算持股）
    preds = query(cfg, "SELECT code, role, prob_up, base_rate, start_date FROM predictions")
    by_role: dict[str, list[str]] = {}
    for p in preds:
        by_role.setdefault(p["role"], []).append(p["code"])
    assert by_role["pick"] == picks and sorted(by_role["passed"]) == sorted(cands[10:])
    assert by_role["holding"] == ["2330", "3024"]
    assert sorted(by_role["watch"]) == sorted(c for c in cfg.target_codes() if c != "2330")
    assert len(preds) == 31 and all(p["start_date"] == END for p in preds)
    probs = {p["code"]: p["prob_up"] for p in preds}
    assert probs[picks[0]] == 0.62 and probs[cands[10]] == 0.45 and probs["2330"] == 0.6
    assert all(p["base_rate"] is not None for p in preds)

    # 候選股的除權息：每檔查兩個資料集，只查候選（持股與固定追蹤的由 collect 負責）
    assert fake.asked(DIVIDEND) == cands and fake.asked(REDUCTION) == cands and len(fake.calls) == 40
    events = query(cfg, "SELECT code, date, kind, ref_price FROM price_events WHERE source='finmind' AND code='3023'")
    assert events == [{"code": "3023", "date": "2026-07-15", "kind": "dividend", "ref_price": pytest.approx(prev - 1.0)}]
    checked = {r["code"]: r["events_checked"] for r in query(cfg, "SELECT code, events_checked FROM securities")}
    assert {c: checked.get(c) for c in cands} == {c: "2026-12-09" for c in cands}
    facts = {f["code"]: f["text"] for f in fp["facts"] if f["id"].startswith("S") and "還原" in f["text"]}
    assert "已用查得到的除權息、分割資料還原" in facts["3023"]
    assert "期間內沒有查到除權息資料（可能沒有配息，也可能還沒查）" in facts["3022"]
    assert not [w for w in fp["warnings"] if "除權息資料沒有查成" in w]

    md = (cfg.reports_dir / "2026-12-09.md").read_text(encoding="utf-8")
    assert f"## {PICKS_HEADING}" in md and "## 沒有推薦的候選" in md
    assert "| [2330 台積電](#t-2330) | 1,000 | 90.00 |" in md and "| [3024 合成24](#t-3024) | 2,000 | 80.00 |" in md
    assert (cfg.reports_dir / "2026-12-09.html").exists()

    # 同一天再做一份：除權息剛查過，不再向 FinMind 要
    assert cli.main(_argv(cfg, "report", "--dry-run")) == 0
    assert len(fake.calls) == 40 and "補候選股的除權息資料" not in capsys.readouterr().out
    dry = (cfg.reports_dir / "2026-12-09-dryrun.md").read_text(encoding="utf-8")
    assert "## 本週候選（程式篩選，共 20 檔，未經 AI 評估）" in dry and "上一份報告" in dry
    assert len(query(cfg, "SELECT 1 AS x FROM predictions")) == 31  # dry-run 不記錄判斷


def test_screen_is_redone_with_the_dividends_it_fetched(cfg, monkeypatch, capsys):
    seed(cfg)
    # 3023 在 11-18 除息 2 元：落在近 12 週裡面
    prev = query(cfg, "SELECT close FROM universe_prices WHERE code='3023' AND date='2026-11-17'")[0]["close"]
    fake = use_fake_finmind(monkeypatch, FakeFinMind({(DIVIDEND, "3023"): [dividend("3023", "2026-11-18", prev, prev - 2.0)]}))

    def numbers(report_id: int) -> tuple[float, float, list[str]]:
        fp, _ = stored(cfg, report_id)
        row = next(r for r in fp["sections"]["screen"]["rows"] if r["code"] == "3023")
        target = next(t for t in fp["targets"] if t["code"] == "3023")
        return row["ret_12w"], target["ret_12w"], fp["sections"]["screen"]["candidates"]

    # 不補除權息：名次表與逐檔資料用的都是未還原的股價
    with_local(cfg, "settings", "screen: {fetch_events: false}\n")
    assert cli.main(_argv(cfg, "report", "--dry-run")) == 0
    raw, raw_target, cands = numbers(1)
    assert raw == pytest.approx(raw_target) and fake.calls == []

    # 補到除息之後重篩一次：名次表也改用還原後的股價，和逐檔資料是同一個數字（不會一邊還原、一邊沒還原）
    with_local(cfg, "settings", "screen: {fetch_events: true}\n")
    capsys.readouterr()
    assert cli.main(_argv(cfg, "report", "--dry-run")) == 0
    adjusted, adjusted_target, again = numbers(2)
    assert adjusted == pytest.approx(adjusted_target) == pytest.approx((1 + raw) * prev / (prev - 2.0) - 1)
    # 重篩後名單沒有變，所以每檔只查一次；資料庫裡已經查過的不再查
    assert again == cands and len(fake.calls) == 40
    assert capsys.readouterr().out.count("補候選股的除權息資料") == 1


def test_report_goes_on_when_finmind_cannot_be_reached(cfg, monkeypatch, capsys):
    seed(cfg)
    # 連不上：連續失敗三次就不再試，報告照做，並說明哪些股票沒有還原配息
    down = use_fake_finmind(monkeypatch, FakeFinMind(fail={"*"}))
    assert cli.main(_argv(cfg, "report", "--dry-run")) == 0
    assert len(down.calls) == cli.EVENT_FAILURES == 3
    fp, _ = stored(cfg, 1)
    cands = fp["sections"]["screen"]["candidates"]
    warn = [w for w in fp["warnings"] if "除權息資料沒有查成" in w]
    assert len(warn) == 1 and warn[0].startswith(
        f"20 檔候選股的除權息資料沒有查成（{'、'.join(cands[:10])} 等）：它們的報酬與基準率沒有還原配息。原因：")
    assert "連線失敗" in warn[0]
    assert warn[0] in (cfg.reports_dir / "2026-12-09-dryrun.md").read_text(encoding="utf-8")

    # 額度用完（402）：查到哪算哪，剩下的下次再查
    quota = use_fake_finmind(monkeypatch, FakeFinMind(quota_after=4))
    assert cli.main(_argv(cfg, "report", "--dry-run")) == 0
    assert len(quota.calls) == 5  # 第 5 個請求被拒絕
    fp, _ = stored(cfg, 2)
    warn = [w for w in fp["warnings"] if "除權息資料沒有查成" in w]
    assert len(warn) == 1 and warn[0].startswith("18 檔候選股的除權息資料沒有查成") and "FinMind 額度已用完（402）" in warn[0]
    checked = [r["code"] for r in query(cfg, "SELECT code FROM securities WHERE events_checked IS NOT NULL ORDER BY code")]
    assert checked == sorted(cands[:2])

    # 可以在設定裡關掉：完全不向 FinMind 要資料，也沒有警示
    with_local(cfg, "settings", "screen: {fetch_events: false}\n")
    off = use_fake_finmind(monkeypatch, FakeFinMind(fail={"*"}))
    assert cli.main(_argv(cfg, "report", "--dry-run")) == 0
    assert off.calls == [] and not [w for w in stored(cfg, 3)[0]["warnings"] if "除權息資料沒有查成" in w]
    assert "補候選股的除權息資料" not in capsys.readouterr().out.split("報告：")[-2]


def test_second_step_failure_keeps_the_first_step(cfg, monkeypatch, capsys):
    seed(cfg)
    use_fake_finmind(monkeypatch)

    def stocks_fail(prompt, cfg_, client=None):
        raise SynthesisError("逾時")

    fake_ai(monkeypatch, stocks=stocks_fail)
    assert cli.main(_argv(cfg, "report")) == 2
    captured = capsys.readouterr()
    assert "AI 彙整失敗：第二步（逐檔評估）失敗：逾時" in captured.err and "記錄" not in captured.out
    path = cfg.reports_dir / "2026-12-09-ai-failed.md"
    md = path.read_text(encoding="utf-8")
    assert "**AI 彙整只完成一部分：** 第二步（逐檔評估）失敗：逾時" in md
    # 第一步的判斷照樣用上：全球情勢列出來，篩選也代入了因子展望；候選標明沒有經過逐檔評估
    assert "## 全球情勢" in md and "## 因子展望、產業傾向與新聞輿論" in md
    assert "## 本週候選（程式篩選，共 20 檔，未經 AI 評估）" in md and "## 本期推薦" not in md and "## 逐檔說明" not in md
    fp, output = stored(cfg, 1)
    assert fp["sections"]["screen"]["used_outlook"] and "macro" in fp["sections"]["screen"]["weights"]
    assert output["headline"] == "測試標題" and "targets" not in output and "picks" not in output
    assert query(cfg, "SELECT COUNT(*) AS n FROM predictions")[0]["n"] == 0  # 沒有逐檔機率就不記錄判斷
    usage = query(cfg, "SELECT input_tokens, output_tokens, cost_usd FROM reports WHERE id=1")[0]
    assert (usage["input_tokens"], usage["output_tokens"]) == (10, 5) and usage["cost_usd"] == pytest.approx(0.01)

    # render 重畫這一份：資料庫沒有存當時的錯誤訊息，但看得出只完成第一步
    path.unlink()
    assert cli.main(_argv(cfg, "render")) == 0
    again = path.read_text(encoding="utf-8")
    assert "這份報告只完成第一步（全球情勢判斷），逐檔評估當時沒有成功" in again and "## 本週候選" in again


def test_failed_calls_are_still_counted(cfg, monkeypatch, capsys):
    # 2026-12-12 起：截斷、拒答、不是 JSON 的呼叫照樣計費，用量要記進報告、資料庫與終端機輸出
    from twanalyst.synthesize import Spent
    seed(cfg)
    use_fake_finmind(monkeypatch)

    def stocks_cut(prompt, cfg_, client=None):
        raise SynthesisError("輸出達到 max_tokens 上限而被截斷", Spent(1000, 128000, 5.13, "m-fable"))

    fake_ai(monkeypatch, stocks=stocks_cut)
    assert cli.main(_argv(cfg, "report")) == 2
    captured = capsys.readouterr()
    assert "這一步已用掉輸入 1,000、輸出 128,000 tokens，估計 US$5.13，照樣計費" in captured.err
    assert "tokens：輸入 1,010、輸出 128,005，估計 US$5.14（含失敗的呼叫，照樣計費）" in captured.out
    usage = query(cfg, "SELECT input_tokens, output_tokens, cost_usd FROM reports WHERE id=1")[0]
    assert (usage["input_tokens"], usage["output_tokens"]) == (1010, 128005) and usage["cost_usd"] == pytest.approx(5.14)
    assert "照樣計費" in (cfg.reports_dir / "2026-12-09-ai-failed.md").read_text(encoding="utf-8")

    # 第一步就失敗：沒有任何結果，用掉的一樣記下來
    import twanalyst.synthesize as synth_mod

    def global_refused(prompt, cfg_, client=None):
        raise SynthesisError("模型拒答", Spent(800, 300, 0.02, "m-fable"))

    monkeypatch.setattr(synth_mod, "synthesize_global", global_refused)
    assert cli.main(_argv(cfg, "report")) == 2
    assert "tokens：輸入 800、輸出 300，估計 US$0.02（失敗的呼叫，照樣計費）" in capsys.readouterr().out
    row = query(cfg, "SELECT served_model, input_tokens, output_tokens, cost_usd, output_json FROM reports WHERE id=2")[0]
    assert (row["served_model"], row["input_tokens"], row["output_tokens"], row["output_json"]) == ("m-fable", 800, 300, None)
    assert row["cost_usd"] == pytest.approx(0.02)


def test_notes_from_the_ai_calls_show_up_in_the_report(cfg, monkeypatch):
    """API 不收完整的輸出格式定義、改用精簡的才成功時（2026-12-13）：兩次呼叫的說明都要出現在報告的警示裡。"""
    seed(cfg)
    use_fake_finmind(monkeypatch)
    import twanalyst.synthesize as synth_mod

    first = "第一次 AI 呼叫（全球情勢）：API 不收「完整的定義」，改用「精簡的定義」才成功"
    second = "第二次 AI 呼叫（逐檔評估）：API 不收「完整的定義」，改用「精簡的定義」才成功"
    monkeypatch.setattr(synth_mod, "synthesize_global",
                        lambda prompt, cfg_, client=None: result(global_output_for(prompt), notes=(first,)))
    monkeypatch.setattr(synth_mod, "synthesize_stocks",
                        lambda prompt, cfg_, client=None: result(stocks_output_for(prompt), notes=(second,)))
    assert cli.main(_argv(cfg, "report")) == 0
    md = (cfg.reports_dir / "2026-12-09.md").read_text(encoding="utf-8")
    assert f"- {first}" in md and f"- {second}" in md
    fp, _ = stored(cfg, 1)
    assert first in fp["warnings"] and second in fp["warnings"]
    assert query(cfg, "SELECT COUNT(*) AS n FROM screen_scores")[0]["n"] > 0   # 成功的週報照樣存整份篩選


def test_first_step_failure_falls_back_to_the_program_screen(cfg, monkeypatch, capsys):
    seed(cfg)
    use_fake_finmind(monkeypatch)
    import twanalyst.synthesize as synth_mod

    def global_fail(prompt, cfg_, client=None):
        raise SynthesisError("額度不足")

    monkeypatch.setattr(synth_mod, "synthesize_global", global_fail)
    monkeypatch.setattr(synth_mod, "synthesize_stocks", lambda *a, **k: pytest.fail("第一步失敗時不該做第二步"))
    assert cli.main(_argv(cfg, "report")) == 2
    captured = capsys.readouterr()
    assert "AI 彙整失敗：第一步（全球情勢判斷）失敗：額度不足" in captured.err
    md = (cfg.reports_dir / "2026-12-09-ai-failed.md").read_text(encoding="utf-8")
    assert "**AI 彙整失敗：** 第一步（全球情勢判斷）失敗：額度不足" in md
    assert "## 本週候選（程式篩選，共 20 檔，未經 AI 評估）" in md and "## 全球情勢" not in md
    fp, output = stored(cfg, 1)
    scr = fp["sections"]["screen"]
    assert output is None and not scr["used_outlook"] and set(scr["weights"]) == {"momentum", "revenue"}
    assert query(cfg, "SELECT COUNT(*) AS n FROM predictions")[0]["n"] == 0
    # 這一份的整份篩選分數不存（2026-12-13）：沒有 AI 判斷的三項；同一週有好幾份時權重檢討用最後一份，
    # 存了會蓋掉同一週正常的那一份（12-13 實際發生過：失敗的那一跑存了 522 檔，排在 12-12 那份後面）
    assert query(cfg, "SELECT COUNT(*) AS n FROM screen_scores")[0]["n"] == 0
    assert "存下整份篩選的分數" not in captured.out


def test_output_that_fails_the_checks_is_flagged_but_kept(cfg, monkeypatch, capsys):
    seed(cfg)
    use_fake_finmind(monkeypatch)

    def sloppy(prompt, cfg_, client=None):
        out = stocks_output_for(prompt)
        out["picks"] = out["picks"][:9] + ["9999"]              # 推薦了不在候選裡的代號
        out["targets"][0]["prob_up_4w"] = 1.5                   # 機率不在 0–1
        out["targets"][1]["evidence"][0]["fact_ids"] = ["Z99"]  # 引用不存在的事實
        return result(out)

    fake_ai(monkeypatch, stocks=sloppy)
    assert cli.main(_argv(cfg, "report")) == 0  # 報告照樣產生，問題標在開頭
    captured = capsys.readouterr()
    assert "AI 輸出檢查有 4 個錯誤，已標示在報告開頭" in captured.err and "記錄 29 筆判斷" in captured.out
    md = (cfg.reports_dir / "2026-12-09.md").read_text(encoding="utf-8")
    fp, output = stored(cfg, 1)
    bad, cited, dropped = (output["targets"][i]["code"] for i in (0, 1, 9))
    top = md.split("## 一句話總結")[0]
    assert "AI 輸出檢查未通過" in top
    for message in ("推薦 9999：不是這次篩出的候選", "應該推薦 10 檔，實際是 9 檔", f"標的 {bad}：prob_up_4w 不在 0–1：1.5",
                    f"標的 {cited} 證據 #1：引用了不存在的事實編號"):
        assert message in top, message
    # 機率有問題的那一檔不記錄；只是引用有問題的照樣記錄（機率本身是有效的判斷）
    roles = {p["code"]: p["role"] for p in query(cfg, "SELECT code, role FROM predictions")}
    assert bad not in roles and "9999" not in roles and len(roles) == 29
    assert roles[cited] == "pick"
    assert roles[dropped] == "passed"  # 逐檔評估了但不在推薦名單裡：算候選但沒推薦


def test_report_without_universe_data_says_what_to_do(cfg, monkeypatch, capsys):
    seed(cfg, universe=False)
    fake = use_fake_finmind(monkeypatch)
    fake_ai(monkeypatch)
    assert cli.main(_argv(cfg, "report")) == 0
    out = capsys.readouterr().out
    assert "沒有做全市場篩選：全市場的歷史股價還沒補好：請先執行 twanalyst collect" in out and fake.calls == []
    md = (cfg.reports_dir / "2026-12-09.md").read_text(encoding="utf-8")
    assert "這次沒有推薦名單：全市場的歷史股價還沒補好" in md and "## 逐檔說明" in md
    assert "這次沒有做全市場篩選：全市場的歷史股價還沒補好" in md.split("## 篩選過程")[1]
    roles = {p["role"] for p in query(cfg, "SELECT role FROM predictions")}
    assert roles == {"watch"}

    # 把全市場篩選關掉：報告裡沒有篩選這一段，其餘照舊
    with_local(cfg, "settings", "universe: {enabled: false}\n")
    assert cli.main(_argv(cfg, "report", "--dry-run")) == 0
    dry = (cfg.reports_dir / "2026-12-09-dryrun.md").read_text(encoding="utf-8")
    assert "## 篩選過程" not in dry and "## 本週候選" not in dry and "## 我的持股" in dry
    assert "screen" not in stored(cfg, 2)[0]["sections"]


def test_status_shows_holdings_and_the_universe(cfg, capsys):
    assert cli.main(_argv(cfg, "status")) == 0
    out = capsys.readouterr().out
    assert "固定追蹤：0050 元大台灣50, 2330 台積電" in out
    assert "持股：0 檔（還沒有設定：見 config/holdings.yaml 的說明）" in out
    assert "全市場篩選名單：還沒有資料（執行 twanalyst collect 後才有）" in out
    assert "固定追蹤標的的資料累積（價格來源：尚無）" in out and "判斷：已驗證 0 筆，待驗證 0 筆" in out

    with_local(cfg, "holdings", HOLDINGS)
    seed(cfg)
    c = store.connect(cfg.database)
    c.execute("UPDATE universe SET history_from=NULL WHERE code='3007'")
    c.commit()
    c.close()
    assert cli.main(_argv(cfg, "status")) == 0
    out = capsys.readouterr().out
    assert "持股：2 檔\n" in out
    assert ("全市場篩選名單：26 家公司有成交資料，取成交金額前 26 檔，其中 25 檔的歷史股價已補齊"
            "（還有 1 檔沒補，下次 collect 會接著補）") in out
    assert "固定追蹤標的的資料累積（價格來源：finmind）" in out


def test_global_output_helper_matches_what_the_cli_sends(cfg, monkeypatch):
    """第一步收到的內容裡有可以表態的因子與產業；第二步收到第一步的結論與候選名單。"""
    seed(cfg)
    use_fake_finmind(monkeypatch)
    seen: dict[str, dict] = {}
    import twanalyst.synthesize as synth_mod

    def first(prompt, cfg_, client=None):
        seen["global"] = prompt
        return result(global_output_for(prompt))

    def second(prompt, cfg_, client=None):
        seen["stocks"] = prompt
        return result(stocks_output_for(prompt))

    monkeypatch.setattr(synth_mod, "synthesize_global", first)
    monkeypatch.setattr(synth_mod, "synthesize_stocks", second)
    assert cli.main(_argv(cfg, "report")) == 0
    assert [f["factor"] for f in seen["global"]["factors"]] == list(cfg.factors)
    assert len(seen["global"]["industries"]) == 4 and "stocks" not in seen["global"]
    assert seen["stocks"]["上一步的全球判斷"]["headline"] == "測試標題" and seen["stocks"]["picks_wanted"] == 10
    assert len(seen["stocks"]["candidates"]) == 20 and seen["stocks"]["watch"] == cfg.target_codes()
    json.dumps(seen, allow_nan=False)
