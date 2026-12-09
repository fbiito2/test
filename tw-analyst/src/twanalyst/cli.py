"""命令列介面：twanalyst collect | factpack | report | score | status"""

from __future__ import annotations

import argparse
import functools
import json
import sys
from pathlib import Path

from twanalyst import factpack, journal, progress, store
from twanalyst.collect import SOURCES, run_collect
from twanalyst.config import ConfigError, load_config
from twanalyst.context import Context, taipei_today
from twanalyst.http import HttpClient


def _setup(args) -> tuple:
    cfg = load_config(args.config_dir, args.data_dir, args.reports_dir)
    for w in cfg.warnings:
        print(f"[設定警示] {w}", file=sys.stderr)
    conn = store.connect(cfg.db_path)
    return cfg, conn


def cmd_collect(args) -> int:
    cfg, conn = _setup(args)
    ctx = Context(cfg=cfg, conn=conn, http=HttpClient(cfg.s("user_agent", default="tw-analyst/0.1")),
                  log=functools.partial(print, flush=True))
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


def cmd_report(args) -> int:
    from twanalyst.report import render
    from twanalyst.synthesize import SynthesisError, synthesize
    from twanalyst.validate import validate

    if args.collect:
        rc = cmd_collect(args)
        if rc:
            print("（部分來源收集失敗，仍繼續產生報告；詳見報告的「資料狀態」）")
    cfg, conn = _setup(args)
    scored = journal.score_pending(conn)
    if scored:
        print(f"驗證了 {len(scored)} 筆到期判斷")
    today = taipei_today()
    fp = factpack.build(conn, cfg, today)
    codes = cfg.target_codes()
    output = synth = validation = None
    error = None
    if not args.dry_run:
        try:
            synth = synthesize(fp.to_prompt(), cfg, codes)
            output = synth.output
            validation = validate(output, fp, codes)
        except SynthesisError as e:
            error = str(e)
            print(f"AI 彙整失敗：{error}", file=sys.stderr)
    md = render(cfg, fp, output, synth, validation, dry_run=args.dry_run, error=error)

    cfg.reports_dir.mkdir(parents=True, exist_ok=True)
    suffix = "-dryrun" if args.dry_run else ("-ai-failed" if output is None else "")
    path = cfg.reports_dir / f"{fp.as_of}{suffix}.md"
    n = 2
    while path.exists() and not args.overwrite:
        path = cfg.reports_dir / f"{fp.as_of}{suffix}-{n}.md"
        n += 1
    path.write_text(md, encoding="utf-8")

    cur = conn.execute(
        "INSERT INTO reports(created_at, as_of, model, served_model, fallback_ran, input_tokens, output_tokens, cost_usd, "
        "factpack_json, output_json, markdown_path, dry_run) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        (store.utcnow(), fp.as_of, cfg.model or None, synth.served_model if synth else None,
         int(synth.fallback_ran) if synth else None, synth.input_tokens if synth else None,
         synth.output_tokens if synth else None, synth.cost_usd if synth else None, fp.to_json(),
         json.dumps(output, ensure_ascii=False) if output else None, str(path), int(args.dry_run)))
    report_id = cur.lastrowid
    conn.commit()

    if output and validation:
        meta = {t["code"]: t for t in fp.targets}
        preds = [{"code": t["code"], "prob_up": t["prob_up_4w"], "base_rate": meta[t["code"]].get("base_rate"),
                  "start_date": meta[t["code"]].get("last_date")}
                 for t in output.get("targets") or [] if t.get("code") in validation.valid_codes]
        k = journal.record_predictions(conn, report_id, preds, fp.horizon_weeks)
        print(f"記錄 {k} 筆判斷，{fp.horizon_weeks} 週後可驗證")
        if validation.errors:
            print(f"AI 輸出檢查有 {len(validation.errors)} 個錯誤，已標示在報告開頭", file=sys.stderr)
    if synth:
        cost = f"，估計 US${synth.cost_usd:.2f}" if synth.cost_usd is not None else ""
        print(f"tokens：輸入 {synth.input_tokens:,}、輸出 {synth.output_tokens:,}{cost}"
              + ("（使用了伺服器端備援模型）" if synth.fallback_ran else ""))
    print(f"報告：{path}")
    return 0 if error is None else 2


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
    return 0


def cmd_status(args) -> int:
    cfg, conn = _setup(args)
    print(f"資料庫：{cfg.db_path}")
    print(f"模型：{cfg.model or '（未設定：請設定 TWANALYST_MODEL 或 settings.local.yaml 的 model）'}")
    print(f"觀察標的：{', '.join(f'{t.code} {t.name}' for t in cfg.targets)}")
    print("\n各來源最近一次收集：")
    for st in factpack.source_status(conn):
        print(f"  {st['source']:<11} {st['last_status']:<8} {st['last_run']}  {st['message'][:120]}")
    print("\n資料涵蓋：")
    for src, n, lo, hi in conn.execute("SELECT source, COUNT(*), MIN(date), MAX(date) FROM series_obs GROUP BY source"):
        print(f"  {src:<11} {n:>8} 筆  {lo} ~ {hi}")
    srcs = [r[0] for r in conn.execute("SELECT DISTINCT source FROM prices ORDER BY source")]
    print(f"\n觀察標的的資料累積（價格來源：{'、'.join(srcs) or '尚無'}）：")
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


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="twanalyst", description="全球情勢 × 台股：資料收集、AI 週報與判斷驗證")
    p.add_argument("--config-dir", type=Path, default=None, help="設定檔目錄（預設為專案內的 config/）")
    p.add_argument("--data-dir", type=Path, default=None, help="資料庫目錄（預設為專案內的 data/）")
    p.add_argument("--reports-dir", type=Path, default=None, help="報告目錄（預設為專案內的 reports/）")
    sub = p.add_subparsers(dest="cmd", required=True)

    c = sub.add_parser("collect", help="收集資料")
    c.add_argument("--only", help=f"只收集這些來源（逗號分隔）：{','.join(SOURCES)}")
    c.add_argument("--skip", help="略過這些來源（逗號分隔）")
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

    s = sub.add_parser("score", help="驗證到期的判斷")
    s.set_defaults(func=cmd_score)

    st = sub.add_parser("status", help="顯示資料與判斷狀態")
    st.set_defaults(func=cmd_status)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except ConfigError as e:
        print(f"設定錯誤：{e}", file=sys.stderr)
        return 2
