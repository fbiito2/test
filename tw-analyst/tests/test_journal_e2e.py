"""端到端（全部離線）：合成資料庫 → 事實包 → 報告 → 記錄判斷 → 期滿驗證，以及命令列 report 流程。
價格、總經、新聞與預測市場都是合成數字；營收與估值使用 tests/fixtures 的證交所／櫃買中心開放資料片段。"""

import json
import re
from datetime import date

import numpy as np
import pandas as pd
import pytest

from conftest import load_fixture
from twanalyst import cli, factpack, journal, store
from twanalyst.report import render
from twanalyst.sources import tpex, twse
from twanalyst.synthesize import SynthesisResult
from twanalyst.validate import validate

AS_OF = date(2026, 12, 9)
END = "2026-12-08"


def ds(d) -> str:
    return d.strftime("%Y-%m-%d")


def walk(rng, n, start, vol, drift=0.0):
    return start * np.cumprod(1 + rng.normal(drift, vol, n))


def populate(conn, cfg) -> None:
    rng = np.random.default_rng(7)
    days = pd.bdate_range("2022-01-03", END)
    n = len(days)

    def put(source, sid, values, idx=days):
        store.upsert_series(conn, source, sid, [(ds(d), float(v)) for d, v in zip(idx, values)])

    nasdaq = walk(rng, n, 12000, 0.012, 0.0004)
    put("fred", "NASDAQCOM", nasdaq)
    months = pd.date_range("2022-01-01", "2026-10-01", freq="MS")
    for fs in cfg.fred_series:
        if fs.id == "NASDAQCOM":
            continue
        if fs.freq == "daily":
            put("fred", fs.id, walk(rng, n, 50, 0.005))
        else:
            put("fred", fs.id, [100 + 0.3 * i for i in range(len(months))], months)
    put("gpr", "GPRD", walk(rng, n, 120, 0.03))
    for sid in ("GPR", "GPRC_TWN", "GPRC_CHN", "GPRC_USA"):
        put("gpr", sid, walk(rng, len(months), 1.0, 0.05), months)

    # 標的：週報酬部分跟著那斯達克
    nret = np.r_[0, nasdaq[1:] / nasdaq[:-1] - 1]
    for i, t in enumerate(cfg.targets):
        px = 100 * np.cumprod(1 + (0.3 + 0.1 * i) * nret + rng.normal(0.0002, 0.012, n))
        store.upsert_prices(conn, [{"code": t.code, "date": ds(d), "close": round(float(v), 2), "source": "finmind"}
                                   for d, v in zip(days, px)])
    put("twse", "TAIEX", walk(rng, n, 17000, 0.01))
    put("twse", "TradeValue", rng.uniform(3e11, 5e11, n))
    put("finmind", "TRI:TAIEX", walk(rng, n, 30000, 0.01))
    put("finmind", "inst:Foreign_Investor:net", rng.normal(0, 1e10, n))
    put("finmind", "inst:Investment_Trust:net", rng.normal(0, 2e9, n))
    put("finmind", "margin:MarginPurchaseMoney:TodayBalance", walk(rng, n, 2.5e11, 0.004))

    # GDELT：最近 100 天，近 7 天熱度升高
    gd = pd.date_range(end=END, periods=100)
    for th in cfg.themes:
        put("gdelt", f"{th.key}:count", [300 if d >= gd[-7] else 100 for d in gd], gd)
        put("gdelt", f"{th.key}:norm", [1e5] * len(gd), gd)
        put("gdelt", f"{th.key}:tone", rng.normal(-1, 0.3, len(gd)), gd)
    store.upsert_articles(conn, [{"theme": cfg.themes[0].key, "url": "https://example.com/a", "title": "Synthetic headline",
                                  "seendate": "20261207T120000Z", "domain": "example.com", "language": "English",
                                  "sourcecountry": "", "fetched_at": "2026-12-08T00:00:00+00:00"}])

    store.upsert_pm_markets(conn, [{"market_id": "1001", "event_slug": "synthetic", "event_title": "Synthetic event",
                                    "question": "Will the synthetic event happen?", "end_date": "2026-12-31",
                                    "volume": 250000.0, "prob_yes": 0.40, "one_week_change": 0.10,
                                    "updated_at": "2026-12-09T00:00:00+00:00", "query": "taiwan", "active": 1}])
    store.upsert_series(conn, "polymarket", "1001", [("2026-12-02", 0.35), ("2026-12-09", 0.40)])

    codes = set(cfg.target_codes())
    store.upsert_revenue(conn, twse.parse_revenue(load_fixture("twse_t187ap05_L.json"), "twse"))
    store.upsert_revenue(conn, twse.parse_revenue(load_fixture("tpex_t187ap05_O.json"), "tpex"))
    store.upsert_valuation(conn, twse.parse_bwibbu(load_fixture("twse_bwibbu_all.json"), codes))
    store.upsert_valuation(conn, tpex.parse_peratio(load_fixture("tpex_peratio.json"), codes))
    store.upsert_events(conn, [{"code": "2330", "date": "2026-12-17", "kind": "cash_dividend",
                                "source": "twse_twt48u", "cash_amount": 5.0}])
    for src in ("fred", "gpr", "gdelt"):
        store.record_run(conn, src, "2026-12-08T00:00:00+00:00", "ok", 10)
    conn.commit()


def output_for(prompt: dict) -> dict:
    """依事實包產生一份格式正確的 AI 輸出（測試用）。"""
    facts = [f["id"] for f in prompt["facts"]]
    first = {p: next(f for f in facts if f.startswith(p)) for p in "MNTX"}
    targets = []
    for t in prompt["targets"]:
        rel = t["related_fact_ids"] or [first["M"]]
        targets.append({"code": t["code"], "prob_up_4w": 0.6 if t["code"] == "2330" else 0.5, "thesis": "測試",
                        "evidence": [{"point": "依據", "fact_ids": rel[:1]}],
                        "counter_evidence": [{"point": "反方", "fact_ids": [first["M"]]}],
                        "invalidation": "測試失效條件", "watch_next": []})
    return {"headline": "測試標題", "global_summary": "摘要",
            "top_changes": [{"title": "變化", "detail": "說明", "taiwan_impact": "影響", "fact_ids": [first["N"], first["M"]]}],
            "scenarios": [{"name": n, "probability": p, "description": "", "triggers": [], "fact_ids": [first["T"]]}
                          for n, p in (("base", 0.5), ("bull", 0.3), ("bear", 0.2))],
            "transmission": [{"driver": "美股", "channel": "科技股評價", "affected_codes": ["2330"], "direction": "positive",
                              "confidence": "low", "fact_ids": [first["X"]]}],
            "targets": targets, "sensitivity_notes": "", "data_gaps": []}


@pytest.fixture
def db(conn, cfg):
    populate(conn, cfg)
    return conn


def test_factpack_has_every_layer(db, cfg):
    fp = factpack.build(db, cfg, AS_OF)
    prefixes = {f.id[0] for f in fp.facts}
    assert set("MNHPTSDXEJ") <= prefixes, prefixes
    assert len(fp.ids()) == len(fp.facts)  # 編號不重複
    by_code = {t["code"]: t for t in fp.targets}
    assert set(by_code) == set(cfg.target_codes())
    for t in fp.targets:
        assert 0 < t["base_rate"] < 1 and t["base_rate_n"] >= 52
        assert t["last_date"] == END
        assert set(t["related_fact_ids"]) <= fp.ids()
    assert any(f.text.startswith("[事件] 台積電(2330) 預計 2026-12-17 除息") for f in fp.facts)
    pm = next(f for f in fp.facts if f.id.startswith("P"))
    assert "+5.0 個百分點" in pm.text and "本機紀錄" in pm.text  # 用自己存的序列算週變化
    json.dumps(fp.to_prompt(), allow_nan=False)  # 送給 AI 的內容不可有 NaN
    fp2 = factpack.FactPack.from_json(fp.to_json())
    assert [(f.id, f.text) for f in fp2.facts] == [(f.id, f.text) for f in fp.facts]


def test_render_links_resolve(db, cfg):
    fp = factpack.build(db, cfg, AS_OF)
    dry = render(cfg, fp, None, None, None, dry_run=True)
    assert "dry-run" in dry and "## 曝險假設與歷史檢驗" in dry and "## AI 摘要" in dry
    failed = render(cfg, fp, None, None, None, dry_run=False, error="找不到憑證")
    assert "**AI 彙整失敗：** 找不到憑證" in failed and "dry-run" not in failed

    out = output_for(fp.to_prompt())
    v = validate(out, fp, cfg.target_codes())
    assert v.ok, v.errors
    synth = SynthesisResult(output=out, model="m", served_model="m-served", fallback_ran=True, input_tokens=1000,
                            output_tokens=200, cost_usd=None, stop_reason="end_turn")
    md = render(cfg, fp, out, synth, v, dry_run=False)
    assert "## 標的判斷" in md and "伺服器端備援模型" in md and "AI 輸出檢查未通過" not in md
    anchors = set(re.findall(r'<a id="fact-([A-Z]\d+)"></a>', md))
    assert anchors == fp.ids()
    assert set(re.findall(r"\(#fact-([A-Z]\d+)\)", md)) <= anchors  # 每個引用都連得到附錄


def test_score_and_track_record(conn):
    days = pd.bdate_range("2026-10-01", "2026-12-04")
    store.upsert_prices(conn, [{"code": "2330", "date": ds(d), "close": 110.0 if d >= pd.Timestamp("2026-12-01") else 100.0,
                                "source": "finmind"} for d in days])
    conn.execute("INSERT INTO reports(id, as_of, dry_run) VALUES (1, '2026-11-07', 0)")
    preds = [{"code": "2330", "prob_up": 0.7, "base_rate": 0.6, "start_date": "2026-11-06"},  # 期滿 12/04：上漲 10%
             {"code": "2317", "prob_up": 0.5, "base_rate": None, "start_date": None}]       # 沒有價格：不記錄
    assert journal.record_predictions(conn, 1, preds, 4) == 1
    conn.execute("INSERT INTO reports(id, as_of, dry_run) VALUES (2, '2026-11-28', 0)")
    journal.record_predictions(conn, 2, [{"code": "2330", "prob_up": 0.5, "base_rate": 0.6, "start_date": "2026-11-27"}], 4)

    scored = journal.score_pending(conn)
    assert [(s["report_id"], s["up"]) for s in scored] == [(1, 1)]
    assert scored[0]["return"] == pytest.approx(0.10)
    assert scored[0]["brier"] == pytest.approx(0.09) and scored[0]["base_brier"] == pytest.approx(0.16)
    tr = journal.track_record(conn, (0.45, 0.55))
    o = tr["overall"]
    assert o["n"] == 1 and o["calls"] == 1 and o["hits"] == 1 and tr["pending"] == 1
    assert o["skill"] == pytest.approx(1 - 0.09 / 0.16)
    assert journal.score_pending(conn) == []  # 已驗證的不會重算；未到期的維持待驗證
    assert journal.recent_scored(conn)[0]["as_of"] == "2026-11-07"


def _argv(cfg, *rest):
    return ["--config-dir", str(cfg.config_dir), "--data-dir", str(cfg.data_dir),
            "--reports-dir", str(cfg.reports_dir), *rest]


def test_cli_report_paths(cfg, monkeypatch):
    c = store.connect(cfg.database)
    populate(c, cfg)
    c.close()

    assert cli.main(_argv(cfg, "report", "--dry-run")) == 0
    assert len(list(cfg.reports_dir.glob("*-dryrun.md"))) == 1

    # 沒有設定模型：回傳 2，但資料段落仍存檔
    assert cli.main(_argv(cfg, "report")) == 2
    failed = list(cfg.reports_dir.glob("*-ai-failed.md"))
    assert len(failed) == 1 and "TWANALYST_MODEL" in failed[0].read_text(encoding="utf-8")

    # 假的 AI：檢查判斷會被記錄
    import twanalyst.synthesize as synth_mod

    def fake_synthesize(prompt, cfg_, codes, client=None):
        return SynthesisResult(output=output_for(prompt), model="m", served_model="m", fallback_ran=False,
                               input_tokens=10, output_tokens=5, cost_usd=0.01, stop_reason="end_turn")

    monkeypatch.setattr(synth_mod, "synthesize", fake_synthesize)
    assert cli.main(_argv(cfg, "report")) == 0
    c = store.connect(cfg.database)
    rows = c.execute("SELECT dry_run, output_json IS NOT NULL AS has_out FROM reports ORDER BY id").fetchall()
    assert [(r["dry_run"], r["has_out"]) for r in rows] == [(1, 0), (0, 0), (0, 1)]
    preds = c.execute("SELECT code, prob_up, start_date FROM predictions").fetchall()
    assert len(preds) == len(cfg.targets) and all(p["start_date"] == END for p in preds)
    assert {p["code"]: p["prob_up"] for p in preds}["2330"] == 0.6
    # 下一份報告會把這份當成「上一份報告」
    fp = factpack.build(c, cfg, AS_OF)
    assert fp.previous and fp.previous["report_id"] == 3
    assert any("上一份報告" in f.text for f in fp.facts)
    c.close()
    assert cli.main(_argv(cfg, "status")) == 0
