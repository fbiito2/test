"""依序執行各資料來源；單一來源失敗不影響其他來源，結果記錄在 runs 表。"""

from __future__ import annotations

from twanalyst import store, universe
from twanalyst.context import Context
from twanalyst.sources import PartialFailure, cna, gdelt, gpr, macro, mops, ndc, noaa, polymarket, ptt, tpex, twse
from twanalyst.sources import arxiv, cbc, fed, finmind, gdacs, stocknews, usgs, who

SOURCES = {
    # 總經序列（settings.yaml 的 macro_series）：FinMind、紐約聯準銀行、美國勞工統計局、policyuncertainty.com、聯準會理事會。
    # 2026-12-21 起取代 fred（FRED 拒絕腳本下載，使用條款也不准用腳本擷取、不准存進資料庫）。
    "macro": macro.collect,
    "gpr": gpr.collect,
    "polymarket": polymarket.collect,
    "ndc": ndc.collect,            # 國發會景氣指標（月）
    "noaa": noaa.collect,          # 聖嬰指數 ONI（月）
    # 2026-12-13 加入：官方政策聲明與全球事件（不是財經數字；事實在 world.py）
    "fed": fed.collect,            # 聯準會 FOMC 聲明、利率預測、新聞稿標題（RSS 只有最新 15 則）
    "cbc": cbc.collect,            # 中央銀行理監事會議決議與新聞稿標題
    "usgs": usgs.collect,          # 地震：台灣周邊規模 5 以上、全球 6.5 以上
    "gdacs": gdacs.collect,        # 全球災害警報（橘色以上）
    "who": who.collect,            # WHO 疫情通報的標題
    "arxiv": arxiv.collect,        # 幾個科學領域最近 7 天的預印本數量（每 3 秒 1 次請求）
    "twse": twse.collect,
    "tpex": tpex.collect,
    "mops": mops.collect,          # 上市櫃重大訊息（只給最近一天，要每天收）
    "finmind": finmind.collect,
    "universe": universe.collect,  # 全市場篩選名單與歷史股價（用 FinMind 補，排在 finmind 之後共用每小時額度）
    # 個股新聞標題（FinMind，每檔每天一個請求）：排在 finmind、universe 之後，額度先給行情與歷史股價（2026-12-22 加入）
    "stocknews": stocknews.collect,
    "cna": cna.collect,            # 中央社 RSS（每個分類只有最新 20 則，要常收）
    "ptt": ptt.collect,            # 要用篩選名單比對股票名稱，排在 universe 之後
    "gdelt": gdelt.collect,  # 最慢（每 6 秒一次請求），放最後
}


def run_collect(ctx: Context, only: list[str] | None = None, skip: list[str] | None = None) -> list[dict]:
    unknown = [s for s in (only or []) + (skip or []) if s not in SOURCES]
    if unknown:
        raise ValueError(f"未知的資料來源：{unknown}；可用：{list(SOURCES)}")
    ctx.full_run = only is None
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
        if name in ("universe", "stocknews") and not ctx.cfg.s(name, "enabled", default=True):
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
