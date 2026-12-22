"""網頁版週報的圖表。每個函式回傳一段 HTML（<figure>），沒有資料時回傳空字串；樣式與互動在 webpage.py。

顏色全頁同一套：紅＝正值／上漲／買超／偏多／位於高檔，藍＝負值／下跌／賣超／偏空／位於低檔，灰＝中性。
圖只用事實包（FactPack）和 AI 輸出裡已有的數字，不另外計算結論；每張圖下面仍保留原本的表格。
所有外部文字（標的名稱、設定檔的標籤）都經過 html.escape；數字由本模組格式化。
"""

from __future__ import annotations

import html
import json
import math

from twanalyst import attention as att_mod
from twanalyst import holdings as hold
from twanalyst import screen
from twanalyst.config import Config
from twanalyst.factpack import FactPack, num, pct
from twanalyst.journal import label_for
from twanalyst.signals import finite

SCENARIOS = (("bear", "悲觀情境", "down"), ("base", "基本情境", "mid"), ("bull", "樂觀情境", "up"))
TAG_CLASS = {"偏多": "up", "偏空": "down", "中性": "flat"}
ARROW = {1: "↑", -1: "↓", 0: "?"}
SEG_LABEL_MIN = 0.12   # 情境長條：占比小於這個值的區塊放不下數字，只在提示與表格顯示
HIGH, LOW = 0.9, 0.1   # 百分位圖：高檔、低檔的界線
TIERS = (0.01, 0.02)   # 敏感度矩陣的深淺分界（1σ 影響的絕對值）
Z_TIERS = (1.0, 2.0)   # 篩選分數矩陣的深淺分界（z 分數的絕對值）
Z_FLAT = 0.5           # |z| 小於這個值的不上色（接近平均）
T_SIGNIFICANT = 2      # 和 sensitivity.verdict 的顯著門檻相同
ATT_ROWS = (8, 14)     # 關注度圖：不到 8 列時用「平常」的產業補到 8 列當對照；最多 14 列
ATT_CELLS = 8          # 關注度走勢：最多畫幾格


def esc(x) -> str:
    return html.escape("" if x is None else str(x), quote=True)


def figure(name: str, title: str, sub: str, body: str, note: str = "") -> str:
    return (f'<figure class="chart" id="chart-{name}"><figcaption><b>{esc(title)}</b>'
            + (f"<span>{esc(sub)}</span>" if sub else "") + f"</figcaption>{body}"
            + (f'<p class="note">{esc(note)}</p>' if note else "") + "</figure>")


def legend(items: list[tuple[str, str]]) -> str:
    """items：[(圖例符號的 class, 文字)]。"""
    return '<ul class="legend">' + "".join(f'<li><i class="{c}"></i>{esc(t)}</li>' for c, t in items) + "</ul>"


def tips_attr(tips: list[str]) -> str:
    return esc(json.dumps(tips, ensure_ascii=False))


def nice_ticks(lo: float, hi: float, n: int = 3) -> list[float]:
    """[lo, hi] 之間至少 n 個整齊的刻度（間距是 1、2、2.5、5 × 10^k；最多約 2n 個）。"""
    if not hi > lo:
        return [lo]
    raw = (hi - lo) / n
    mag = 10 ** math.floor(math.log10(raw))
    step = max(s * mag for s in (1, 2, 2.5, 5) if s * mag <= raw)
    first = math.ceil(lo / step - 1e-9)
    ticks = [round(k * step, 10) for k in range(first, math.floor(hi / step + 1e-9) + 1)]
    return ticks or [lo]


def tick_text(v: float) -> str:
    return f"{v:,.0f}" if float(v).is_integer() else f"{v:,.1f}"


# ---------- 1. 情境機率 ----------


def scenarios(output: dict | None) -> str:
    probs = {s.get("name"): s.get("probability") for s in (output or {}).get("scenarios") or []}
    parts = [(label, cls, float(probs[key])) for key, label, cls in SCENARIOS
             if isinstance(probs.get(key), (int, float)) and finite(probs[key]) and probs[key] > 0]
    if not parts:
        return ""
    total = sum(p for _, _, p in parts)
    segs = "".join(
        f'<div class="seg-part {cls}" style="flex-grow:{p / total * 100:.2f}" tabindex="0" '
        f'data-tip="{esc(label)} {pct(p, 0, False)}">'
        + (f"<span>{pct(p, 0, False)}</span>" if p / total >= SEG_LABEL_MIN else "") + "</div>"
        for label, cls, p in parts)
    summary = "、".join(f"{label} {pct(p, 0, False)}" for label, _, p in parts)
    body = (f'<div class="seg" role="img" aria-label="{esc(summary)}">{segs}</div>'
            + legend([(f"sw {cls}", label) for label, cls, _ in parts]))
    return figure("scenarios", "三種情境的機率", "AI 依編號事實給的機率，由悲觀到樂觀排列", body)


# ---------- 2. 標的判斷：AI 機率 vs 基準率 ----------


def calls(output: dict | None, fp: FactPack, band: tuple[float, float], codes: list[str] | None = None,
          name: str = "calls", ranked: bool = False, title: str | None = None, sub: str | None = None) -> str:
    """codes：只畫這些代號（None＝全部）。ranked：照 codes 的順序排並標出名次（推薦名單用）；否則依機率由高到低。"""
    meta = {t["code"]: t for t in fp.targets}
    probs: dict[str, float] = {}
    for t in (output or {}).get("targets") or []:
        p = t.get("prob_up_4w")
        if isinstance(p, (int, float)) and not isinstance(p, bool) and finite(p):
            probs.setdefault(t.get("code"), float(p))  # 同一檔出現兩次時用第一筆有機率的
    order = list(probs) if codes is None else [c for c in codes if c in probs]
    rows = [(c, probs[c]) for c in order if c in meta]
    if not rows:
        return ""
    if not ranked:
        rows.sort(key=lambda r: -r[1])
    rank = {c: i for i, c in enumerate(codes or [], 1)} if ranked else {}
    bases = [meta[c]["base_rate"] for c, _ in rows if finite(meta[c].get("base_rate"))]
    lo, hi = (0.2, 0.8) if min([p for _, p in rows] + bases) >= 0.2 and max([p for _, p in rows] + bases) <= 0.8 else (0.0, 1.0)

    def x(v: float) -> float:
        return (v - lo) / (hi - lo) * 100

    # 每一列的底：中性區間的色塊，加一條 50% 的參考線（畫在色塊上面）
    band_mark = (f'<i class="db-band" style="left:{x(band[0]):.2f}%;width:{x(band[1]) - x(band[0]):.2f}%"></i>'
                 f'<i class="db-grid" style="left:{x(0.5):.2f}%"></i>')
    out = []
    for code, p in rows:
        label, b = meta[code].get("name", ""), meta[code].get("base_rate")
        tag = label_for(p, band)
        tip = (f"第 {rank[code]} 名　" if code in rank else "") + f"{code} {label}：4 週後上漲機率 {pct(p, 0, False)}（{tag}）；" + (
            f"基準率 {pct(b, 0, False)}，相差 {(p - b) * 100:+.0f} 個百分點" if finite(b) else "還算不出基準率")
        marks = band_mark
        if finite(b):
            a, z = sorted((x(b), x(p)))
            marks += (f'<i class="db-link" style="left:{a:.2f}%;width:{z - a:.2f}%"></i>'
                      f'<i class="db-base" style="left:{x(b):.2f}%"></i>')
        marks += f'<i class="db-dot {TAG_CLASS[tag]}" style="left:{x(p):.2f}%"></i>'
        no = f'<span class="rk">{rank[code]}</span>' if code in rank else ""
        out.append(f'<div class="db-row" data-tip="{esc(tip)}"><div class="db-name">{no}<b>{esc(code)}</b> {esc(label)}</div>'
                   f'<div class="db-track">{marks}</div>'
                   f'<div class="db-val"><b>{pct(p, 0, False)}</b> {tag}</div></div>')
    axis = ('<div class="db-row db-axis" aria-hidden="true"><div></div><div class="db-track">'
            + "".join(f'<span style="left:{x(v):.2f}%">{pct(v, 0, False)}</span>' for v in (lo, (lo + hi) / 2, hi))
            + "</div><div></div></div>")
    body = ('<div class="db">' + "".join(out) + axis + "</div>"
            + legend([("db-dot up", "偏多"), ("db-dot flat", "中性"), ("db-dot down", "偏空"),
                      ("db-base", "基準率"), ("sw zone", f"中性區間 {pct(band[0], 0, False)}–{pct(band[1], 0, False)}")]))
    return figure(name, title or f"各標的 {fp.horizon_weeks} 週後上漲的機率：AI 判斷與基準率",
                  sub or "實心點是 AI 給的機率，空心圈是基準率（過去約 3 年同樣條件下上漲的比例）；依 AI 機率由高到低排列", body)


# ---------- 3. 大盤與外資 ----------


def _panel(height: int, lo: float, hi: float, ticks: list[float], marks: str, extra: str, tips: str, label: str) -> str:
    def y(v: float) -> float:
        return (hi - v) / (hi - lo) * 100

    grid = "".join(f'<line class="grid" x1="0" x2="1000" y1="{y(t):.2f}" y2="{y(t):.2f}"/>' for t in ticks)
    ylab = "".join(f'<span style="top:{y(t):.2f}%">{tick_text(t)}</span>' for t in ticks)
    return (f'<div class="ts-panel" style="--h:{height}px"><div class="ts-y" aria-hidden="true">{ylab}</div>'
            f'<div class="ts-plot" role="img" aria-label="{esc(label)}" data-tips="{tips}">'
            f'<svg viewBox="0 0 1000 100" preserveAspectRatio="none" aria-hidden="true">{grid}{marks}</svg>'
            f'{extra}<i class="cross" hidden></i></div></div>')


def market(fp: FactPack) -> str:
    m = (fp.sections.get("charts") or {}).get("market") or {}
    idx, flow = m.get("index") or {}, m.get("flow") or {}
    ipts, fpts = dict(map(tuple, idx.get("points", []))), dict(map(tuple, flow.get("points", [])))
    dates = sorted(set(ipts) | set(fpts))
    n = len(dates)
    if n < 2:
        return ""

    def x(i: int) -> float:
        return (i + 0.5) / n * 1000

    unit = flow.get("unit", "")
    tips = tips_attr([d + (f"\n{idx.get('label', '指數')} {num(ipts[d], 2)}" if d in ipts else "")
                      + (f"\n{flow.get('label', '外資')} {fpts[d]:+,.1f} {unit}" if d in fpts else "") for d in dates])
    months = [(i, int(dates[i][5:7])) for i in range(1, n) if dates[i][:7] != dates[i - 1][:7]]
    vlines = "".join(f'<line class="grid" x1="{x(i):.2f}" x2="{x(i):.2f}" y1="0" y2="100"/>' for i, _ in months)
    panels, keys = [], []

    if len(ipts) >= 2:
        vals = list(ipts.values())
        pad = (max(vals) - min(vals)) * 0.08 or 1.0
        lo, hi = min(vals) - pad, max(vals) + pad
        pts = " ".join(f"{x(i):.2f},{(hi - ipts[d]) / (hi - lo) * 100:.2f}" for i, d in enumerate(dates) if d in ipts)
        last = max(ipts)
        dot = (f'<i class="ts-dot" style="left:{x(dates.index(last)) / 10:.2f}%;'
               f'top:{(hi - ipts[last]) / (hi - lo) * 100:.2f}%"></i>')
        first = min(ipts)
        chg = ipts[last] / ipts[first] - 1 if ipts[first] else None
        cap = f"{idx.get('label', '指數')}　{last[5:]} 為 {num(ipts[last], 2)}" + (
            f"，{first[5:]} 以來 {pct(chg)}" if finite(chg) else "")
        panels.append(f'<div class="ts-cap">{esc(cap)}</div>'
                      + _panel(150, lo, hi, nice_ticks(lo, hi, 3), vlines + f'<polyline class="ln" points="{pts}"/>',
                               dot, tips, cap))
        keys.append(("key", idx.get("label", "指數")))

    if fpts:
        vals = list(fpts.values())
        pad = (max(vals + [0]) - min(vals + [0])) * 0.08 or 1.0
        lo, hi = min(vals + [0]) - pad, max(vals + [0]) + pad

        def y(v: float) -> float:
            return (hi - v) / (hi - lo) * 100

        w = 0.6 / n * 1000
        bars = "".join(
            f'<rect class="{"up" if fpts[d] >= 0 else "down"}" x="{x(i) - w / 2:.2f}" width="{w:.2f}" '
            f'y="{y(max(fpts[d], 0)):.2f}" height="{abs(y(fpts[d]) - y(0)):.2f}"/>'
            for i, d in enumerate(dates) if d in fpts)
        zero = f'<line class="axis" x1="0" x2="1000" y1="{y(0):.2f}" y2="{y(0):.2f}"/>'
        last = max(fpts)
        cap = f"{flow.get('label', '外資買賣超')}（{unit}）　{last[5:]} 為 {fpts[last]:+,.1f}"
        ticks = [t for t in nice_ticks(lo, hi, 3) if t != 0]
        panels.append(f'<div class="ts-cap">{esc(cap)}</div>' + _panel(96, lo, hi, ticks, vlines + zero + bars, "", tips, cap))
        keys += [("sw up", "買超"), ("sw down", "賣超")]

    if not panels:
        return ""
    xl = [f'<span class="first">{dates[0][5:]}</span>']
    xl += [f'<span style="left:{x(i) / 10:.2f}%">{mo}月</span>' for i, mo in months if 14 <= x(i) / 10 <= 86]
    xl += [f'<span class="last">{dates[-1][5:]}</span>']
    xaxis = f'<div class="ts-panel"><div class="ts-y"></div><div class="ts-x" aria-hidden="true">{"".join(xl)}</div></div>'
    body = f'<div class="ts" data-sync>{"".join(panels)}{xaxis}</div>' + legend(keys)
    return figure("market", "大盤走勢與外資買賣超（最近約 12 週）",
                  "每個交易日一筆；上下兩格共用同一條時間軸，直線是每個月的第一個交易日", body)


# ---------- 4. 觀察標的 12 週走勢 ----------


def targets(fp: FactPack, codes: list[str] | None = None) -> str:
    """codes：只畫這些代號、照這個順序（None＝事實包裡全部的標的）。"""
    data = (fp.sections.get("charts") or {}).get("targets") or {}
    rows = [t for t in fp.sections.get("targets", []) if len((data.get(t["code"]) or {}).get("points", [])) >= 2]
    if codes is not None:
        by = {t["code"]: t for t in rows}
        rows = [by[c] for c in codes if c in by]
    if not rows:
        return ""
    allv = [v for t in rows for _, v in data[t["code"]]["points"]] + [100.0]
    pad = (max(allv) - min(allv)) * 0.08 or 1.0
    lo, hi = min(allv) - pad, max(allv) + pad

    def y(v: float) -> float:
        return (hi - v) / (hi - lo) * 100

    cells = []
    for t in rows:
        d = data[t["code"]]
        pts, n = d["points"], len(d["points"])
        ret = t.get("ret_12w") if d.get("full") and finite(t.get("ret_12w")) else pts[-1][1] / 100 - 1
        span = "12 週" if d.get("full") else f"自 {pts[0][0][5:]}"
        cls = "up" if ret > 0 else "down" if ret < 0 else "flat"
        line = " ".join(f"{(i + 0.5) / n * 1000:.2f},{y(v):.2f}" for i, (_, v) in enumerate(pts))
        tips = tips_attr([f"{t['code']} {t['name']}\n{day}　{pct(v / 100 - 1)}" for day, v in pts])
        label = f"{t['code']} {t['name']}：{span}還原報酬 {pct(ret)}"
        cells.append(
            f'<div class="sp"><div class="sp-name"><b>{esc(t["code"])}</b> {esc(t["name"])}</div>'
            f'<div class="sp-plot" role="img" aria-label="{esc(label)}" data-tips="{tips}">'
            f'<svg viewBox="0 0 1000 100" preserveAspectRatio="none" aria-hidden="true">'
            f'<line class="axis" x1="0" x2="1000" y1="{y(100):.2f}" y2="{y(100):.2f}"/>'
            f'<polyline class="ln" points="{line}"/></svg>'
            f'<i class="ts-dot {cls}" style="left:{(n - 0.5) / n * 100:.2f}%;top:{y(pts[-1][1]):.2f}%"></i>'
            f'<i class="cross" hidden></i></div>'
            f'<div class="sp-val">{span} <b>{pct(ret)}</b></div></div>')
    body = '<div class="sps">' + "".join(cells) + "</div>" + legend(
        [("ts-dot up", "期間上漲"), ("ts-dot down", "期間下跌"), ("key axis", "起點價位")])
    return figure("targets", "各標的最近約 12 週的還原股價走勢", "每格都以起點為 100，並用同一個縱軸刻度，可以直接比較漲跌幅度", body)


# ---------- 5. 總經與風險指標的 3 年百分位 ----------


def macro(fp: FactPack) -> str:
    rows = []
    items = [m for m in list(fp.sections.get("macro", [])) + list(fp.sections.get("risk", [])) if finite(m.get("pct_rank_3y"))]
    for m in sorted(items, key=lambda m: -m["pct_rank_3y"]):
        p = m["pct_rank_3y"]
        cls = "up" if p >= HIGH else "down" if p <= LOW else "flat"
        when = m.get("last_date") or m.get("period") or "—"
        tip = f"{m['label']}：最新 {num(m.get('last'), 2)}（{when}），位於過去 3 年第 {p * 100:.0f} 百分位"
        rows.append(f'<div class="pr-row" data-tip="{esc(tip)}"><div class="pr-name">{esc(m["label"])}</div>'
                    f'<div class="pr-track"><i class="pr-zone lo"></i><i class="pr-zone hi"></i>'
                    f'<i class="db-dot {cls}" style="left:{p * 100:.2f}%"></i></div>'
                    f'<div class="pr-val">{p * 100:.0f}</div></div>')
    if not rows:
        return ""
    axis = ('<div class="pr-row pr-axis" aria-hidden="true"><div></div><div class="pr-track">'
            '<span style="left:0">0</span><span style="left:50%">50</span><span style="left:100%">100</span>'
            "</div><div></div></div>")
    body = '<div class="pr">' + "".join(rows) + axis + "</div>" + legend(
        [("db-dot up", f"高檔（第 {HIGH * 100:.0f} 百分位以上）"), ("db-dot flat", "中間"),
         ("db-dot down", f"低檔（第 {LOW * 100:.0f} 百分位以下）"), ("sw zone", "最高與最低的 10%")])
    return figure("macro", "各指標目前在過去 3 年的位置（百分位）",
                  "越靠右代表目前的水準在過去 3 年裡越高，由高到低排列；位置高低不等於利多或利空", body)


# ---------- 6. 曝險假設：敏感度矩陣 ----------


def exposure(fp: FactPack, cfg: Config) -> str:
    rows = fp.sections.get("sensitivity", [])
    if not rows:
        return ""
    names = {t["code"]: t.get("name", "") for t in fp.targets}
    count: dict[str, int] = {}
    for r in rows:
        count[r["factor"]] = count.get(r["factor"], 0) + 1
    factors = sorted(count, key=lambda k: -count[k])  # 假設最多的因子排前面（sorted 穩定，同數量維持原順序）
    codes = list(dict.fromkeys(r["code"] for r in rows))
    by = {(r["code"], r["factor"]): r for r in rows}
    label = {r["factor"]: r["factor_label"] for r in rows}

    def short(k: str) -> str:
        f = cfg.factors.get(k)
        return (f.short if f and f.short else "") or label[k]

    def cell(code: str, k: str) -> str:
        r = by.get((code, k))
        if r is None:
            return "<td></td>"
        e, t = r.get("effect_1sd"), r.get("t")
        head = f"{code} {names.get(code, '')} × {r['factor_label']}（假設 {ARROW.get(r['sign'], '?')}）：{r['verdict']}"
        if not finite(e) or not finite(t):
            return f'<td class="ns" data-tip="{esc(head)}；{r["n"]} 週">不足</td>'
        tip = f"{head}；因子變動一個標準差時，同週報酬平均差 {pct(e)}；t={t:+.1f}，{r['n']} 週"
        cls = "ns"
        if abs(t) >= T_SIGNIFICANT:
            cls = ("up" if e > 0 else "down") + str(1 + sum(abs(e) >= b for b in TIERS))
        if r["verdict"] == "與假設相反":
            cls += " against"
        return f'<td class="{cls}" data-tip="{esc(tip)}">{pct(e)}</td>'

    head = "<tr><th>標的</th>" + "".join(f'<th title="{esc(label[k])}">{esc(short(k))}</th>' for k in factors) + "</tr>"
    body_rows = "".join(
        f'<tr><th scope="row"><b>{esc(c)}</b> <span>{esc(names.get(c, ""))}</span></th>'
        + "".join(cell(c, k) for k in factors) + "</tr>"
        for c in codes)
    lo, hi = (pct(b, 0, False) for b in TIERS)
    body = (f'<div class="scroll"><table class="mx"><thead>{head}</thead><tbody>{body_rows}</tbody></table></div>'
            + legend([("sw up3", "因子上升時，同週報酬較高"), ("sw down3", "因子上升時，同週報酬較低"),
                      ("sw ns", f"不顯著（|t| < {T_SIGNIFICANT}）"), ("sw against", "與設定的假設相反")]))
    return figure("exposure", "各標的對各因子的敏感度（1σ 影響）",
                  "格子裡的數字：因子週變化一個標準差時，同週報酬平均差多少", body,
                  f"有底色的是顯著（|t| ≥ {T_SIGNIFICANT}）的結果，顏色分三級：小於 {lo}、{lo} 到 {hi}、{hi} 以上；"
                  "空白表示沒有設這個假設。這是過去同一週一起變動的程度，不代表可以預測。")


# ---------- 7. 持股：現價相對於成本與參考價位 ----------


def holdings(fp: FactPack, output: dict | None) -> str:
    rows = [t for t in fp.sections.get("targets", []) if t.get("role") == "holding"
            and finite((t.get("position") or {}).get("last_close"))]
    if not rows:
        return ""
    calls_by = {h.get("code"): h for h in (output or {}).get("holdings") or []}
    rows.sort(key=lambda t: -((t.get("position") or {}).get("value") or 0))
    # 買進成本是選填的：全部都沒填時，右邊改列占比，圖上也沒有成本的記號
    costs = [t for t in rows if finite(t.get("cost"))]
    out, any_add, any_trim, any_range = [], False, False, False
    for t in rows:
        pos, lv, c = t["position"], t.get("levels") or {}, calls_by.get(t["code"]) or {}
        last, cost = float(pos["last_close"]), float(t["cost"]) if finite(t.get("cost")) else None
        span_key = "52w" if "low_52w" in lv else "12w" if "low_12w" in lv else None
        vals = [last] + ([cost] if cost else []) + list(lv.values())
        pad = (max(vals) - min(vals)) * 0.06 or max(vals) * 0.05 or 1.0
        lo, hi = min(vals) - pad, max(vals) + pad

        def x(v: float) -> float:
            return (v - lo) / (hi - lo) * 100

        marks = ""
        tip = [f"{t['code']} {t['name']}：現價 {num(last)}，"
               + (f"成本 {num(cost)}（{pct(pos.get('pnl_pct'))}）" if cost else "沒有填買進成本"),
               f"占全部持股市值 {pct(pos.get('weight'), 1, False)}"]
        if span_key:
            a, z = lv[f"low_{span_key}"], lv[f"high_{span_key}"]
            marks += f'<i class="db-band" style="left:{x(a):.2f}%;width:{x(z) - x(a):.2f}%"></i>'
            tip.append(f"近 {span_key[:-1]} 週收盤價範圍 {num(a)} ～ {num(z)}")
            any_range = True
        if cost:
            marks += f'<i class="db-base" style="left:{x(cost):.2f}%"></i>'
        for key, cls, label in (("add_level", "add", "加碼參考"), ("trim_level", "trim", "減碼／停損參考")):
            k = c.get(key)
            if k in lv:
                marks += f'<i class="lv {cls}" style="left:{x(lv[k]):.2f}%"></i>'
                tip.append(f"{label}：{hold.LEVELS.get(k, k)} {num(lv[k])}（距現價 {pct(lv[k] / last - 1)}）")
                any_add, any_trim = any_add or cls == "add", any_trim or cls == "trim"
        pnl = pos.get("pnl_pct")
        cls = "up" if finite(pnl) and pnl > 0 else "down" if finite(pnl) and pnl < 0 else "flat"
        marks += f'<i class="db-dot {cls}" style="left:{x(last):.2f}%"></i>'
        action = f" {esc(c['action'])}" if c.get("action") else ""
        side = pct(pnl) if costs else pct(pos.get("weight"), 1, False)
        out.append(f'<div class="db-row" data-tip="{esc(chr(10).join(tip))}">'
                   f'<div class="db-name"><b>{esc(t["code"])}</b> {esc(t["name"])}</div>'
                   f'<div class="db-track hp">{marks}</div>'
                   f'<div class="db-val"><b>{side}</b>{action}</div></div>')
    keys = [("db-dot up", "現價（獲利）"), ("db-dot down", "現價（虧損）"), ("db-base", "你的成本")] if costs else []
    if len(costs) < len(rows):
        keys.append(("db-dot flat", "現價（沒有填買進成本）" if costs else "現價"))
    if any_add:
        keys.append(("lv add", "AI 選的加碼參考價位"))
    if any_trim:
        keys.append(("lv trim", "AI 選的減碼／停損參考價位"))
    if any_range:
        keys.append(("sw zone", "近 52 週（資料不足時為 12 週）收盤價範圍"))
    body = '<div class="db">' + "".join(out) + "</div>" + legend(keys)
    scale = "每一列的橫軸是那一檔自己的價格（左低右高），各列的刻度不同、不能互相比較；"
    note = "參考價位由程式從歷史收盤價算出（已還原除權息），AI 只能從裡面選。"
    if not costs:
        return figure("holdings", "持股：現價相對於參考價位", scale + "右邊是占全部持股市值的比例", body,
                      note + "沒有填買進成本，所以沒有成本的記號，也沒有損益。")
    return figure("holdings", "持股：現價相對於成本與參考價位", scale + "右邊是未實現損益（只算價差）", body, note)


# ---------- 8. 篩選：候選股各項分數 ----------


def screen_matrix(fp: FactPack, output: dict | None) -> str:
    scr = fp.sections.get("screen") or {}
    detail, used = scr.get("detail") or {}, scr.get("weights") or {}
    cands = [c for c in scr.get("candidates") or [] if c in detail]
    parts = [k for k in screen.PARTS if k in used]
    if not cands or not parts:
        return ""
    picks = list((output or {}).get("picks") or [])

    def cell(code: str, k: str) -> str:
        v = (detail[code].get("parts") or {}).get(k)
        head = f"{code} {detail[code].get('name', '')} × {screen.PART_LABELS[k]}"
        if v is None:
            return f'<td class="ns" data-tip="{esc(head)}：沒有資料，當作平均（0）">—</td>'
        cls = "ns" if abs(v) < Z_FLAT else ("up" if v > 0 else "down") + str(1 + sum(abs(v) >= b for b in Z_TIERS))
        unit = {"industry": "（−1 到 +1）",
                "news": f"（AI 的新聞輿論判斷，±{scr.get('news_scale', screen.NEWS_SCALE):g}）"}.get(k, "（全市場內的 z 分數）")
        return f'<td class="{cls}" data-tip="{esc(head)}：{v:+.2f}{unit}，權重 {used[k]:.0%}">{v:+.2f}</td>'

    head = ("<tr><th>候選</th>" + "".join(f"<th>{esc(screen.PART_LABELS[k])}<br>{used[k]:.0%}</th>" for k in parts)
            + "<th>總分</th>" + ("<th>推薦</th>" if picks else "") + "</tr>")
    body_rows = ""
    for c in cands:
        d = detail[c]
        pick = (f"<td>第 {picks.index(c) + 1} 名</td>" if c in picks else '<td class="ns">—</td>') if picks else ""
        body_rows += (f'<tr><th scope="row"><b>{esc(c)}</b> <span>{esc(d.get("name", ""))}</span></th>'
                      + "".join(cell(c, k) for k in parts) + f"<td><b>{d['score']:+.2f}</b></td>{pick}</tr>")
    body = (f'<div class="scroll"><table class="mx"><thead>{head}</thead><tbody>{body_rows}</tbody></table></div>'
            + legend([("sw up3", "高於全市場平均"), ("sw down3", "低於全市場平均"), ("sw ns", f"接近平均（|分數| < {Z_FLAT}）")]))
    return figure("screen", "候選股的各項篩選分數", "依總分由高到低；總分＝各項分數 × 權重的加總", body,
                  f"顏色分三級：{Z_FLAT} 到 {Z_TIERS[0]:.0f}、{Z_TIERS[0]:.0f} 到 {Z_TIERS[1]:.0f}、{Z_TIERS[1]:.0f} 以上。"
                  "分數是過去的關係與常見的選股條件，沒有驗證過能預測未來。")


# ---------- 9. 市場關注度：各產業與題材裡異常活躍的比例，以及最近的變化 ----------


def _attention_rows(fp: FactPack) -> tuple[dict, list[dict], list[dict]]:
    """回傳（關注度資料, 有狀態的題材＋不是「平常」的產業, 平常範圍的產業依比例由高到低）。"""
    att = fp.sections.get("attention") or {}
    if not att.get("ready"):
        return att, [], []
    inds = att.get("industries") or []
    marked = [g for g in att.get("groups") or [] if g.get("stage")] + [g for g in inds if g.get("stage") != "normal"]
    return att, marked, sorted((g for g in inds if g.get("stage") == "normal"), key=lambda g: -g["active"])


def _direction(g: dict) -> str:
    r = g.get("ret_4w")
    return "up" if finite(r) and r > 0 else "down" if finite(r) and r < 0 else "flat"


def _att_name(g: dict) -> str:
    return ("<b>題材</b> " if g.get("kind") == "group" else "") + esc(g["label"])


def attention(fp: FactPack) -> str:
    att, marked, rest = _attention_rows(fp)
    rows = (marked + rest[:max(0, ATT_ROWS[0] - len(marked))])[:ATT_ROWS[1]]
    if not rows:
        return ""
    base = att["base"]["active"]

    def x(v: float) -> float:
        return min(max(v, 0.0), 1.0) * 100

    out = []
    for g in rows:
        now, then = g["active"], g.get("active_4w")
        marks = f'<i class="db-grid" style="left:{x(base):.2f}%"></i>'
        tip = [f"{g['label']}：{g['n']} 檔裡 {g['n_active']} 檔異常活躍（{pct(now, 0, False)}），全部成員是 {pct(base, 0, False)}"]
        if finite(then):
            a, z = sorted((x(then), x(now)))
            marks += (f'<i class="db-link" style="left:{a:.2f}%;width:{z - a:.2f}%"></i>'
                      f'<i class="db-base" style="left:{x(then):.2f}%"></i>')
            tip.append(f"4 週前 {g['n_active_4w']}／{g['n_4w']} 檔（{pct(then, 0, False)}）")
        marks += f'<i class="db-dot {_direction(g)}" style="left:{x(now):.2f}%"></i>'
        if finite(g.get("ret_4w")):
            tip.append(f"近 4 週還原報酬的中位數 {pct(g['ret_4w'])}")
        stage = att_mod.STAGES[g["stage"]]
        tip.append(f"狀態：{stage}" + (f"，整組從 {att_mod.since_text(g)}明顯偏高" if g.get("since") else ""))
        out.append(f'<div class="db-row" data-tip="{esc(chr(10).join(tip))}"><div class="db-name">{_att_name(g)}</div>'
                   f'<div class="db-track">{marks}</div>'
                   f'<div class="db-val"><b>{pct(now, 0, False)}</b> {stage}</div></div>')
    axis = ('<div class="db-row db-axis" aria-hidden="true"><div></div><div class="db-track">'
            + "".join(f'<span style="left:{v}%">{v}%</span>' for v in (0, 50, 100)) + "</div><div></div></div>")
    body = ('<div class="db att">' + "".join(out) + axis + "</div>"
            + legend([("db-dot up", "現在（這組股票近 4 週漲跌的中位數為正）"), ("db-dot down", "現在（中位數為負）"),
                      ("db-base", "4 週前"), ("key axis v", f"全部成員（{pct(base, 0, False)}）")]))
    st = att["settings"]
    return figure("attention", "各產業與題材裡，成交異常活躍的股票占多少",
                  f"異常活躍＝近 {st['smooth']} 日的成交占比排到自己{att_mod.window_text(st)}的前 {(1 - st['hot']) * 100:.0f}%；"
                  "越往右代表越多檔同時放量",
                  body, "點的顏色是股價方向、不是好壞：成交放大可能是買盤，也可能是賣壓。"
                        "列出明顯高於全部成員的產業與你追蹤的題材，不到 8 列時補上比例最高的幾個產業當對照。這是已經發生的成交情形，不是預測。")


def attention_trend(fp: FactPack) -> str:
    att, marked, _ = _attention_rows(fp)
    cells_src = marked[:ATT_CELLS]
    days = att.get("days") or []
    n = len(days)
    if not cells_src or n < 2:
        return ""
    base = att["base"]["series"]

    def px(i: int) -> float:
        return (i + 0.5) / n * 1000

    def y(v: float) -> float:
        return (1 - min(max(v, 0.0), 1.0)) * 100

    base_line = " ".join(f"{px(i):.2f},{y(v):.2f}" for i, v in enumerate(base))
    cells = []
    for g in cells_src:
        vals = g["series"][-n:]
        line = " ".join(f"{px(i):.2f},{y(v):.2f}" for i, v in enumerate(vals))
        tips = tips_attr([f"{g['label']}\n{d}　{pct(v, 0, False)} 異常活躍（全部成員 {pct(b, 0, False)}）"
                          for d, v, b in zip(days, vals, base)])
        mark = ""
        if g.get("since") in days:
            sx = px(days.index(g["since"]))
            mark = f'<line class="axis" x1="{sx:.2f}" x2="{sx:.2f}" y1="0" y2="100"/>'
        since = f"　{g['since'][5:]}{' 或更早' if g.get('open') else ' 起'}" if g.get("since") else ""
        label = f"{g['label']}：{g['n']} 檔裡 {g['n_active']} 檔異常活躍，{att_mod.STAGES[g['stage']]}"
        cells.append(
            f'<div class="sp"><div class="sp-name">{_att_name(g)}</div>'
            f'<div class="sp-plot" role="img" aria-label="{esc(label)}" data-tips="{tips}">'
            f'<svg viewBox="0 0 1000 100" preserveAspectRatio="none" aria-hidden="true">'
            f'<polyline class="axis" fill="none" points="{base_line}"/>{mark}<polyline class="ln" points="{line}"/></svg>'
            f'<i class="ts-dot {_direction(g)}" style="left:{(n - 0.5) / n * 100:.2f}%;top:{y(vals[-1]):.2f}%"></i>'
            f'<i class="cross" hidden></i></div>'
            f'<div class="sp-val"><b>{g["n_active"]}／{g["n"]} 檔</b>{esc(since)}</div></div>')
    body = '<div class="sps wide">' + "".join(cells) + "</div>" + legend(
        [("key", "這個產業或題材"), ("key axis", "全部成員"), ("key axis v", "整組開始明顯偏高的那天"),
         ("ts-dot up", "近 4 週漲跌中位數為正"), ("ts-dot down", "為負")])
    return figure("attrend", f"市場從什麼時候開始注意：最近 {n} 個交易日異常活躍的比例",
                  f"每格的縱軸都是 0% 到 100%，橫軸從 {days[0][5:]} 到 {days[-1][5:]}；下面的數字是現在異常活躍的檔數與這一段的起點",
                  body, "只畫明顯高於全部成員（或 4 週前明顯偏高）的產業與你追蹤的題材。")


# ---------- 10. AI 的方向判斷：因子展望、產業傾向、個股新聞輿論（方向 × 信心） ----------

SIGN = {"favor": 1, "avoid": -1, "up": 1, "down": -1, "flat": 0}
SB_LIMITS = (0.25, 0.5, 1.0)   # 橫軸的範圍：取放得下最大信心的最小一個，信心低的時候長條才看得出差別


def _stance_chart(name: str, title: str, sub: str, items: list[tuple], pos: str, neg: str, note: str = "",
                  wide: bool = False) -> str:
    """items：[(名稱 HTML, 方向 +1／−1／0, 信心 0–1, 右欄 HTML, 提示文字)]，照要顯示的順序。
    長條從中線往右是 pos（紅）、往左是 neg（藍），長度＝信心；方向 0 只畫中線上的灰點。"""
    items = [it for it in items if isinstance(it[2], (int, float)) and not isinstance(it[2], bool) and finite(it[2])]
    if not items:
        return ""
    top = max(abs(c) for _, _, c, _, _ in items)
    lim = next((v for v in SB_LIMITS if top <= v + 1e-9), SB_LIMITS[-1])
    rows = []
    for label, s, c, val, tip in items:
        if s and c:
            cls = "up" if s > 0 else "down"
            side = "left" if s > 0 else "right"
            mark = f'<i class="sb-bar {cls}" style="{side}:50%;width:{min(abs(c), lim) / lim * 50:.2f}%"></i>'
        else:
            mark = '<i class="db-dot flat" style="left:50%"></i>'
        rows.append(f'<div class="db-row" data-tip="{esc(tip)}"><div class="db-name">{label}</div>'
                    f'<div class="db-track sb"><i class="db-grid" style="left:50%"></i>{mark}</div>'
                    f'<div class="db-val">{val}</div></div>')
    axis = ('<div class="db-row db-axis" aria-hidden="true"><div></div><div class="db-track">'
            f'<span class="first">← {esc(neg)} {lim:g}</span><span style="left:50%">0</span>'
            f'<span class="last">{esc(pos)} {lim:g} →</span></div><div></div></div>')
    body = (f'<div class="db sbs{" wide" if wide else ""}">' + "".join(rows) + axis + "</div>"
            + legend([("sw up", pos), ("sw down", neg)] + ([("db-dot flat", "看不出方向")] if any(not s for _, s, *_ in items) else [])))
    return figure(name, title, sub, body, note)


def outlook_chart(fp: FactPack, output: dict | None) -> str:
    labels = {f["key"]: f["label"] for f in fp.sections.get("factors", [])}
    word = {"up": "偏高", "down": "偏低", "flat": "看不出方向"}
    order = {"up": 0, "down": 1, "flat": 2}
    rows = sorted((output or {}).get("factor_outlook") or [],
                  key=lambda f: (order.get(f.get("direction"), 9), -(f.get("confidence") or 0)))
    items = [(esc(labels.get(f.get("factor"), f.get("factor"))), SIGN.get(f.get("direction"), 0), f.get("confidence"),
              f"<b>{num(f.get('confidence'), 2)}</b> {word.get(f.get('direction'), esc(f.get('direction')))}",
              f"{labels.get(f.get('factor'), f.get('factor'))}：未來 {fp.horizon_weeks} 週的平均水準"
              f"{word.get(f.get('direction'), f.get('direction'))}，信心 {num(f.get('confidence'), 2)}")
             for f in rows if f.get("direction") in SIGN]
    return _stance_chart("outlook", f"因子展望：未來 {fp.horizon_weeks} 週會高於還是低於過去平均",
                         "長條往右＝高於過去平均、往左＝低於；長度是 AI 給的信心（0 到 1）", items, "高於平均", "低於平均",
                         "顏色只表示方向（高或低），不是利多或利空；理由與依據在下面的表格。", wide=True)


def tilts_chart(fp: FactPack, output: dict | None) -> str:
    att = fp.sections.get("attention") or {}
    seen = {g["label"]: g for g in att.get("industries") or []} if att.get("ready") else {}
    rows = sorted((output or {}).get("industry_tilts") or [],
                  key=lambda t: (t.get("stance") != "favor", -(t.get("confidence") or 0)))
    items = []
    for t in rows:
        if t.get("stance") not in ("favor", "avoid"):
            continue
        g, word = seen.get(t.get("industry")), "看好" if t.get("stance") == "favor" else "看壞"
        stage = att_mod.STAGES.get(g.get("stage"), "") if g and g.get("stage") else ""
        hot = f'<span class="sb-tag">{esc(stage)}</span>' if stage and g.get("stage") != "normal" else ""
        tip = f"{t.get('industry')}：{word}，信心 {num(t.get('confidence'), 2)}"
        if g:
            tip += f"\n市場關注度：{stage or '檔數太少'}（{g.get('n')} 檔裡 {g.get('n_active')} 檔異常活躍）"
        items.append((esc(t.get("industry")), SIGN[t["stance"]], t.get("confidence"),
                      f"<b>{num(t.get('confidence'), 2)}</b> {word}{hot}", tip))
    return _stance_chart("tilts", f"產業傾向：AI 看好與看壞的產業（未來 {fp.horizon_weeks} 週）",
                         "長條往右＝看好（紅）、往左＝看壞（藍）；長度是信心（0 到 1）。右邊的標籤是市場已經明顯注意的產業",
                         items, "看好", "看壞",
                         "看好而且已經高度關注的產業，利多可能已經反映在股價裡；理由與依據在下面的表格。")


def news_chart(fp: FactPack, output: dict | None) -> str:
    names = {s["code"]: s["name"] for s in fp.sections.get("news_stocks") or []}
    rows = sorted((output or {}).get("stock_news") or [],
                  key=lambda s: (s.get("stance") != "favor", -(s.get("confidence") or 0)))
    items = []
    for s in rows:
        if s.get("stance") not in ("favor", "avoid"):
            continue
        code, word = str(s.get("code")), "有利" if s.get("stance") == "favor" else "不利"
        items.append((f"<b>{esc(code)}</b> {esc(names.get(code, ''))}", SIGN[s["stance"]], s.get("confidence"),
                      f"<b>{num(s.get('confidence'), 2)}</b> {word}",
                      f"{code} {names.get(code, '')}：新聞輿論{word}，信心 {num(s.get('confidence'), 2)}"))
    media = "各家媒體的個股新聞標題、" if fp.sections.get("stocknews") else ""
    return _stance_chart("news", "新聞輿論：AI 判斷對個股有利或不利", "長條往右＝有利（紅）、往左＝不利（藍）；長度是信心（0 到 1）",
                         items, "有利", "不利", f"依中央社標題、{media}上市櫃重大訊息與 PTT 股票板的篇數判斷；理由與依據在下面的表格。")


def build_all(cfg: Config, fp: FactPack, output: dict | None) -> dict[str, str]:
    band = tuple(cfg.s("neutral_band", default=[0.45, 0.55]))
    out = {"scenarios": scenarios(output), "exposure": exposure(fp, cfg), "macro": macro(fp), "market": market(fp),
           "holdings": holdings(fp, output), "screen": screen_matrix(fp, output), "picks": "",
           "attention": attention(fp), "attrend": attention_trend(fp), "outlook": outlook_chart(fp, output),
           "tilts": tilts_chart(fp, output), "news": news_chart(fp, output)}
    picks = [c for c in (output or {}).get("picks") or []]
    if picks:
        judged = [t.get("code") for t in output.get("targets") or []]
        others = [c for c in judged if c not in picks]
        out["picks"] = calls(output, fp, band, codes=picks, name="picks", ranked=True,
                             title=f"推薦的 {len(picks)} 檔：{fp.horizon_weeks} 週後上漲的機率與基準率",
                             sub="依推薦順序排列；實心點是 AI 給的機率，空心圈是基準率（過去約 3 年同樣條件下上漲的比例）")
        out["calls"] = calls(output, fp, band, codes=others,
                             title=f"持股與固定追蹤的標的：{fp.horizon_weeks} 週後上漲的機率與基準率") if others else ""
        out["targets"] = targets(fp, picks + others)
    else:
        out["calls"] = calls(output, fp, band)
        out["targets"] = targets(fp)
    return out
