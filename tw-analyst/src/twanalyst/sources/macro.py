"""總經序列（settings.yaml 的 macro_series）：美國與全球的利率、指數、物價、就業、新聞指數。
每個序列向它自己的來源收，存進 series_obs（source＝來源名稱、series_id＝序列的 id）。

2026-12-21 起取代 FRED。原因（2026-12-20 查證）：FRED 的網站從 12 月中起拒絕腳本下載（HTTP 403 Access Denied）；
它的使用條款（https://fred.stlouisfed.org/legal/ ）寫明不可用腳本擷取資料、未經書面同意不可把內容存進資料庫；
官方 API 要註冊金鑰，條款另外禁止儲存、禁止用在 AI 相關的開發。所以不再向 FRED 取任何資料，也不要改去申請它的金鑰。
改向原始來源或條款允許的來源取：

  finmind  FinMind 的免費資料集：那斯達克、VIX、美國公債殖利率、布蘭特油價、美元兌臺幣   sources/finmind.py
  nyfed    紐約聯邦準備銀行：聯邦資金有效利率                                         sources/nyfed.py
  bls      美國勞工統計局：CPI、失業率、非農就業                                      sources/bls.py
  epu      policyuncertainty.com：政策不確定性、股市波動新聞指數                       sources/epu.py
  frb      聯準會理事會：美元廣義指數、工業生產                                       sources/frb.py

各來源的函式都是 fetch(ctx, 這個來源的序列, 起始日) -> ({序列 id: [(日期, 值), …]}, [錯誤說明, …])。
一個來源或一個序列失敗不影響其他的；有失敗時這次收集的狀態是 partial，失敗的列在 runs 的訊息裡。
寫了 minus 的序列（例如 10 年減 2 年利差）不向來源收，用的時候才相減（signals.macro_series）。
只存 macro.start（預設 2019-01-01）之後的資料：基準率與歷史敏感度只用最近 3 年。"""

from __future__ import annotations

from twanalyst import store
from twanalyst.config import MACRO_SOURCE_LABELS
from twanalyst.context import Context
from twanalyst.sources import PartialFailure, bls, epu, finmind, frb, nyfed

PROVIDERS = {"finmind": finmind.fetch_macro, "nyfed": nyfed.fetch, "bls": bls.fetch, "epu": epu.fetch, "frb": frb.fetch}


def collect(ctx: Context) -> int:
    start = str(ctx.cfg.s("macro", "start", default="2019-01-01"))
    groups: dict[str, list] = {}
    for ms in ctx.cfg.macro_series:
        if not ms.minus:
            groups.setdefault(ms.source, []).append(ms)
    total = 0
    errors: list[str] = []
    for source, entries in groups.items():
        label = MACRO_SOURCE_LABELS.get(source, source)
        try:
            results, errs = PROVIDERS[source](ctx, entries, start)
        except Exception as e:  # 一個來源整個失敗不影響其他來源
            errors.append(f"{label}: {type(e).__name__}: {e}")
            continue
        errors += [f"{label} {e}" for e in errs]
        for ms in entries:
            if ms.id not in results:
                continue   # 這個序列的錯誤已經在 errs 裡
            rows = [r for r in results[ms.id] if r[0] >= start]
            if not rows:
                errors.append(f"{label} {ms.id}: 這次沒有收到任何資料")
                continue
            total += store.upsert_series(ctx.conn, source, ms.id, rows)
            ctx.log(f"  {label} {ms.id}: {len(rows)} 筆，最新 {rows[-1][0]}")
        ctx.conn.commit()
    if errors:
        raise PartialFailure(total, errors)
    return total
