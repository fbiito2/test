"""依序執行各資料來源；單一來源失敗不影響其他來源，結果記錄在 runs 表。"""

from __future__ import annotations

import os

from twanalyst import store
from twanalyst.context import Context
from twanalyst.sources import PartialFailure, fred, gdelt, gpr, polymarket, ptt, tpex, twse
from twanalyst.sources import finmind

SOURCES = {
    "fred": fred.collect,
    "gpr": gpr.collect,
    "polymarket": polymarket.collect,
    "twse": twse.collect,
    "tpex": tpex.collect,
    "finmind": finmind.collect,
    "ptt": ptt.collect,
    "gdelt": gdelt.collect,  # 最慢（每 6 秒一次請求），放最後
}


def run_collect(ctx: Context, only: list[str] | None = None, skip: list[str] | None = None) -> list[dict]:
    unknown = [s for s in (only or []) + (skip or []) if s not in SOURCES]
    if unknown:
        raise ValueError(f"未知的資料來源：{unknown}；可用：{list(SOURCES)}")
    results = []
    for name, fn in SOURCES.items():
        if only and name not in only:
            continue
        if skip and name in skip:
            continue
        started = store.utcnow()
        if name == "ptt" and not ctx.cfg.s("ptt", "enabled", default=False):
            results.append({"source": name, "status": "skipped", "rows": 0, "message": "未開啟"})
            continue
        token_env = ctx.cfg.s("finmind", "token_env", default="FINMIND_TOKEN")
        if name == "finmind" and not os.environ.get(token_env):
            msg = f"未設定 {token_env}"
            store.record_run(ctx.conn, name, started, "skipped", 0, msg)
            results.append({"source": name, "status": "skipped", "rows": 0, "message": msg})
            continue
        ctx.log(f"[{name}] 收集中…")
        try:
            rows, status, msg = fn(ctx), "ok", ""
        except PartialFailure as e:
            rows, status, msg = e.rows, "partial", str(e)
        except Exception as e:
            rows, status, msg = 0, "error", f"{type(e).__name__}: {e}"
        store.record_run(ctx.conn, name, started, status, rows, msg)
        results.append({"source": name, "status": status, "rows": rows, "message": msg})
        ctx.log(f"[{name}] {status}，{rows} 筆" + (f"：{msg}" if msg else ""))
    return results
