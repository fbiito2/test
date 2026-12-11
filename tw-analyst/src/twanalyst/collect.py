"""依序執行各資料來源；單一來源失敗不影響其他來源，結果記錄在 runs 表。"""

from __future__ import annotations

from twanalyst import store, universe
from twanalyst.context import Context
from twanalyst.sources import PartialFailure, cna, fred, gdelt, gpr, mops, ndc, noaa, polymarket, ptt, tpex, twse
from twanalyst.sources import finmind

SOURCES = {
    "fred": fred.collect,
    "gpr": gpr.collect,
    "polymarket": polymarket.collect,
    "ndc": ndc.collect,            # 國發會景氣指標（月）
    "noaa": noaa.collect,          # 聖嬰指數 ONI（月）
    "twse": twse.collect,
    "tpex": tpex.collect,
    "mops": mops.collect,          # 上市櫃重大訊息（只給最近一天，要每天收）
    "finmind": finmind.collect,
    "universe": universe.collect,  # 全市場篩選名單與歷史股價（用 FinMind 補，排在 finmind 之後共用每小時額度）
    "cna": cna.collect,            # 中央社 RSS（每個分類只有最新 20 則，要常收）
    "ptt": ptt.collect,            # 要用篩選名單比對股票名稱，排在 universe 之後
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
        if name == "universe" and not ctx.cfg.s("universe", "enabled", default=True):
            results.append({"source": name, "status": "skipped", "rows": 0, "message": "未開啟"})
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
