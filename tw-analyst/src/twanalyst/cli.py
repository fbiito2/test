"""命令列介面：twanalyst collect | factpack | report | render | attention | score | weights | status | db-copy | backup | schedule"""

from __future__ import annotations

import argparse
import functools
import json
import re
import sys
import time
from datetime import datetime
from pathlib import Path, PureWindowsPath

from twanalyst import factpack, journal, pg, progress, store, weights
from twanalyst.collect import SOURCES, run_collect
from twanalyst.config import ConfigError, load_config
from twanalyst.context import TAIPEI, Context, taipei_today
from twanalyst.http import HttpClient


def _open_db(target: str):
    try:
        return store.connect(target)
    except Exception as e:  # 連不上 PostgreSQL、沒裝驅動、檔案無法寫入等：給看得懂的訊息
        raise ConfigError(f"無法開啟資料庫（{store.describe(target)}）：{e}") from e


def _setup(args) -> tuple:
    cfg = load_config(args.config_dir, args.data_dir, args.reports_dir)
    for w in cfg.warnings:
        print(f"[設定警示] {w}", file=sys.stderr)
    conn = _open_db(cfg.database)
    return cfg, conn


def cmd_collect(args) -> int:
    cfg, conn = _setup(args)
    ctx = Context(cfg=cfg, conn=conn, http=HttpClient(cfg.s("user_agent", default="tw-analyst/0.1")),
                  log=functools.partial(print, flush=True), wait_for_quota=bool(getattr(args, "wait", False)))
    only = [s.strip() for s in args.only.split(",")] if args.only else None
    skip = [s.strip() for s in args.skip.split(",")] if args.skip else None
    results = run_collect(ctx, only=only, skip=skip)
    print("\n收集結果：")
    for r in results:
        print(f"  {r['source']:<11} {r['status']:<8} {r['rows']:>8} 筆  {r['message'][:150]}")
    return 0 if all(r["status"] in ("ok", "skipped") for r in results) else 1


def cmd_factpack(args) -> int:
    cfg, conn = _setup(args)
    fp = factpack.build(conn, cfg, taipei_today())
    text = json.dumps(fp.to_prompt(), ensure_ascii=False, indent=1)
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8")
        print(f"已寫入 {args.out}（{len(fp.facts)} 筆事實）")
    else:
        print(text)
    return 0


def _write_html(cfg, fp, output, markdown: str, md_path: Path) -> Path | None:
    """和 Markdown 同名的網頁版（含圖表）。做不出來時只提示原因，不影響報告本身。"""
    try:
        from twanalyst import charts, webpage
    except ImportError as e:
        print(f"沒有產生網頁版：缺少套件（{e}）。請在專案目錄重新執行 pip install -e .", file=sys.stderr)
        return None
    try:
        path = md_path.with_suffix(".html")
        path.write_text(webpage.build(markdown, charts.build_all(cfg, fp, output)), encoding="utf-8")
    except Exception as e:  # 圖表只是輔助：出錯時 Markdown 報告與判斷紀錄都已存好，之後可用 render 重做
        print(f"沒有產生網頁版：{type(e).__name__}: {e}（Markdown 報告不受影響；修正後可執行 twanalyst render）",
              file=sys.stderr)
        return None
    return path


EVENT_RETRIES = 1    # 產生報告時補候選股的除權息：每個請求最多重試幾次
EVENT_FAILURES = 3   # 連續這麼多次請求失敗就不再查（FinMind 連不上時，報告不要卡在這裡）
RESCREENS = 2        # 候選股補到除權息之後，最多用還原後的股價重篩幾次


def _candidate_events(cfg, conn, codes: list[str], today) -> tuple[list[str], int]:
    """候選股是剛篩出來的，還沒有除權息資料：向 FinMind 補（每檔 2 個請求，最近查過的不重查），
    之後算報酬與基準率才會還原配息。查不成不影響報告。回傳（要寫進報告的警示, 這次存進資料庫的事件筆數）。"""
    if not codes or not cfg.s("screen", "fetch_events", default=True):
        return [], 0
    from twanalyst.sources import finmind

    stored = 0
    try:
        ctx = Context(cfg=cfg, conn=conn, today=today, log=functools.partial(print, flush=True),
                      http=HttpClient(cfg.s("user_agent", default="tw-analyst/0.1"), max_retries=EVENT_RETRIES))
        todo = finmind.events_due(ctx, codes)
        if not todo:
            return [], 0
        print(f"補候選股的除權息資料：{len(todo)} 檔")
        stored, errors, left = finmind.fetch_events(ctx, codes, max_failures=EVENT_FAILURES)
    except Exception as e:  # 報告照做
        errors, left = [f"{type(e).__name__}: {e}"], list(codes)
    if not left:
        return [], stored
    why = "；".join(" ".join(str(e).split())[:160] for e in errors[:2])
    return [f"{len(left)} 檔候選股的除權息資料沒有查成（{'、'.join(left[:10])}{' 等' if len(left) > 10 else ''}）："
            f"它們的報酬與基準率沒有還原配息。原因：{why or '不明'}"], stored


def _predictions(output: dict, fp, validation) -> list[dict]:
    """要記錄並在期滿後驗證的判斷：逐檔評估過的（推薦、持股、固定追蹤），加上進了候選但沒推薦的。"""
    meta = {t["code"]: t for t in fp.targets}
    picks = set(output.get("picks") or [])

    def row(code: str, prob: float, role: str) -> dict:
        return {"code": code, "prob_up": prob, "base_rate": meta[code].get("base_rate"),
                "start_date": meta[code].get("last_date"), "role": role}

    preds = []
    for t in output.get("targets") or []:
        code = t.get("code")
        if code not in validation.valid_codes:
            continue
        base = meta[code].get("role") or "watch"
        role = base if base != "candidate" else ("pick" if code in picks else "passed")
        preds.append(row(code, t["prob_up_4w"], role))
    for p in output.get("passed") or []:
        if p.get("code") in validation.valid_passed:
            preds.append(row(p["code"], p["prob_up_4w"], "passed"))
    return preds


def cmd_report(args) -> int:
    from twanalyst import screen
    from twanalyst.report import render
    from twanalyst.synthesize import (SynthesisError, add_spent, combine, spent_note, synthesize_global,
                                      synthesize_stocks)
    from twanalyst.validate import validate

    if args.collect:
        rc = cmd_collect(args)
        if rc:
            print("（部分來源收集失敗，仍繼續產生報告；詳見報告的「資料狀態」）")
    cfg, conn = _setup(args)
    scored = journal.score_pending(conn)
    if scored:
        print(f"驗證了 {len(scored)} 筆到期判斷")
    review_warns: list[str] = []   # 權重檢討只是輔助：出錯時記成警示，週報照做
    try:
        k = weights.score_pending(conn)
        if k:
            print(f"算好 {k} 筆到期的篩選分數報酬（權重檢討用）")
    except Exception as e:
        conn.rollback()
        review_warns.append(f"權重檢討：到期的篩選分數報酬沒有算成（{type(e).__name__}: {e}），下次週報會再試")
    today = taipei_today()

    # 1. 全球與大盤的事實 → AI 判斷情勢、各因子的方向、看好看壞的產業
    prep = screen.prepare(conn, cfg, today) if cfg.s("universe", "enabled", default=True) else None
    fp = factpack.build_global(conn, cfg, today, prep)
    first = second = None
    error = None
    failed_spent = []   # 失敗的呼叫（截斷、拒答、不是 JSON）也照樣計費：記下來加進總數（2026-12-12 起）
    if not args.dry_run:
        try:
            first = synthesize_global(fp.prompt_global(), cfg)
        except SynthesisError as e:
            error = f"第一步（全球情勢判斷）失敗：{e}{spent_note(e)}"
            if e.spent is not None:
                failed_spent.append(e.spent)
            print(f"AI 彙整失敗：{error}", file=sys.stderr)
    view = first.output if first else None

    # 2. 程式依判斷篩選全市場；沒有 AI 判斷時（dry-run 或第一步失敗）只用動能與營收
    outlook = screen.outlook_from(view, fp.sections.get("news_by_code") or {})
    skip = set(cfg.target_codes()) | {h.code for h in cfg.holdings}
    scr = screen.run(prep, cfg, outlook, exclude=skip) if prep is not None else None
    for again in range(RESCREENS, -1, -1):
        targets, roles, warns = factpack.stock_targets(conn, cfg, scr)
        event_warns, stored = _candidate_events(cfg, conn, [t.code for t in targets if roles[t.code] == "candidate"], today)
        if not stored or prep is None or not again:
            break
        # 候選股補到了除權息：用還原後的股價重篩，名次、分數和後面逐檔的數字才是同一份資料算出來的。
        # 重篩後才擠進來的候選會在下一圈補資料；圈數有上限，免得來回不停
        prep = screen.prepare(conn, cfg, today)
        scr = screen.run(prep, cfg, outlook, exclude=skip)
    if scr is not None and scr["ready"]:
        f = scr["funnel"]
        print(f"篩選：{f['companies']} 家公司 → 成交金額前 {f['members']} 檔 → 有足夠歷史的 {f['eligible']} 檔 → "
              f"候選 {f['candidates']} 檔")
    elif scr is not None:
        print(f"沒有做全市場篩選：{scr.get('reason', '')}")
    # first.notes：AI 呼叫要讓讀報告的人知道的事（例如 API 不收完整的輸出格式定義，改用了精簡的）
    fp.warnings = sorted(set(fp.warnings) | set(warns) | set(event_warns) | set(review_warns)
                         | set(first.notes if first else ()))
    # 整份篩選的分數不放進事實包（報告只列前 30 名），報告存好之後另外存進 screen_scores
    all_scores = scr.pop("all", None) if scr is not None else None
    factpack.add_stocks(fp, conn, cfg, today, targets, roles, scr, prep, outlook)

    # 3. AI 逐檔評估候選、持股與固定追蹤的標的
    if first is not None:
        try:
            second = synthesize_stocks(fp.prompt_stocks(view), cfg)
        except SynthesisError as e:
            error = f"第二步（逐檔評估）失敗：{e}{spent_note(e)}"
            if e.spent is not None:
                failed_spent.append(e.spent)
            print(f"AI 彙整失敗：{error}", file=sys.stderr)
    if second is not None and second.notes:
        fp.warnings = sorted(set(fp.warnings) | set(second.notes))
    synth = combine(first, second) if first is not None else None
    if synth is not None:
        synth = add_spent(synth, failed_spent)
    output = synth.output if synth else None
    validation = validate(output, fp) if output else None
    # dry-run 是試跑，不列入權重檢討。AI 第一步失敗的那一份也不存（2026-12-13 起）：它的篩選沒有 AI 判斷的三項
    # （總經、產業、新聞），而同一週有好幾份時權重檢討用最後一份——存了會蓋掉同一週正常的那一份
    save_scores = bool(all_scores) and not args.dry_run and first is not None
    if cfg.s("weight_review", "enabled", default=True):
        try:
            fp.sections["weight_review"] = weights.review(conn, cfg, today, extra_saved=int(save_scores))
        except Exception as e:
            conn.rollback()
            fp.warnings.append(f"權重檢討：這次沒有算成（{type(e).__name__}: {e}），報告其他部分不受影響")
    md = render(cfg, fp, output, synth, validation, dry_run=args.dry_run, error=error)

    cfg.reports_dir.mkdir(parents=True, exist_ok=True)
    suffix = "-dryrun" if args.dry_run else ("-ai-failed" if error else "")
    path = cfg.reports_dir / f"{fp.as_of}{suffix}.md"
    n = 2
    while path.exists() and not args.overwrite:
        path = cfg.reports_dir / f"{fp.as_of}{suffix}-{n}.md"
        n += 1
    path.write_text(md, encoding="utf-8")

    # 用量：成功的部分（含已加進去的失敗呼叫）；第一步就失敗時只有失敗的那一次，一樣記下來
    if synth is not None:
        used = (synth.served_model, synth.input_tokens, synth.output_tokens, synth.cost_usd)
    elif failed_spent:
        costs = [s.cost_usd for s in failed_spent]
        used = (failed_spent[-1].served_model, sum(s.input_tokens for s in failed_spent),
                sum(s.output_tokens for s in failed_spent), None if None in costs else sum(costs))
    else:
        used = (None, None, None, None)
    report_id = store.insert_returning_id(
        conn,
        "INSERT INTO reports(created_at, as_of, model, served_model, fallback_ran, input_tokens, output_tokens, cost_usd, "
        "factpack_json, output_json, markdown_path, dry_run) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        (store.utcnow(), fp.as_of, cfg.model or None, used[0], int(synth.fallback_ran) if synth else None,
         used[1], used[2], used[3], fp.to_json(),
         json.dumps(output, ensure_ascii=False) if output else None, str(path), int(args.dry_run)))
    conn.commit()
    if save_scores:
        try:
            k = weights.save(conn, report_id, {"market_last": scr.get("market_last"), "all": all_scores},
                             fp.horizon_weeks * 7)
            print(f"存下整份篩選的分數：{k} 檔（權重檢討用，{fp.horizon_weeks} 週後算報酬）")
        except Exception as e:  # 報告與判斷已經存好；這一週不列入權重檢討
            conn.rollback()
            print(f"整份篩選的分數沒有存成（{type(e).__name__}: {e}）：這一週不列入權重檢討", file=sys.stderr)

    if output and validation and second is not None:
        k = journal.record_predictions(conn, report_id, _predictions(output, fp, validation), fp.horizon_weeks)
        print(f"記錄 {k} 筆判斷，{fp.horizon_weeks} 週後可驗證")
    if validation and validation.errors:
        print(f"AI 輸出檢查有 {len(validation.errors)} 個錯誤，已標示在報告開頭", file=sys.stderr)
    if synth:
        cost = f"，估計 US${synth.cost_usd:.2f}" if synth.cost_usd is not None else ""
        print(f"tokens：輸入 {synth.input_tokens:,}、輸出 {synth.output_tokens:,}{cost}"
              + ("（使用了伺服器端備援模型）" if synth.fallback_ran else "")
              + ("（含失敗的呼叫，照樣計費）" if failed_spent else ""))
    elif failed_spent:
        cost = f"，估計 US${used[3]:.2f}" if used[3] is not None else ""
        print(f"tokens：輸入 {used[1]:,}、輸出 {used[2]:,}{cost}（失敗的呼叫，照樣計費）")
    print(f"報告：{path}")
    html_path = _write_html(cfg, fp, output, md, path)  # 放在最後：報告與判斷都存好之後才做
    if html_path:
        print(f"網頁版（含圖表）：{html_path}")
    return 0 if error is None else 2


def cmd_render(args) -> int:
    """用資料庫裡存的事實包與 AI 輸出重新產生報告檔，不呼叫 AI。"""
    from twanalyst.prices import price_series
    from twanalyst.report import render
    from twanalyst.synthesize import SynthesisResult
    from twanalyst.validate import validate

    cfg, conn = _setup(args)
    if args.id is not None:
        row = conn.execute("SELECT * FROM reports WHERE id=?", (args.id,)).fetchone()
    else:
        row = conn.execute("SELECT * FROM reports WHERE dry_run=0 AND output_json IS NOT NULL ORDER BY id DESC LIMIT 1").fetchone()
    if not row:
        print("找不到報告" + (f" {args.id}" if args.id is not None else "（資料庫裡還沒有 AI 彙整成功的報告；可用 --id 指定）"),
              file=sys.stderr)
        return 1
    fp = factpack.FactPack.from_json(row["factpack_json"])
    if "charts" not in fp.sections:
        # 這份報告產生時還沒有存走勢序列：從資料庫補，每個序列只取到事實包記下的最後日期，圖才會和當時一致
        series = {t["code"]: price_series(conn, t["code"]) for t in fp.targets}
        fp.sections["charts"] = factpack.chart_series(conn, series, factpack.chart_cuts(fp))
    output = json.loads(row["output_json"]) if row["output_json"] else None
    synth = validation = error = None
    if output:
        synth = SynthesisResult(output=output, model=row["model"] or "", served_model=row["served_model"] or "",
                                fallback_ran=bool(row["fallback_ran"]), input_tokens=row["input_tokens"] or 0,
                                output_tokens=row["output_tokens"] or 0, cost_usd=row["cost_usd"], stop_reason="end_turn")
        validation = validate(output, fp)
        if "targets" not in output:
            error = "這份報告只完成第一步（全球情勢判斷），逐檔評估當時沒有成功；錯誤訊息沒有存進資料庫"
    elif not row["dry_run"]:
        error = "當時的錯誤訊息沒有存進資料庫"
    md = render(cfg, fp, output, synth, validation, dry_run=bool(row["dry_run"]), error=error)

    cfg.reports_dir.mkdir(parents=True, exist_ok=True)
    suffix = "-dryrun" if row["dry_run"] else ("-ai-failed" if error else "")
    # 資料庫可能是從別台電腦搬來的（例如 Windows 筆電 → NAS）：只取檔名，兩種路徑分隔符號都認得
    name = PureWindowsPath(row["markdown_path"]).name if row["markdown_path"] else f"{fp.as_of}{suffix}.md"
    path = cfg.reports_dir / name
    if path.exists():
        print(f"報告 {row['id']}（資料日 {fp.as_of}）：{path} 已存在，沒有改動")
    else:
        path.write_text(md, encoding="utf-8")
        print(f"報告 {row['id']}（資料日 {fp.as_of}）：{path}")
    html_path = _write_html(cfg, fp, output, md, path)
    if html_path:
        print(f"網頁版（含圖表）：{html_path}")
    return 0 if html_path else 1


def cmd_attention(args) -> int:
    """印出市場關注度：哪些產業、題材的成交異常活躍，從哪一天開始。不產生報告、不呼叫 AI。"""
    from twanalyst import attention, screen

    cfg, conn = _setup(args)
    att = attention.build(conn, cfg, screen.prepare(conn, cfg, taipei_today()))
    for w in att.get("warnings") or []:
        print(f"[警示] {w}", file=sys.stderr)
    if not att["ready"]:
        print(f"沒有算市場關注度：{att['reason']}", file=sys.stderr)
        return 1
    print(attention.summary_text(att))
    smooth = att["settings"]["smooth"]
    for g in att["groups"]:
        print("\n" + attention.group_text(g, att))
        for c in g["codes"]:
            r = att["stocks"][c]
            state = f"異常活躍（{attention.since_text(r)}）" if r["active"] else "平常"
            ratio = (f"，近 {smooth} 日成交金額是近 {attention.RATIO_DAYS} 日平均的 {r['ratio']:.1f} 倍"
                     if r.get("ratio") is not None else "")
            print(f"  {c} {r.get('name', '')}：第 {r['pct'] * 100:.0f} 百分位，{state}{ratio}")
    marked = [g for g in att["industries"] if g["stage"] != "normal"]
    print("\n" + ("\n".join(attention.group_text(g, att) for g in marked) if marked
                  else "目前沒有任何產業的異常活躍比例明顯高於全部成員。"))
    fresh = attention.new_text(att, attention.NEW_LIST)
    if fresh:
        print("\n" + fresh)
    return 0


def cmd_score(args) -> int:
    cfg, conn = _setup(args)
    scored = journal.score_pending(conn)
    for s in scored:
        print(f"  報告 {s['report_id']} {s['code']}：機率 {s['prob_up']:.2f}，實際報酬 {s['return']:+.2%}，Brier {s['brier']:.3f}")
    band = tuple(cfg.s("neutral_band", default=[0.45, 0.55]))
    o = journal.track_record(conn, band)["overall"]
    if o["n"]:
        print(f"累計 {o['n']} 筆：Brier {o['brier']:.3f} vs 基準 {o['base_brier']:.3f}；非中性命中 {o['hits']}/{o['calls']}")
    else:
        print("尚無已驗證的判斷")
    k = weights.score_pending(conn)
    if k:
        print(f"算好 {k} 筆到期的篩選分數報酬（權重檢討用；結果見 twanalyst weights）")
    return 0


def cmd_weights(args) -> int:
    """權重檢討：每一項分數高的股票，期滿後是不是真的比較好。不管有沒有到出報告的門檻都列出來。"""
    cfg, conn = _setup(args)
    k = weights.score_pending(conn)
    if k:
        print(f"算好 {k} 筆到期的篩選分數報酬")
    rv = weights.review(conn, cfg, taipei_today(), full=True)
    h = rv["horizon_days"] // 7
    print(f"已存 {rv['saved']} 週的整份篩選分數（正式週報），{rv['scored']} 週已經算好 {h} 週後的報酬；"
          f"滿 {rv['min_weeks']} 週後，週報每 {rv['every']} 週出一次「權重檢討」")
    if not rv["parts"]:
        print("還沒有可以算成績的週")
        return 0
    for p in rv["parts"]:
        spread = "—" if p["spread"] is None else f"{p['spread'] * 100:+.2f}%"
        hit = "—" if p["hit"] is None else f"{p['hit'] * 100:.0f}%"
        ic = "—" if p["ic"] is None else f"{p['ic']:+.2f}"
        t = "—" if p["t"] is None else f"{p['t']:+.1f}"
        weight = "" if p["weight"] is None else f"（目前權重 {p['weight']:.2f}）"
        print(f"  {p['label']}{weight}：{p['weeks']} 週，高分組 − 低分組 {spread}，高分組較好的週 {hit}，"
              f"排名相關 {ic}，t {t} → {p['verdict']}")
    return 0


def cmd_status(args) -> int:
    cfg, conn = _setup(args)
    print(f"資料庫：{store.describe(cfg.database)}")
    print(f"模型：{cfg.model or '（未設定：請設定 TWANALYST_MODEL 或 settings.local.yaml 的 model）'}")
    print(f"固定追蹤：{', '.join(f'{t.code} {t.name}' for t in cfg.targets)}")
    print(f"持股：{len(cfg.holdings)} 檔" + ("" if cfg.holdings else "（還沒有設定：見 config/holdings.yaml 的說明）"))
    from twanalyst import universe
    u = universe.status(conn)
    if u["ranked"]:
        left = u["members"] - u["with_history"]
        print(f"全市場篩選名單：{u['ranked']:,} 家公司有成交資料，取成交金額前 {u['members']} 檔，其中 {u['with_history']} 檔的歷史股價已補齊"
              + (f"（還有 {left} 檔沒補，下次 collect 會接著補）" if left else ""))
    else:
        print("全市場篩選名單：還沒有資料（執行 twanalyst collect 後才有）")
    print("\n各來源最近一次收集：")
    for st in factpack.source_status(conn):
        print(f"  {st['source']:<11} {st['last_status']:<8} {st['last_run']}  {st['message'][:120]}")
    print("\n資料涵蓋：")
    for src, n, lo, hi in conn.execute("SELECT source, COUNT(*), MIN(date), MAX(date) FROM series_obs GROUP BY source ORDER BY source"):
        print(f"  {src:<11} {n:>8} 筆  {lo} ~ {hi}")
    srcs = [r[0] for r in conn.execute("SELECT DISTINCT source FROM prices ORDER BY source")]
    print(f"\n固定追蹤標的的資料累積（價格來源：{'、'.join(srcs) or '尚無'}）：")
    for line in progress.lines(progress.accumulation(conn, cfg)):
        print(line)
    band = tuple(cfg.s("neutral_band", default=[0.45, 0.55]))
    tr = journal.track_record(conn, band)
    line = f"\n判斷：已驗證 {tr['overall']['n']} 筆，待驗證 {tr['pending']} 筆"
    due = journal.next_due(conn)
    if due:
        line += f"；最早 {due} 期滿（收集到那天的收盤價之後，下次 report 或 score 會驗證）"
    print(line)
    return 0


def cmd_db_copy(args) -> int:
    if not args.source and not args.to:
        raise ConfigError("請指定 --from（匯入到目前的資料庫）或 --to（從目前的資料庫匯出），或兩個都指定")
    cfg = load_config(args.config_dir, args.data_dir, args.reports_dir)
    src_target, dst_target = args.source or cfg.database, args.to or cfg.database
    if store.same_target(src_target, dst_target):
        raise ConfigError("來源和目的是同一個資料庫")
    src = _open_db(src_target)
    try:
        dst = _open_db(dst_target)
        try:
            print(f"從 {store.describe(src_target)}\n到 {store.describe(dst_target)}")
            try:
                counts = store.copy_all(src, dst)
            except ValueError as e:
                print(f"沒有複製：{e}", file=sys.stderr)
                return 1
        finally:
            dst.close()
    finally:
        src.close()
    for t, n in counts.items():
        print(f"  {t:<12} {n:>8} 筆")
    return 0


_BACKUP_NAME = re.compile(r"twanalyst-\d{8}-\d{6}\.db")


def cmd_backup(args) -> int:
    cfg = load_config(args.config_dir, args.data_dir, args.reports_dir)
    out_dir = Path(args.dir) if args.dir else cfg.data_dir / "backups"
    out_dir.mkdir(parents=True, exist_ok=True)
    final = out_dir / f"twanalyst-{datetime.now(TAIPEI):%Y%m%d-%H%M%S}.db"
    partial = out_dir / f"{final.name}.partial"
    src = _open_db(cfg.database)
    try:
        dst = _open_db(str(partial))
        try:
            counts = store.copy_all(src, dst)
            dst.execute("PRAGMA journal_mode=DELETE")  # 存成單一檔案，方便複製保存
        finally:
            dst.close()
        partial.replace(final)
    except BaseException:
        for p in (partial, Path(f"{partial}-wal"), Path(f"{partial}-shm")):
            p.unlink(missing_ok=True)
        raise
    finally:
        src.close()
    print(f"已備份 {store.describe(cfg.database)}（{sum(counts.values())} 筆）→ {final}")
    if args.keep > 0:
        old = sorted(p for p in out_dir.iterdir() if _BACKUP_NAME.fullmatch(p.name))[:-args.keep]
        for p in old:
            p.unlink()
        if old:
            print(f"已刪除較舊的備份 {len(old)} 個（保留最新 {args.keep} 個）")
    return 0


def _wait_for_db(target: str, log, timeout: float = 180, interval: float = 5) -> None:
    """排程啟動時資料庫可能還沒好（例如和 PostgreSQL 容器同時啟動）：PostgreSQL 最多等 timeout 秒，SQLite 不等。"""
    deadline = time.monotonic() + (timeout if pg.is_url(target) else 0)
    while True:
        try:
            store.connect(target).close()
            return
        except Exception as e:
            if time.monotonic() >= deadline:
                raise ConfigError(f"無法開啟資料庫（{store.describe(target)}）：{e}") from e
            log(f"[排程] 等待資料庫（{store.describe(target)}）：{' '.join(str(e).split())}")
            time.sleep(interval)


def _check_jobs(jobs) -> None:
    """排程工作的 args 在啟動時就用同一套參數規則檢查，打錯字不必等到排定的時間才發現。"""
    parser = build_parser()
    for j in jobs:
        try:
            ns = parser.parse_args(list(j.args))
        except SystemExit as e:  # argparse 已把原因印到 stderr
            raise ConfigError(f"排程工作 {j.name} 的 args 不是有效的 twanalyst 指令：{' '.join(j.args)}") from e
        if ns.cmd == "schedule":
            raise ConfigError(f"排程工作 {j.name} 不能再執行 schedule")


def cmd_schedule(args) -> int:
    import signal

    from twanalyst import schedule

    cfg = load_config(args.config_dir, args.data_dir, args.reports_dir)
    jobs = schedule.parse_jobs(cfg.s("schedule", default=schedule.DEFAULT_JOBS))
    _check_jobs(jobs)
    cli_args = [x for flag, v in (("--config-dir", args.config_dir), ("--data-dir", args.data_dir),
                                  ("--reports-dir", args.reports_dir)) if v for x in (flag, str(v))]
    # 容器停止時（docker stop 送 SIGTERM）直接結束；PID 1 沒有處理函式的話訊號會被忽略
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    log = functools.partial(print, flush=True)
    _wait_for_db(cfg.database, log)  # 先確認資料庫連得上，設定有錯就在啟動時講清楚
    log(f"[排程] 資料庫：{store.describe(cfg.database)}")
    for j in jobs:
        days = "、".join(schedule.DAY_NAMES[d] for d in sorted(j.days))
        log(f"[排程] {j.name}：{days} {'、'.join(t.strftime('%H:%M') for t in j.times)} → twanalyst {' '.join(j.args)}")
    limit = float(cfg.s("job_timeout_minutes", default=180) or 0) or None
    log(f"[排程] 每個工作最多跑 {limit:g} 分鐘" if limit else "[排程] 工作沒有時限")
    schedule.run_forever(jobs, schedule.subprocess_runner(cli_args, limit), log)
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="twanalyst", description="全球情勢 × 台股：資料收集、AI 週報與判斷驗證")
    p.add_argument("--config-dir", type=Path, default=None, help="設定檔目錄（預設為專案內的 config/）")
    p.add_argument("--data-dir", type=Path, default=None, help="資料庫目錄（預設為專案內的 data/）")
    p.add_argument("--reports-dir", type=Path, default=None, help="報告目錄（預設為專案內的 reports/）")
    sub = p.add_subparsers(dest="cmd", required=True)

    c = sub.add_parser("collect", help="收集資料")
    c.add_argument("--only", help=f"只收集這些來源（逗號分隔）：{','.join(SOURCES)}")
    c.add_argument("--skip", help="略過這些來源（逗號分隔）")
    c.add_argument("--wait", action="store_true",
                   help="FinMind 每小時額度用完時等到可以繼續（第一次補全市場歷史股價用；不加則停下來，下次收集接著補）")
    c.set_defaults(func=cmd_collect)

    f = sub.add_parser("factpack", help="輸出交給 AI 的事實包（JSON）")
    f.add_argument("--out", help="寫入檔案")
    f.set_defaults(func=cmd_factpack)

    r = sub.add_parser("report", help="產生週報（預設會呼叫 Claude）")
    r.add_argument("--dry-run", action="store_true", help="不呼叫 AI，只產生資料段落")
    r.add_argument("--collect", action="store_true", help="先收集資料再產生報告")
    r.add_argument("--only", help=argparse.SUPPRESS)
    r.add_argument("--skip", help=argparse.SUPPRESS)
    r.add_argument("--overwrite", action="store_true", help="同一天的報告直接覆蓋")
    r.set_defaults(func=cmd_report)

    rd = sub.add_parser("render", help="用資料庫裡存的報告重新產生網頁版（含圖表），不呼叫 AI")
    rd.add_argument("--id", type=int, help="報告編號（預設為最近一份 AI 彙整成功的報告）")
    rd.set_defaults(func=cmd_render)

    at = sub.add_parser("attention", help="列出成交異常活躍的產業與題材、從哪一天開始（不產生報告、不呼叫 AI）")
    at.set_defaults(func=cmd_attention)

    s = sub.add_parser("score", help="驗證到期的判斷")
    s.set_defaults(func=cmd_score)

    wt = sub.add_parser("weights", help="權重檢討：篩選的每一項分數，期滿後有沒有用（不呼叫 AI）")
    wt.set_defaults(func=cmd_weights)

    st = sub.add_parser("status", help="顯示資料與判斷狀態")
    st.set_defaults(func=cmd_status)

    dc = sub.add_parser("db-copy", help="把整個資料庫複製到另一個（SQLite ⇄ PostgreSQL；搬家用）")
    dc.add_argument("--from", dest="source", help="來源：SQLite 檔案路徑或 postgresql://… 網址（預設為目前設定的資料庫）")
    dc.add_argument("--to", help="目的，格式同上，必須是空的（預設為目前設定的資料庫）")
    dc.set_defaults(func=cmd_db_copy)

    bk = sub.add_parser("backup", help="把目前的資料庫備份成一個 SQLite 檔（預設放在 data/backups/）")
    bk.add_argument("--dir", help="備份目錄")
    bk.add_argument("--keep", type=int, default=8, help="只保留最新的幾個備份（0 表示全部保留；預設 8）")
    bk.set_defaults(func=cmd_backup)

    sc = sub.add_parser("schedule", help="常駐執行，依 settings 的 schedule 定時收集與產生週報（給 NAS 容器用）")
    sc.set_defaults(func=cmd_schedule)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except ConfigError as e:
        print(f"設定錯誤：{e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
