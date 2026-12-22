"""把事實包與 AI 輸出組成繁體中文 Markdown 週報。"""

from __future__ import annotations

import re
from collections import Counter
from datetime import date, timedelta

from twanalyst import holdings as hold
from twanalyst import attention, domains, journal, progress, screen, stocknews, weights
from twanalyst.config import Config
from twanalyst.factpack import FactPack, fval, num, pct, pp, sig
from twanalyst.journal import label_for
from twanalyst.signals import finite
from twanalyst.synthesize import SynthesisResult
from twanalyst.validate import Validation, map_text

# AI 有時會把輸入資料的欄位名稱照抄進句子裡（2026-12-10 的報告寫出了「global_view」）。提示已要求用中文，
# 這裡再把已知的名稱換成中文。只改報告的顯示，資料庫裡存的 AI 原文不動；validate 會另外列出警示。
DISPLAY_NAMES = {
    "global_view": "全球判斷", "candidates": "候選", "holdings": "持股", "picks_wanted": "推薦檔數",
    "base_rate": "基準率", "base_rate_n": "基準率樣本數", "prob_up_4w": "4 週上漲機率",
    "factor_outlook": "因子展望", "industry_tilts": "產業傾向", "top_changes": "本週主要變化",
    "data_gaps": "資料缺口", "sensitivity_notes": "歷史檢驗說明", "portfolio_note": "整體持股",
    "counter_evidence": "反方證據", "watch_next": "接下來觀察", "related_fact_ids": "相關事實",
    "last_date": "最後收盤日", "horizon_weeks": "預測期間", "previous_report": "上一份報告",
    "stocks_in_screen": "篩選名單檔數", "global_link": "全球情勢的影響", "attention_read": "市場關注度",
    "stock_news": "新聞輿論", "news_stocks": "可以表態的個股",
    "domain_reads": "各面向的判讀", "no_clear_impact": "沒有明確影響", "no_data": "沒有資料",
}


def display_names(fp: FactPack) -> dict[str, str]:
    """要換成中文的名稱：固定的欄位名、參考價位代號、這份事實包的因子代號。"""
    names = dict(DISPLAY_NAMES) | dict(hold.LEVELS)
    names |= {f["key"]: f["label"] for f in fp.sections.get("factors", []) if f.get("key") and f.get("label")}
    return names


def humanize(output: dict, fp: FactPack) -> dict:
    """把 AI 寫給人看的文字裡的程式名稱換成中文（回傳副本）。代號、列舉值、事實編號等欄位不動。"""
    names = display_names(fp)
    pat = re.compile(r"(?<![A-Za-z0-9_])(" + "|".join(map(re.escape, sorted(names, key=len, reverse=True)))
                     + r")(?![A-Za-z0-9_])")
    return map_text(output, lambda s: pat.sub(lambda m: names[m.group(1)], s))


DISCLAIMER = ("> 本報告由程式彙整公開資料、再由 AI 依編號事實摘要而成，僅供個人研究參考，不構成投資建議。"
              "每個機率判斷都會在期滿後自動以還原報酬驗證。"
              "請勿以收費方式將本報告提供給他人（可能涉及《證券投資信託及顧問法》對證券投資顧問的規範）。")

SCENARIO_NAMES = {"base": "基本情境", "bull": "樂觀情境", "bear": "悲觀情境"}
DIRECTION = {"positive": "正面", "negative": "負面", "mixed": "方向不一"}
CONFIDENCE = {"low": "低", "medium": "中", "high": "高"}
FACTOR_DIRECTION = {"up": "高於過去平均", "down": "低於過去平均", "flat": "看不出方向"}
STANCE = {"favor": "看好", "avoid": "看壞"}
GLOBAL_LINK = {"positive": "有利", "negative": "不利", "mixed": "有利有弊", "weak": "關聯弱"}
BASIS_CHARS = 60   # 表格裡「全球情勢的影響」「市場關注度」最多顯示幾個字，完整內容在逐檔說明
ROLE_ORDER = {"candidate": 0, "holding": 1, "watch": 2}
THESIS_CHARS = 80   # 表格裡的「核心看法」最多顯示幾個字，完整內容在逐檔說明
PASSED_NEWS = 3     # 沒推薦的候選，每檔最多列幾件新聞
_ANCHOR_OK = re.compile(r"[0-9A-Za-z]+")


# _ 夾在兩個字母或數字之間（例如 TWANALYST_MODEL）不會變成強調，不跳脫，原始檔比較好讀
_MD_INLINE = re.compile(r"[\\`*\[\]<>~]|(?<![^\W_])_|_(?![^\W_])")
_MD_LINE_START = re.compile(r"^([#>+=-]|\d+[.)])", re.M)
_FACT_ID = re.compile(r"[A-Z]\d+")


def md(x, keep_lines: bool = False) -> str:
    """把不是本模組寫的文字（外部資料、設定檔、AI 輸出）放進 Markdown 前先跳脫。

    跳脫 \\ ` * _ [ ] < > ~：避免 ] 截斷連結、< 被當成 HTML、* 和 _ 變成強調。| 交給 table() 處理。
    預設把換行與連續空白收成一個空格（清單項目、表格儲存格、標題用）。
    keep_lines=True 保留換行（段落用），並跳脫行首的 # > - + = 和「1.」，避免變成標題、引言或清單。
    """
    s = "" if x is None else str(x)
    if keep_lines:
        s = "\n".join(line.strip() for line in s.splitlines())
    else:
        s = " ".join(s.split())
    s = _MD_INLINE.sub(lambda m: "\\" + m.group(0), s)
    if keep_lines:
        s = _MD_LINE_START.sub(lambda m: m.group(1)[:-1] + "\\" + m.group(1)[-1], s)
    return s


def md_url(u) -> str | None:
    """連結網址：只接受 http(s)，用 <...> 包住，空白與 < > \\ 改成百分比編碼；其他回傳 None（不做成連結）。"""
    s = "" if u is None else str(u).strip()
    if not re.match(r"https?://", s, re.I):
        return None
    return "<" + re.sub(r"\s", "%20", s).replace("<", "%3C").replace(">", "%3E").replace("\\", "%5C") + ">"


def cite(fids) -> str:
    """AI 引用的事實編號做成頁內連結；格式不對的編號（例如夾帶網址）只當文字顯示。"""
    fids = list(fids or [])
    links = [f"[{f}](#fact-{f})" if _FACT_ID.fullmatch(str(f)) else md(f) for f in fids]
    return "〔" + "、".join(links) + "〕" if fids else ""


def headline_line(h: dict) -> str:
    url = md_url(h.get("url"))
    title = md(h.get("title"))
    return f"- [{h['id']}] {h['date']} {md(h.get('domain'))}：" + (f"[{title}]({url})" if url else title)


def news_item(it: dict) -> str:
    """個股新聞一件：日期、標題（連到原文）、媒體。"""
    url, title = md_url(it.get("link")), md(it.get("title"))
    more = f"等 {it['outlets']} 家" if int(it.get("outlets") or 1) > 1 else ""
    return f"{stocknews.taipei_day(it.get('published'))} " + (f"[{title}]({url})" if url else title) + f"（{md(it.get('source') or '—')}{more}）"


def stock_news_lines(fp: FactPack, code: str, title: str = "最近的新聞", limit: int | None = None) -> list[str]:
    """一檔股票最近的新聞，標題點得開。2026-12-22 之前的報告沒有這份資料，整段不出現。"""
    by = fp.sections.get("stocknews_targets")
    if by is None or code.startswith("00"):   # ETF 不收個股新聞
        return []
    s = by.get(code)
    if not s:
        return [f"**{title}：** 這幾天沒有可以列的報導（沒有收到，或收到的都濾掉了：排行與例行整理、只報漲跌、講的不是這家公司）。", ""]
    items = s["items"][:limit] if limit else s["items"]
    shown = sorted(items, key=lambda it: str(it.get("published")), reverse=True)
    some = f"，列 {len(shown)} 件" if s["n"] > len(shown) else ""
    return [f"**{title}**（{s['n']} 件不同的報導{some}）{cite(s.get('ids'))}", ""] + [f"- {news_item(it)}" for it in shown] + [""]


def chart(name: str) -> list[str]:
    """圖表的位置記號。HTML 註解在 Markdown 裡看不到；網頁版（webpage.build）會把圖放在這裡。"""
    return [f"<!-- chart:{name} -->", ""]


def table(headers: list[str], rows: list[list[str]]) -> str:
    def esc(x) -> str:
        return str(x).replace("|", "\\|").replace("\n", " ")
    lines = ["| " + " | ".join(headers) + " |", "|" + "|".join(["---"] * len(headers)) + "|"]
    lines += ["| " + " | ".join(esc(c) for c in r) + " |" for r in rows]
    return "\n".join(lines)


def anchor(code) -> str:
    """逐檔說明的錨點；代號含有英數以外的字元時不做錨點。"""
    return f'<a id="t-{code}"></a>' if _ANCHOR_OK.fullmatch(str(code)) else ""


def stock_link(code, name: str, linked: bool = True) -> str:
    label = f"{md(code)} {md(name)}".strip()
    return f"[{label}](#t-{code})" if linked and _ANCHOR_OK.fullmatch(str(code)) else label


def short(text, n: int = THESIS_CHARS) -> str:
    text = " ".join(str(text or "").split())
    return md(text[:n]) + ("…" if len(text) > n else "")


def level_cell(key, levels: dict, last: float | None) -> str:
    """價位代號 → 「60 日均線 1,052.30（−4.1%）」；括號是相對現價的距離。"""
    if not key or key == hold.NONE or key not in (levels or {}):
        return "—"
    v = levels[key]
    dist = f"（{pct(v / last - 1)}）" if finite(last) and last else ""
    return f"{hold.LEVELS.get(key, key)} {num(v)}{dist}"


def levels_table(levels: dict, last: float | None, marks: dict[str, str] | None = None) -> str:
    """程式算出的全部參考價位，由高到低；marks：價位代號 → 備註（例如「AI 選的加碼參考」）。"""
    rows = [[hold.LEVELS.get(k, k), num(v), pct(v / last - 1) if finite(last) and last else "—", (marks or {}).get(k, "")]
            for k, v in sorted(levels.items(), key=lambda kv: -kv[1])]
    return table(["價位", "數值", "距現價", "備註"], rows)


def screen_status(row: dict, scr: dict, picks: list[str] | None) -> str:
    code = row["code"]
    if code in (scr.get("candidates") or []):
        if picks is None:
            return "候選"
        return "推薦" if code in picks else "候選（沒推薦）"
    if code in (scr.get("excluded") or []):
        return "已在持股或固定追蹤"
    if any(d["code"] == code for d in scr.get("disposed") or []):
        return "處置股，不列候選"
    detail = scr.get("detail") or {}
    ranks = [detail[c]["rank"] for c in scr.get("candidates") or [] if c in detail]
    if ranks and row["rank"] < max(ranks):
        return "同產業名額已滿"
    return "—"


def part_cell(row: dict, key: str) -> str:
    v = (row.get("parts") or {}).get(key)
    return "—" if v is None else f"{v:+.2f}"


def factpack_role(role) -> str:
    return {"candidate": "候選", "holding": "持股", "watch": "固定追蹤"}.get(role, "固定追蹤")


def prob_cell(p) -> str:
    return num(p, 2) if isinstance(p, (int, float)) and finite(p) else "—"


def has_basis(judged: dict, codes) -> bool:
    """這些標的的 AI 評估有沒有「全球情勢的影響」「市場關注度」兩項（2026-12-11 之前的報告沒有）。"""
    return any("global_link" in (judged.get(c) or {}) for c in codes)


def link_label(j: dict) -> str:
    d = (j.get("global_link") or {}).get("direction")
    return GLOBAL_LINK.get(d, md(d)) if d else "—"


def link_cell(j: dict, n: int = BASIS_CHARS) -> str:
    g = j.get("global_link") or {}
    return f"{link_label(j)}：{short(g.get('point'), n)}" if g.get("point") else "—"


def attention_read_cell(j: dict, n: int = BASIS_CHARS) -> str:
    a = j.get("attention_read") or {}
    return short(a.get("point"), n) if a.get("point") else "—"


def attention_state(t: dict) -> str:
    """程式算的關注度狀態（不是 AI 的判斷）。"""
    a = t.get("attention")
    if not a:
        return "—"
    return f"異常活躍（{attention.since_text(a)}）" if a.get("active") else "平常範圍"


def basis_lines(j: dict) -> list[str]:
    """逐檔說明與持股段落裡的兩項依據，附引用的事實。"""
    out = []
    g, a = j.get("global_link") or {}, j.get("attention_read") or {}
    if g.get("point"):
        out += [f"**全球情勢的影響（{link_label(j)}）：** {md(g['point'])} {cite(g.get('fact_ids'))}".rstrip(), ""]
    if a.get("point"):
        out += [f"**市場關注度：** {md(a['point'])} {cite(a.get('fact_ids'))}".rstrip(), ""]
    return out


def judge_span(fp: FactPack, codes: list[str]) -> tuple[str | None, str | None, list[tuple[str, str]]]:
    """這幾檔的判斷期間：（起算日, 期滿日, 起算日和大家不一樣的 [(代號, 日期)]）。
    機率是「從各檔最後收盤日起算 horizon_weeks 週」的機率（記錄判斷時的 start_date 就是最後收盤日，
    期滿日＝起算日加 horizon_weeks 週，見 cli._predictions 與 journal）。起算日取最多檔共用的那一天。"""
    rows_by = {t["code"]: t for t in fp.targets}
    dates = {c: str(rows_by[c]["last_date"])[:10] for c in codes if (rows_by.get(c) or {}).get("last_date")}
    if not dates:
        return None, None, []
    start = Counter(dates.values()).most_common(1)[0][0]
    try:
        end = (date.fromisoformat(start) + timedelta(weeks=int(fp.horizon_weeks))).isoformat()
    except (TypeError, ValueError):
        return None, None, []
    return start, end, [(c, d) for c, d in dates.items() if d != start]


def picks_section(fp: FactPack, scr: dict, picks: list[str] | None, judged: dict, band: tuple) -> list[str]:
    """推薦名單（排在全球情勢與市場關注度之後）。picks 不是 None：AI 推薦的（依推薦順序）；None：沒有經過 AI 評估，列程式篩出的候選。"""
    rows_by = {t["code"]: t for t in fp.targets}
    cands = [c for c in scr.get("candidates") or [] if c in rows_by]
    if picks:
        # 標題寫明判斷期間（2026-12-13）：原本叫「本週推薦」，使用者看成只看這一週（「是 12/12～12/18？」），
        # 其實每一檔的機率是從最後收盤日起算 horizon_weeks 週
        start, end, others = judge_span(fp, picks)
        span = f"：{start} 收盤起 {fp.horizon_weeks} 週，到 {end}" if start else ""
        out = [f"## 本期推薦{span}（由高到低，共 {len(picks)} 檔）", ""] + chart("picks")
        basis = has_basis(judged, picks)
        rows = []
        for i, code in enumerate(picks, 1):
            t, j = rows_by[code], judged.get(code) or {}
            p = j.get("prob_up_4w")
            row = [str(i), stock_link(code, t["name"]), md(t.get("industry") or "—"), prob_cell(p),
                   prob_cell(t.get("base_rate")), label_for(p, band) if isinstance(p, (int, float)) else "—"]
            if basis:
                row += [link_cell(j), attention_read_cell(j), f"第 {t['screen_rank']} 名" if t.get("screen_rank") else "—",
                        pct(t.get("ret_4w")), pct(t.get("ret_12w"))]
            else:
                row += [f"第 {t['screen_rank']} 名" if t.get("screen_rank") else "—", num(t.get("last_close")),
                        pct(t.get("ret_4w")), pct(t.get("ret_12w")), short(j.get("thesis"))]
            rows.append(row)
        head = ["排名", "標的", "產業", "4週上漲機率", "基準率", "標籤"]
        head += (["全球情勢的影響", "市場關注度", "篩選名次", "近4週", "近12週"] if basis
                 else ["篩選名次", "收盤", "近4週", "近12週", "核心看法"])
        out += [table(head, rows), ""]
        f = scr.get("funnel") or {}
        if basis:
            out += ["- 「全球情勢的影響」「市場關注度」是 AI 逐檔寫的兩項依據，根據的是上面「全球情勢」與「市場關注度」兩節；"
                    "排名主要依這兩項，再用估值、營收、篩選分數交叉檢查。完整內容與引用的事實在「逐檔說明」。"]
        if start:
            when = f"從 {start} 收盤起算 {fp.horizon_weeks} 週、到 {end}，還原報酬 > 0"
            if others:
                when += "（" + "、".join(f"{c} 的最後收盤日是 {d}，從那天起算" for c, d in others) + "）"
            period = (f"- 判斷期間：機率是「{when}」的機率，不是只看這一週；期滿後自動驗證（見「過往判斷驗證」）。"
                      f"下一期週報會重新評估、另出一份名單，兩期的判斷期間會重疊。")
        else:
            period = f"- 機率是「{fp.horizon_weeks} 週後還原報酬 > 0」的機率。"
        out += [f"- 排名是 AI 逐檔評估 {len(cands)} 檔候選之後的推薦順序；候選是程式依這次的全球判斷，從成交金額前 "
                f"{f.get('members', '—')} 檔裡篩出來的（見「篩選過程」）。",
                period,
                f"- 基準率是這檔過去約 3 年、任一週起算 {fp.horizon_weeks} 週後上漲的比例。"
                f"標籤：機率 ≥ {band[1]:.2f} 為偏多、≤ {band[0]:.2f} 為偏空，其餘中性。",
                "- 每一檔的理由、反方證據、失效條件與參考價位在「逐檔說明」（點標的名稱可以跳過去）。"
                "推薦有沒有用，要看「過往判斷驗證」裡累積的結果。"]
        top = [(judged.get(c) or {}).get("prob_up_4w") for c in picks]
        top = [p for p in top if isinstance(p, (int, float))]
        if top and max(top) < band[1]:
            out += [f"- **注意：這次沒有任何一檔的機率達到偏多的門檻（{band[1]:.2f}）。**排名只代表候選之間的相對順序，"
                    "不代表 AI 認為現在適合買進。"]
        out += [""]
        return out
    if picks is not None:
        why = scr.get("reason") or ("這次沒有篩出候選" if scr else "沒有開啟全市場篩選（settings 的 universe.enabled）")
        return ["## 本期推薦", "", f"這次沒有推薦名單：{md(why)}", ""]
    if not cands:
        if not scr:
            return []
        return ["## 本週候選", "", f"沒有候選：{md(scr.get('reason') or '沒有股票通過篩選門檻')}", ""]
    detail = scr.get("detail") or {}
    used = scr.get("weights") or {}
    parts = [k for k in screen.PARTS if k in used]
    out = [f"## 本週候選（程式篩選，共 {len(cands)} 檔，未經 AI 評估）", ""]
    rows = []
    for code in cands:
        t, d = rows_by[code], detail.get(code) or {}
        rows.append([f"第 {d.get('rank', '—')} 名", stock_link(code, t["name"], linked=False), md(t.get("industry") or "—"),
                     num(d.get("score"), 2, True)] + [part_cell(d, k) for k in parts]
                    + [num(t.get("last_close")), pct(t.get("ret_4w")), pct(t.get("ret_12w")), num(t.get("rev_yoy"), 1, True)])
    out += [table(["篩選名次", "標的", "產業", "總分"] + [screen.PART_LABELS[k] for k in parts]
                  + ["收盤", "近4週", "近12週", "營收年增%"], rows), ""]
    out += ["- 這是程式算分數排出來的名單，不是推薦：沒有 AI 對全球情勢的判斷時，分數只用得到近 12 週動能與營收成長。"
            "正式的報告會先讓 AI 判斷全球情勢，再用它的判斷篩選，最後逐檔評估、選出推薦的幾檔。", ""]
    return out


def holdings_section(cfg: Config, fp: FactPack, output: dict | None, judged: dict) -> list[str]:
    rows = [t for t in fp.targets if t.get("role") == "holding"]
    if not rows:
        return ["## 我的持股", "",
                "還沒有設定持股。把持股寫進 `config/holdings.local.yaml`（格式見 `config/holdings.yaml` 裡的說明；"
                "`.local.yaml` 不會進 git），下次產生報告就會列出市值、未實現損益、占比、AI 的評估，以及程式算出的參考價位。", ""]
    costs = any(finite(t.get("cost")) for t in rows)  # 沒有任何一檔填成本時，成本與損益那幾欄整個不列
    total = (fp.sections.get("holdings") or {}).get("total") or {}
    calls = {h.get("code"): h for h in (output or {}).get("holdings") or []}
    rows.sort(key=lambda t: -((t.get("position") or {}).get("value") or 0))
    out = ["## 我的持股", ""] + chart("holdings")
    if total.get("n_priced"):
        missing = total["n"] - total["n_priced"]
        gap = f"（其中 {missing} 檔沒有價格資料，不計入合計）" if missing else ""
        out += [f"共 {total['n']} 檔{gap}，{hold.total_text(total)}。"
                + ("損益只算價差，沒有算手續費、證交稅，也沒有算持有期間領到的股利。" if hold.costed_count(total) else ""), ""]
    if total.get("n_priced", 0) > hold.costed_count(total):
        out += ["沒有填買進成本的持股只列市值與占比：在 `config/holdings.local.yaml` 替它加上 `cost`（每股買進均價），"
                "下次產生報告就會列出未實現損益，價位表也會多一列「你的成本」。", ""]
    head = ["標的", "股數"] + (["每股成本"] if costs else []) + ["現價", "市值"] + (["未實現損益", "報酬"] if costs else []) + ["占比"]
    basis = bool(output) and has_basis(judged, [t["code"] for t in rows])
    if output:
        head += ["AI 評估", f"{fp.horizon_weeks}週上漲機率"] + (["全球情勢", "市場關注度"] if basis else []) \
            + ["加碼參考價位", "減碼／停損參考價位"]
    body = []
    for t in rows:
        pos, c = t.get("position") or {}, calls.get(t["code"]) or {}
        last = pos.get("last_close")
        row = [stock_link(t["code"], t["name"], linked=t["code"] in judged), f"{t.get('shares', 0):,.0f}"]
        row += [num(t.get("cost"))] if costs else []
        row += [num(last), f"{pos['value']:,.0f}" if pos.get("value") is not None else "—"]
        row += [f"{pos['pnl']:+,.0f}" if pos.get("pnl") is not None else "—", pct(pos.get("pnl_pct"))] if costs else []
        row += [pct(pos.get("weight"), 1, False)]
        if output:
            j = judged.get(t["code"]) or {}
            row += [md(c.get("action") or "—"), prob_cell(j.get("prob_up_4w"))]
            row += [link_label(j), attention_state(t)] if basis else []
            row += [level_cell(c.get("add_level"), t.get("levels"), last),
                    level_cell(c.get("trim_level"), t.get("levels"), last)]
        body.append(row)
    out += [table(head, body), ""]
    if output:
        if basis:
            out += ["- 「全球情勢」是 AI 判斷這次的全球情勢對這檔有利或不利；「市場關注度」是程式依成交金額算的狀態。"
                    "兩項的說明與引用的事實在下面各檔的段落。"]
        out += ["- 「AI 評估」是加碼、續抱、減碼、出場四選一；兩個參考價位是 AI 從程式算好的價位裡選的"
                "（由歷史收盤價算出，括號是和現價的距離），AI 不能自己訂價位，也不會建議買賣的股數。這是研究參考，不是買賣建議。", ""]
        if output.get("portfolio_note"):
            out += ["**整體持股：** " + md(output["portfolio_note"]), ""]
    for t in rows:
        c = calls.get(t["code"]) or {}
        title = f"### {md(t['code'])} {md(t['name'])}" + (f"：{md(c['action'])}" if c.get("action") else "")
        out += [title, ""]
        out += basis_lines(judged.get(t["code"]) or {})
        if c.get("rationale"):
            out += [("**動作的理由：** " if basis else "") + md(c["rationale"], True) + " " + cite(c.get("fact_ids")), ""]
        lv = t.get("levels") or {}
        if lv:
            marks = {}
            for key, label in (("add_level", "AI 選的加碼參考"), ("trim_level", "AI 選的減碼／停損參考")):
                if c.get(key) in lv:
                    marks[c[key]] = (marks.get(c[key], "") + "、" + label).lstrip("、")
            out += [levels_table(lv, (t.get("position") or {}).get("last_close"), marks), ""]
        elif not t.get("position") or (t.get("position") or {}).get("value") is None:
            out += ["沒有價格資料：剛加進持股的標的要先執行一次 `twanalyst collect`。", ""]
    return out


def fact_link(fid) -> str:
    return f"[{fid}](#fact-{fid})" if fid else "—"


def count_cell(k, n) -> str:
    return "—" if k is None or n is None else f"{k}／{n} 檔"


def rank_cell(v) -> str:
    return f"{v * 100:.0f}" if finite(v) else "—"


def share_cell(g: dict) -> str:
    """這組股票占全部成員成交金額的比例，括號是 4 週前。"""
    then = f"（4 週前 {attention.share_text(g['share_4w'])}）" if finite(g.get("share_4w")) else ""
    return attention.share_text(g.get("share")) + then


def stage_cell(g: dict | None) -> str:
    if not g:
        return "—"
    return attention.STAGES.get(g.get("stage"), "—") if g.get("stage") else "檔數太少"


def attention_stock_rows(att: dict, codes: list[str]) -> list[list[str]]:
    rows = []
    for c in codes:
        r = att["stocks"].get(c) or {}
        rows.append([f"{md(c)} {md(r.get('name', ''))}".strip(), md(r.get("industry") or "—"), f"{r['pct'] * 100:.0f}",
                     f"{r['ratio']:.1f} 倍" if finite(r.get("ratio")) else "—",
                     attention.since_text(r) if r.get("active") else "—", pct(r.get("ret_4w")), pct(r.get("ret_12w")),
                     "處置股票" if r.get("disposed") else ""])
    return rows


def attention_section(fp: FactPack) -> list[str]:
    """市場關注度：哪些產業、題材的成交異常活躍，從哪一天開始。舊報告的事實包沒有這一段，就不列。"""
    att = fp.sections.get("attention") or {}
    if not att:
        return []
    out = ["## 市場關注度（產業與題材）", ""]
    if not att.get("ready"):
        return out + [f"這次沒有算市場關注度：{md(att.get('reason') or '資料不足')}", ""]
    st, base = att["settings"], att["base"]
    then = (f"，4 週前（{att['ago']}）是 {pct(base['active_4w'], 0, False)}"
            if att.get("ago") and finite(base.get("active_4w")) else "")
    out += [f"資金是不是開始往某個產業或題材集中、從哪一天開始。每檔股票近 {st['smooth']} 日的成交金額占比"
            f"（占篩選名單全部成員的成交金額），排到它自己過去 {st['window']} 個交易日的前 {(1 - st['hot']) * 100:.0f}% "
            f"就算「異常活躍」。到 {att['as_of']}，可以判斷的 {base['n']} 檔裡有 {base['n_active']} 檔"
            f"（{pct(base['active'], 0, False)}）異常活躍{then}；"
            "一個產業或題材裡異常活躍的比例明顯高於這個數字，才算市場正在注意它。", ""]
    out += chart("attention") + chart("attrend")

    groups = att.get("groups") or []
    marked = [g for g in att.get("industries") or [] if g.get("stage") != "normal"]
    rest = [g for g in att.get("industries") or [] if g.get("stage") == "normal"]

    def row(g: dict) -> list[str]:
        f = g.get("first")
        first = f"{md(f['code'])} {md(f['name'])}（{attention.since_text(f)}）" if f else "—"
        return [("題材｜" if g["kind"] == "group" else "") + md(g["label"]), stage_cell(g),
                count_cell(g["n_active"], g["n"]), count_cell(g.get("n_active_4w"), g.get("n_4w")),
                attention.since_text(g), first, share_cell(g), rank_cell(g.get("share_pct")), pct(g.get("ret_4w")),
                str(g["disposed"]) if g.get("disposed") else "—", fact_link(g.get("id"))]

    if groups or marked:
        out += [table(["產業／題材", "狀態", "異常活躍", "4 週前", "整組從何時", "最早的一檔", "占成交金額", "占比百分位",
                       "近4週漲跌中位數", "處置股", "事實"], [row(g) for g in groups + marked]), ""]
    if not marked:
        out += ["目前沒有任何產業的異常活躍比例明顯高於全部成員。", ""]
    if rest:
        out += [f"<details><summary>其餘 {len(rest)} 個產業（在平常範圍）</summary>", "",
                table(["產業", "異常活躍", "4 週前", "占成交金額", "占比百分位", "近4週漲跌中位數"],
                      [[md(g["label"]), count_cell(g["n_active"], g["n"]), count_cell(g.get("n_active_4w"), g.get("n_4w")),
                        share_cell(g), rank_cell(g.get("share_pct")), pct(g.get("ret_4w"))] for g in rest]), "", "</details>", ""]

    stock_head = ["標的", "產業", "成交占比百分位", f"近{st['smooth']}日／近{attention.RATIO_DAYS}日", "從何時異常活躍",
                  "近4週", "近12週", "備註"]
    for g in groups:
        out += [f"### 題材：{md(g['label'])}", ""]
        # 名單寫在 config/groups.local.yaml；不一定是使用者自己列的（2026-12-12 使用者：「我設定的？？？」），只寫出處
        lines = [f"題材名單共 {g['n_listed']} 檔" + (f"（出處：{md(g['note'])}）" if g.get("note") else "") + "。"]
        if g.get("stage"):
            lines.append(f"目前 {g['n']} 檔裡 {g['n_active']} 檔異常活躍，狀態：{stage_cell(g)}"
                         + (f"，整組從 {attention.since_text(g)}明顯偏高" if g.get("since") else "") + "。")
        else:
            lines.append(f"在篩選名單內而且歷史夠長的只有 {g['n']} 檔，不到 {attention.MIN_GROUP} 檔，無法判斷整組的狀態。")
        if g.get("news"):
            n = g["news"]
            lines.append(f"新聞主題「{md(n.get('label'))}」（GDELT）：近 7 天日均 {num(n.get('recent_count_avg'), 0)} 篇，"
                         f"是前期的 {num(n.get('ratio'), 2)} 倍（資料至 {n.get('last_date') or '—'}，{fact_link(n.get('id'))}）。")
        if g.get("missing"):
            lines.append(f"名單裡 {len(g['missing'])} 檔不在篩選名單內或歷史不夠長，沒有納入：{'、'.join(md(c) for c in g['missing'])}。")
        out += ["".join(lines), ""]
        codes = sorted(g.get("codes") or [], key=lambda c: (not att["stocks"][c].get("active"),
                                                            att["stocks"][c].get("since") or "", -att["stocks"][c]["pct"]))
        if codes:
            out += [table(stock_head, attention_stock_rows(att, codes)), ""]

    if att.get("n_new"):
        shown = att.get("new") or []
        out += ["### 剛開始異常活躍的股票", "",
                f"最近 {st['new_days']} 個交易日才開始異常活躍的有 {att['n_new']} 檔"
                + (f"，列出成交金額放大倍數最高的 {len(shown)} 檔" if att["n_new"] > len(shown) else "")
                + f"（{fact_link(att.get('new_id'))}）：", "", table(stock_head, attention_stock_rows(att, shown)), ""]

    out += ["- 狀態：**高度關注**＝異常活躍的比例明顯高於全部成員，而且過半；**升溫中**＝明顯偏高，比 4 週前多；"
            "**偏高**＝明顯偏高，但沒有比 4 週前多；**降溫中**＝4 週前明顯偏高，現在不是；其餘是平常。"
            f"「明顯」指單尾二項檢定 p < {attention.P_ENTER}（把每檔當成各自獨立，只用來排除檔數太少時的巧合）。",
            "- 「整組從何時」是這一段明顯偏高的起點，「最早的一檔」是目前異常活躍的成員裡最早開始的；"
            f"中間短暫回落不算中斷，最多往回找 {attention.RUN_DAYS} 個交易日（再早就標「或更早」）。",
            f"- 「占成交金額」是這組股票合計占篩選名單全部成員成交金額的比例（近 {st['smooth']} 日平均），"
            f"「占比百分位」是這個比例排在這組自己過去 {st['window']} 個交易日的第幾百分位。"
            "占比的百分位很高、異常活躍的檔數卻不多，代表資金集中在少數幾檔，不是整組一起動。",
            "- 這是已經發生的成交情形，不是預測，也沒有驗證過它和之後的報酬有沒有關係。成交放大可能是買盤也可能是賣壓，"
            f"要和漲跌一起看；{st['smooth']} 日平均會晚幾天才反應；只涵蓋成交金額前幾百檔，冷門股剛開始動的階段看不到。", ""]
    return out


def domain_section(output: dict, fp: FactPack) -> list[str]:
    """各面向的判讀（2026-12-13 起）：財經、政治、天災與氣候、疫情、輿論、流行、科學各一筆，AI 寫的；
    最後一欄「進篩選分數的地方」是程式比對的——這一類列的產業與因子，有沒有出現在產業傾向與因子展望裡。
    改版前的報告沒有這張表，整段不出現。"""
    reads = output.get("domain_reads")
    if not reads:
        return []
    listed = {d["domain"]: d.get("fact_ids") or [] for d in fp.sections.get("domains") or []}
    labels = {f["key"]: f.get("short") or f["label"] for f in fp.sections.get("factors", [])}
    by = {str(r.get("domain")): r for r in reads}

    def hit_text(h: dict) -> str:
        if h["kind"] == "industry":
            return f"產業傾向：{md(h['name'])}（{STANCE.get(h.get('stance'), md(h.get('stance')))}）"
        return f"因子展望：{md(labels.get(h['name'], h['name']))}（{FACTOR_DIRECTION.get(h.get('direction'), md(h.get('direction')))}）"

    rows, n_impact, n_scored, n_none, n_nodata = [], 0, 0, 0, 0
    for key, label in domains.DOMAINS:
        r, n = by.get(key), len(listed.get(key, []))
        name = f"**{label}**（{n} 筆事實）" if n else f"**{label}**（沒有事實）"
        if r is None:
            rows.append([name, "（AI 沒有寫這一類）", "—", "—", "—", "—"])
            continue
        read = r.get("read")
        if read == "no_data":
            n_nodata += 1
            rows.append([name, "沒有資料", "—", "—", "—", "—"])
            continue
        hits = domains.reached(r, output)
        conf = f"信心 {prob_cell(r.get('confidence'))}"
        if read == "impact":
            n_impact += 1
            n_scored += bool(hits)
            way = domains.DIRECTION_LABELS.get(r.get("direction"), md(r.get("direction")))
            verdict = f"有明確影響（{way}，{conf}）"
            score = "；".join(hit_text(h) for h in hits) if hits else "**沒有**：這一類的判讀沒有進篩選分數"
        else:
            n_none += 1
            verdict = f"{domains.READ_LABELS.get(read, md(read))}（{conf}）"
            score = "；".join(hit_text(h) for h in hits) if hits else "—"
        rows.append([name, verdict, md(r.get("observation")), md(r.get("path")), score, cite(r.get("fact_ids"))])
    summary = f"七個面向裡：有明確影響 {n_impact} 類"
    if n_impact:
        summary += f"（其中 {n_scored} 類進了篩選分數）"
    summary += f"、沒有明確影響 {n_none} 類、沒有資料 {n_nodata} 類。"
    return ["## 各面向的判讀", "",
            "AI 對七個面向各自的判讀：這一類這週看到什麼、怎麼傳到台股。每一筆只能引用那一類的事實；"
            "七類都要交代，看過之後沒有明確影響就照實寫。" + summary, "",
            table(["面向", "判讀", "看到什麼", "怎麼傳到台股", "進篩選分數的地方", "依據"], rows), "",
            "- 「進篩選分數的地方」不是 AI 寫的，是程式比對的：這一類列的產業與因子，有沒有出現在後面的「產業傾向」與「因子展望」裡"
            "（那兩張表才會換成篩選分數；因子要有方向才算，看不出方向的不算）。"
            "判讀有明確影響卻沒有進分數的，會列在最後面的「警示」。", ""]


def global_sections(output: dict, fp: FactPack) -> list[str]:
    out = ["## 全球情勢", "", md(output.get("global_summary"), True), ""] + domain_section(output, fp)
    out += ["## 本週主要變化", ""]
    for i, c in enumerate(output.get("top_changes") or [], 1):
        out += [f"### {i}. {md(c.get('title'))}", "", md(c.get("detail"), True) + " " + cite(c.get("fact_ids")), "",
                f"**對台股的意義：** {md(c.get('taiwan_impact'))}", ""]
    out += ["## 情境", ""] + chart("scenarios")
    rows = []
    for s in sorted(output.get("scenarios") or [], key=lambda s: ["base", "bull", "bear"].index(s.get("name"))
                    if s.get("name") in ("base", "bull", "bear") else 9):
        rows.append([md(SCENARIO_NAMES.get(s.get("name"), s.get("name"))), pct(s.get("probability"), 0, False),
                     md(s.get("description")), "；".join(md(x) for x in s.get("triggers") or []), cite(s.get("fact_ids"))])
    out += [table(["情境", "機率", "描述", "觀察指標", "依據"], rows), ""]
    out += ["## 全球 → 台股 傳導路徑", ""]
    rows = [[md(t.get("driver")), md(t.get("channel")), "、".join(md(x) for x in t.get("affected_industries") or []) or "—",
             md(DIRECTION.get(t.get("direction"), t.get("direction"))),
             md(CONFIDENCE.get(t.get("confidence"), t.get("confidence"))),
             cite(t.get("fact_ids"))] for t in output.get("transmission") or []]
    out += [table(["驅動因素", "傳導變數與機制", "影響產業", "方向", "信心", "依據"], rows), ""]

    outlook, tilts = output.get("factor_outlook") or [], output.get("industry_tilts") or []
    stock_news = output.get("stock_news") or []
    if outlook or tilts or stock_news:
        labels = {f["key"]: f["label"] for f in fp.sections.get("factors", [])}
        out += ["## 因子展望、產業傾向與新聞輿論", "",
                f"AI 對未來 {fp.horizon_weeks} 週的判斷。程式把它換成數字（方向 × 信心）去篩選全市場，所以這幾張表決定了候選名單。", ""]
        if outlook:
            order = {"up": 0, "down": 1, "flat": 2}
            rows = [[md(labels.get(f.get("factor"), f.get("factor"))), FACTOR_DIRECTION.get(f.get("direction"), md(f.get("direction"))),
                     prob_cell(f.get("confidence")), md(f.get("reason")), cite(f.get("fact_ids"))]
                    for f in sorted(outlook, key=lambda f: (order.get(f.get("direction"), 9), -(f.get("confidence") or 0)))]
            out += chart("outlook") + [table(["因子", f"未來 {fp.horizon_weeks} 週的平均水準", "信心", "理由", "依據"], rows), ""]
        if tilts:
            att = fp.sections.get("attention") or {}
            seen = {g["label"]: g for g in att.get("industries") or []} if att.get("ready") else None

            def noticed(ind) -> list[str]:
                if seen is None:
                    return []
                g = seen.get(ind)
                return [f"{stage_cell(g)}（{count_cell(g['n_active'], g['n'])}異常活躍）" if g else "—"]

            rows = [[md(t.get("industry")), STANCE.get(t.get("stance"), md(t.get("stance"))), prob_cell(t.get("confidence"))]
                    + noticed(t.get("industry")) + [md(t.get("reason")), cite(t.get("fact_ids"))]
                    for t in sorted(tilts, key=lambda t: (t.get("stance") != "favor", -(t.get("confidence") or 0)))]
            out += chart("tilts") + [table(["產業", "看法", "信心"] + (["市場關注度"] if seen is not None else []) + ["理由", "依據"], rows), ""]
            if seen is not None:
                out += ["「市場關注度」是程式依成交金額算的（見下一節「市場關注度」），不是 AI 的判斷："
                        "看好而且已經高度關注的產業，利多可能已經反映在股價裡；看好但還在平常範圍的，代表市場還沒有明顯反應。", ""]
        else:
            out += ["AI 這次沒有特別看好或看壞的產業。", ""]
        out += news_table(stock_news, fp)
    return out


NEWS_STANCE = {"favor": "有利", "avoid": "不利"}


def news_table(stock_news: list[dict], fp: FactPack) -> list[str]:
    """AI 對個股的新聞輿論判斷（stock_news）。"""
    if not fp.sections.get("news_stocks") and not stock_news:
        return []
    out = ["### 新聞輿論（個股）", ""]
    if not stock_news:
        return out + ["AI 這次沒有因為新聞或輿論特別看好或看壞的個股。", ""]
    names = {s["code"]: s["name"] for s in fp.sections.get("news_stocks") or []}
    rows = [[md(f"{s.get('code')} {names.get(str(s.get('code')), '')}".strip()),
             NEWS_STANCE.get(s.get("stance"), md(s.get("stance"))), prob_cell(s.get("confidence")),
             md(s.get("reason")), cite(s.get("fact_ids"))]
            for s in sorted(stock_news, key=lambda s: (s.get("stance") != "favor", -(s.get("confidence") or 0)))]
    media = "各家媒體的個股新聞標題、" if fp.sections.get("stocknews") else ""   # 2026-12-22 之前的報告沒有這份資料
    return out + [f"AI 依中央社標題、{media}上市櫃重大訊息與 PTT 股票板的篇數判斷；"
                  "程式把「方向 × 信心」放進篩選分數的「新聞輿論」一項（表上沒有的股票是 0）。", ""] + chart("news") + [
                  table(["標的", "看法", "信心", "理由", "依據"], rows), ""]


def cna_line(h: dict) -> str:
    url = md_url(h.get("url"))
    title = md(h.get("title"))
    extra = []
    if h.get("codes"):
        extra.append("提到 " + "、".join(md(c) for c in h["codes"]))
    if h.get("terms"):
        extra.append("關鍵詞 " + "、".join(md(t) for t in h["terms"]))
    return (f"- [{h['id']}] {h.get('time', '—')} 中央社｜{md(h.get('category') or '—')}："
            + (f"[{title}]({url})" if url else title) + (f"（{'；'.join(extra)}）" if extra else ""))


def taiwan_news_section(fp: FactPack) -> list[str]:
    """中央社標題、重大訊息、PTT 股票板的篇數（交給 AI 判斷新聞輿論的資料）。"""
    from twanalyst.sources.cna import FEED_LABELS

    s = fp.sections
    cw, aw, pw, sn = s.get("cna") or {}, s.get("announcements") or {}, s.get("ptt"), s.get("stocknews") or {}
    if not (cw.get("n") or aw.get("n_all") or pw or sn.get("id")):
        return []
    out = ["## 台灣新聞與輿論", ""]
    if cw.get("id"):
        f = fp.fact(cw["id"])
        out += [f"- {md(f.text if f else '')} [{cw['id']}](#fact-{cw['id']})", ""]
        heads = [h for h in cw.get("headlines") or [] if h.get("id")]
        if heads:
            out += [f"<details><summary>交給 AI 的中央社標題（{len(heads)} 則）</summary>", ""]
            out += [cna_line({**h, "category": FEED_LABELS.get(h.get("category"), h.get("category"))}) for h in heads]
            out += ["", "</details>", ""]
    if sn.get("id"):
        f = fp.fact(sn["id"])
        out += [f"- {md(f.text if f else '')} [{sn['id']}](#fact-{sn['id']})", ""]
        if sn.get("stocks"):
            out += [f"<details><summary>判斷全球情勢時給 AI 看的個股新聞（{len(sn['stocks'])} 檔）</summary>", ""]
            for x in sn["stocks"]:
                out += [f"- {md(x['code'])} {md(x['name'])}（{x['n']} 件，{fact_link(x['id'])}）："
                        + "；".join(news_item(it) for it in x["items"])]
            out += ["", "</details>", ""]
    if aw.get("id"):
        f = fp.fact(aw["id"])
        out += [f"- {md(f.text if f else '')} [{aw['id']}](#fact-{aw['id']})", ""]
        rows = [[f"{md(x['code'])} {md(x.get('name') or '')}", x["n"],
                 "；".join(f"{r['ann_date'][5:]} {md(' '.join(str(r['subject']).split())[:60])}"
                          + (f"（{r['count']} 則）" if r.get("count", 1) > 1 else "") for r in x["items"]),
                 f"[{x['id']}](#fact-{x['id']})"] for x in aw.get("stocks") or [] if x.get("id")]
        if rows:
            out += [table(["公司", "則數", "主旨（同一天同主旨合併，最多列 4 項）", "事實"], rows), ""]
    if pw and pw.get("id"):
        f = fp.fact(pw["id"])
        out += [f"- {md(f.text if f else '')} [{pw['id']}](#fact-{pw['id']})", ""]
        rows = [[f"{md(x['code'])} {md(x['name'])}", x["n"], x["bull"], x["bear"],
                 num(x.get("prev_per_day"), 1), f"[{x['id']}](#fact-{x['id']})"] for x in pw.get("stocks") or [] if x.get("id")]
        if rows:
            out += [table(["標的", "標題提到的篇數", "[標的]文看多", "[標的]文看空", "之前每天平均", "事實"], rows), ""]
    out += ["- 中央社與各家媒體的標題只代表媒體報導了什麼（標題裡法人的獲利預估與目標價是券商的看法，不是公司公布的）；"
            "重大訊息是公司自己的公告（已排除法說會、自結損益、資金貸與等例行公告）；"
            "PTT 只計算標題的篇數，程式不讀內文、也不把標題交給 AI。中央社、重大訊息與 PTT 從 2026-12-11 開始收集，"
            "各家媒體的個股新聞從 2026-12-22 開始。", ""]
    return out


def world_section(fp: FactPack) -> list[str]:
    """官方政策聲明（聯準會、中央銀行）與全球事件（地震、災害警報、疫情、科學）。全文很長的收合起來。"""
    policy, events = fp.sections.get("policy") or [], fp.sections.get("world") or []
    out: list[str] = []
    if policy:
        out += ["## 官方政策聲明", ""]
        for p in policy:
            f = fp.fact(p["id"])
            line = f"- {md(f.text if f else '')} [{p['id']}](#fact-{p['id']})"
            if p.get("long"):
                out += [f"<details><summary>{md(p['title'])}（{p['date']} 發布）全文</summary>", "", line, "", "</details>", ""]
            else:
                out += [line, ""]
        out += ["- 聯準會的聲明與預測取自 federalreserve.gov，中央銀行的決議取自 cbc.gov.tw 的新聞稿，都是原文、沒有經過改寫。", ""]
    if events:
        out += ["## 全球事件（天災、疫情、科學）", ""]
        for e in events:
            f = fp.fact(e["id"])
            out += [f"- {md(f.text if f else '')} [{e['id']}](#fact-{e['id']})"]
        out += ["", "- 這一段是已經發生的事件與數量的紀錄（USGS、GDACS、WHO、arXiv），不是預測；"
                    "AI 在判斷情境、傳導與產業傾向時會一起考慮。2026-12-13 才開始收集。", ""]
    return out


def macro_credits(cfg: Config, fp: FactPack) -> list[str]:
    """總經序列各來源要求的出處與聲明（只列 settings.yaml 的 macro_series 實際用到的來源；FinMind 另外列）。

    英文的聲明是各來源指定的文字，不要翻譯或改寫：
    - 紐約聯準銀行對利率資料要求附上那一段（它的範本用方括號留了資料名稱、發布者、sanction／endorse 給使用者填）。
    - 美國勞工統計局要求寫明「BLS.gov cannot vouch…」那一句，並註明取得資料的日期。
    - policyuncertainty.com 是 CC BY 4.0；資料檔裡寫要標示作者、論文與網站。"""
    used = {m.source for m in cfg.macro_series}
    got = next((st["last_ok"] for st in fp.source_status if st["source"] == "macro" and st["last_ok"]), None)
    out = []
    if "nyfed" in used:
        out.append("- Federal Reserve Bank of New York（markets.newyorkfed.org）：Effective Federal Funds Rate (EFFR)。"
                   "The Effective Federal Funds Rate (EFFR) is subject to the Terms of Use posted at newyorkfed.org. "
                   "The New York Fed is not responsible for publication of the EFFR by tw-analyst, "
                   "does not sanction or endorse any particular republication, and has no liability for your use.")
    if "bls" in used:
        out.append("- U.S. Bureau of Labor Statistics（Public Data API）：消費者物價指數、失業率、非農就業人數；"
                   f"取得時間（UTC）：{got or '還沒有收集成功過'}。"
                   "BLS.gov cannot vouch for the data or analyses derived from these data after the data have been "
                   "retrieved from BLS.gov.")
    if "frb" in used:
        out.append("- Board of Governors of the Federal Reserve System：H.10 Foreign Exchange Rates、"
                   "G.17 Industrial Production and Capacity Utilization（federalreserve.gov，公有領域）")
    if "epu" in used:
        out.append("- Economic Policy Uncertainty（www.PolicyUncertainty.com，Creative Commons Attribution 4.0）："
                   "Baker, Bloom & Davis, \"Measuring Economic Policy Uncertainty\"；"
                   "Davis, Steven J., 2016, \"An Index of Global Economic Policy Uncertainty,\" Macroeconomic Review, October；"
                   "\"Policy News and Stock Market Volatility\" by Scott Baker, Nicholas Bloom, Steven J. Davis and "
                   "Kyle Kost, 2019；\"The Unprecedented Stock Market Reaction to COVID-19\" by Scott R. Baker, "
                   "Nick Bloom, Steven J. Davis, Kyle Kost, Marco Sammon, and Tasaneeya Viratyosin")
    return out


def domestic_section(fp: FactPack) -> list[str]:
    dom = fp.sections.get("domestic") or []
    if not dom:
        return []
    rows = [[md(d["label"]), num(d["last"], 2), md(d["period"]), num(d.get("prev"), 2), num(d.get("yago"), 2),
             f"[{d['id']}](#fact-{d['id']})" if d.get("id") else "—"] for d in dom]
    return ["## 國內景氣與氣候", "", table(["指標", "最新", "資料期間", "上一期", "去年同期", "事實"], rows), "",
            "- 國發會景氣指標是月資料；聖嬰指數 ONI 是三個月移動平均。篩選時當成月變化的因子"
            "（每月公布那一週才有變化，其餘週是 0），和其他因子一起做迴歸。", ""]


def detail_sections(fp: FactPack, output: dict, picks: list[str], judged: dict, band: tuple) -> list[str]:
    rows_by = {t["code"]: t for t in fp.targets}
    order = [c for c in picks if c in judged]
    rest = [c for c in judged if c not in order and c in rows_by]
    rest.sort(key=lambda c: ROLE_ORDER.get(rows_by[c].get("role"), 9))  # 持股 → 固定追蹤（sorted 穩定：同身分維持 AI 的順序）
    out = ["## 逐檔說明", ""] + chart("calls")
    for code in order + rest:
        t, j = rows_by[code], judged[code]
        role = t.get("role") or "watch"
        tag = f"推薦第 {picks.index(code) + 1} 名" if code in picks else {"holding": "持股", "watch": "固定追蹤",
                                                                           "candidate": "候選（沒推薦）"}.get(role, "")
        p, b = j.get("prob_up_4w"), t.get("base_rate")
        out += [f"### {anchor(code)}{md(code)} {md(t['name'])}（{tag}）", ""]
        facts = [f"{fp.horizon_weeks} 週上漲機率 **{prob_cell(p)}**" + (f"（{label_for(p, band)}）" if isinstance(p, (int, float)) else ""),
                 f"基準率 {prob_cell(b)}" if finite(b) else "基準率尚無"]
        if t.get("industry"):
            facts.append(md(t["industry"]))
        if finite(t.get("last_close")):
            facts.append(f"收盤 {num(t['last_close'])}（{t.get('last_date', '—')}）")
        if t.get("screen_rank"):
            facts.append(f"篩選第 {t['screen_rank']} 名")
        if (t.get("attention") or {}).get("active"):
            facts.append(f"成交異常活躍（{attention.since_text(t['attention'])}）")
        out += ["｜".join(facts), "", md(j.get("thesis"), True), ""] + basis_lines(j) + ["**支持的證據**", ""]
        out += [f"- {md(e.get('point'))} {cite(e.get('fact_ids'))}" for e in j.get("evidence") or []]
        out += ["", "**反方證據**", ""]
        out += [f"- {md(e.get('point'))} {cite(e.get('fact_ids'))}" for e in j.get("counter_evidence") or []]
        out += ["", f"**失效條件：** {md(j.get('invalidation'))}", ""]
        if j.get("watch_next"):
            out += ["**接下來觀察：** " + "；".join(md(w) for w in j["watch_next"]), ""]
        out += stock_news_lines(fp, str(code))
        if t.get("disposal"):
            d = t["disposal"]
            out += [f"**注意：** 目前是處置股票（{d.get('start_date')} ～ {d.get('end_date')}）。", ""]
        lv = t.get("ref_levels") or {}
        if lv and role == "candidate":
            last = t.get("last_close")
            out += ["**參考價位**（程式由歷史收盤價算出，括號是和現價的距離；不是 AI 的建議）："
                    + "、".join(level_cell(k, lv, last) for k in lv), ""]
        elif role == "holding":
            out += ["動作與參考價位見上面的「我的持股」。", ""]
    passed = [p for p in output.get("passed") or [] if p.get("code") in rows_by]
    if passed:
        out += ["## 沒有推薦的候選", "",
                "這些也進了候選，AI 評估後沒有選。它們的機率同樣會記錄下來，期滿後和推薦的比較（推薦的有沒有比較準）。", ""]
        rows = [[stock_link(p["code"], rows_by[p["code"]]["name"], linked=False), md(rows_by[p["code"]].get("industry") or "—"),
                 f"第 {rows_by[p['code']]['screen_rank']} 名" if rows_by[p["code"]].get("screen_rank") else "—",
                 prob_cell(p.get("prob_up_4w")), prob_cell(rows_by[p["code"]].get("base_rate")), md(p.get("reason"))]
                for p in sorted(passed, key=lambda p: -(p.get("prob_up_4w") or 0))]
        out += [table(["標的", "產業", "篩選名次", f"{fp.horizon_weeks}週上漲機率", "基準率", "沒有選的理由"], rows), ""]
        if fp.sections.get("stocknews_targets") is not None:
            # 沒推薦的也列新聞：使用者 2026-12-22 拿一檔沒被推薦的股票的新聞來問，週報裡只有一句沒選的理由
            out += ["### 沒推薦的候選最近的新聞", "",
                    f"每檔最多列 {PASSED_NEWS} 件，點標題看原文；論壇貼文、排行與例行整理、只報漲跌、講的不是這家公司的不算。", ""]
            for p in sorted(passed, key=lambda p: -(p.get("prob_up_4w") or 0)):
                out += stock_news_lines(fp, str(p["code"]), f"{md(p['code'])} {md(rows_by[p['code']]['name'])}", PASSED_NEWS)
    return out


def screen_section(cfg: Config, fp: FactPack, scr: dict, picks: list[str] | None) -> list[str]:
    if not scr:
        return []
    out = ["## 篩選過程", ""]
    if not scr.get("ready"):
        return out + [f"這次沒有做全市場篩選：{md(scr.get('reason') or '資料不足')}", ""]
    f, st = scr.get("funnel") or {}, scr.get("settings") or {}
    used = scr.get("weights") or {}
    parts = [k for k in screen.PARTS if k in used]
    steps = [f"有成交資料的上市櫃公司 {f.get('companies', 0):,} 家", f"成交金額前 {f.get('members', 0):,} 檔",
             f"歷史股價已補齊的 {f.get('with_history', 0):,} 檔",
             f"至少 {st.get('min_weeks', '—')} 週股價、最近有成交的 {f.get('eligible', 0):,} 檔",
             f"候選 {f.get('candidates', 0)} 檔"]
    if picks:
        steps.append(f"AI 推薦 {len(picks)} 檔")
    out += ["- 漏斗：" + " → ".join(steps),
            "- 總分的組成：" + "、".join(f"{screen.PART_LABELS[k]} {used[k]:.0%}" for k in parts)
            + f"；同一個產業最多 {st.get('max_per_industry', '—')} 檔進候選；處置股、已在持股或固定追蹤清單的不列候選。"]
    if f.get("with_history", 0) < f.get("members", 0):
        out += [f"- 注意：成交金額前 {f.get('members', 0):,} 檔裡還有 {f.get('members', 0) - f.get('with_history', 0):,} 檔的歷史股價沒有補完"
                "（FinMind 每小時有請求上限），這些股票這次沒有參與篩選；之後每次收集會接著補。"]
    if scr.get("used_outlook") and scr.get("scenario"):
        out += ["- 代入的情境（AI 的因子展望；數字＝方向 × 信心，單位是該因子週變化的標準差）："
                + "、".join(f"{md(x['label'])} {x['move']:+.2f}" for x in scr["scenario"])]
    elif "macro" not in used:
        out += ["- 這次沒有用到「總經契合」：" + ("AI 對每個因子都沒有表態方向。" if scr.get("used_outlook")
                                               else "沒有 AI 的因子展望（dry-run 或 AI 第一步沒有成功）。")]
    if scr.get("tilts"):
        out += ["- 產業傾向（AI 看好為正、看壞為負）：" + "、".join(f"{md(k)} {v:+.2f}" for k, v in scr["tilts"].items())]
    if scr.get("news"):
        scale = float(scr.get("news_scale") or screen.NEWS_SCALE)
        names = {x["code"]: x["name"] for x in fp.sections.get("news_stocks") or []}
        out += [f"- 新聞輿論（AI 判斷有利為正、不利為負；方向 × 信心 × {scale:g}）："
                + "、".join(f"{md(c)} {md(names.get(c, ''))} {v * scale:+.2f}" for c, v in scr["news"].items())]
    out += [""] + chart("screen")
    rows = [[str(r["rank"]), f"{md(r['code'])} {md(r['name'])}", md(r.get("industry") or "—"), num(r.get("score"), 2, True)]
            + [part_cell(r, k) for k in parts]
            + [pct(r.get("ret_4w")), pct(r.get("ret_12w")), num(r.get("rev_yoy"), 1, True), screen_status(r, scr, picks)]
            for r in scr.get("rows") or []]
    out += [f"分數最高的 {len(rows)} 檔：", "",
            table(["名次", "標的", "產業", "總分"] + [screen.PART_LABELS[k] for k in parts] + ["近4週", "近12週", "營收年增%", "結果"],
                  rows), ""]
    if scr.get("disposed"):
        out += ["因為是處置股而沒有列入候選：" + "、".join(
            f"{md(d['code'])} {md(d['name'])}（第 {d['rank']} 名，處置到 {d['end_date']}）" for d in scr["disposed"]), ""]
    out += ["- 總經契合：每檔股票的週報酬對各因子的週變化做多元迴歸（同一週、最近最多 "
            f"{int(cfg.s('lookback_weeks', default=156))} 週），代入上面的情境，得到「情境成真時這檔股票同週報酬平均差多少」，"
            "估計不準的往 0 收縮，再換成全市場內的 z 分數。",
            "- 12週動能、營收成長（月營收年增率與累計年增率的平均）也是全市場內的 z 分數（限制在 ±3）；產業傾向的範圍是 −1 到 +1；"
            f"新聞輿論的範圍是 ±{float(scr.get('news_scale') or screen.NEWS_SCALE):g}（AI 沒有表態的股票是 0）。",
            "- 限制：這些是過去「同一週一起變動」的關係與常見的選股條件，沒有驗證過能預測未來。"
            "篩選用的歷史股價沒有還原配息（分割與面額變更有還原），候選股在評估前才另外補除權息資料。"
            "有沒有用，要看之後每週的驗證：推薦的、進了候選但沒推薦的、大盤，三者相比。", ""]
    return out


def legacy_ai_sections(output: dict, fp: FactPack, names: dict, band: tuple) -> list[str]:
    """改成「全市場篩選」之前的報告版面（output 沒有 picks）：重畫舊報告時用。"""
    out: list[str] = []
    out += ["## 一句話總結", "", md(output.get("headline"), True), "",
            "## 全球情勢", "", md(output.get("global_summary"), True), ""]
    out += ["## 本週主要變化", ""]
    for i, c in enumerate(output.get("top_changes") or [], 1):
        out += [f"### {i}. {md(c.get('title'))}", "", md(c.get("detail"), True) + " " + cite(c.get("fact_ids")), "",
                f"**對台股的意義：** {md(c.get('taiwan_impact'))}", ""]
    out += ["## 情境", ""] + chart("scenarios")
    rows = []
    for s in sorted(output.get("scenarios") or [], key=lambda s: ["base", "bull", "bear"].index(s.get("name"))
                    if s.get("name") in ("base", "bull", "bear") else 9):
        rows.append([md(SCENARIO_NAMES.get(s.get("name"), s.get("name"))), pct(s.get("probability"), 0, False),
                     md(s.get("description")), "；".join(md(x) for x in s.get("triggers") or []), cite(s.get("fact_ids"))])
    out += [table(["情境", "機率", "描述", "觀察指標", "依據"], rows), ""]
    out += ["## 全球 → 台股 傳導路徑", ""]
    rows = [[md(t.get("driver")), md(t.get("channel")),
             "、".join(f"{md(c)} {md(names.get(c, ''))}" for c in t.get("affected_codes") or []),
             md(DIRECTION.get(t.get("direction"), t.get("direction"))),
             md(CONFIDENCE.get(t.get("confidence"), t.get("confidence"))),
             cite(t.get("fact_ids"))] for t in output.get("transmission") or []]
    out += [table(["驅動因素", "傳導變數與機制", "影響標的", "方向", "信心", "依據"], rows), ""]

    out += ["## 標的判斷（4 週後還原報酬 > 0 的機率）", ""] + chart("calls")
    base = {t["code"]: t for t in fp.targets}
    rows = []
    for t in output.get("targets") or []:
        code, p = t.get("code"), t.get("prob_up_4w")
        b = base.get(code, {}).get("base_rate")
        thesis = t.get("thesis") or ""
        rows.append([f"{md(code)} {md(names.get(code, ''))}", num(p, 2), num(b, 2) if finite(b) else "—",
                     label_for(p, band) if isinstance(p, (int, float)) else "—",
                     md(thesis[:80]) + ("…" if len(thesis) > 80 else "")])
    out += [table(["標的", "機率", "基準率", "標籤", "核心看法"], rows), "",
            f"標籤規則：機率 ≥ {band[1]:.2f} 為偏多、≤ {band[0]:.2f} 為偏空，其餘為中性（不列入命中率）。", ""]
    for t in output.get("targets") or []:
        code = t.get("code")
        out += [f"### {md(code)} {md(names.get(code, ''))}", "", md(t.get("thesis"), True), "", "**支持的證據**", ""]
        out += [f"- {md(e.get('point'))} {cite(e.get('fact_ids'))}" for e in t.get("evidence") or []]
        out += ["", "**反方證據**", ""]
        out += [f"- {md(e.get('point'))} {cite(e.get('fact_ids'))}" for e in t.get("counter_evidence") or []]
        out += ["", f"**失效條件：** {md(t.get('invalidation'))}", ""]
        if t.get("watch_next"):
            out += ["**接下來觀察：** " + "；".join(md(w) for w in t["watch_next"]), ""]
    if output.get("sensitivity_notes"):
        out += ["## AI 對歷史檢驗的說明", "", md(output["sensitivity_notes"], True), ""]
    if output.get("data_gaps"):
        out += ["## AI 指出的資料缺口", ""] + [f"- {md(g)}" for g in output["data_gaps"]] + [""]
    return out


def weight_review_status(rv: dict | None) -> list[str]:
    """「過往判斷驗證」裡的一行：權重檢討累積到哪裡了。2026-12-11 以前的報告沒有這一項。"""
    if not rv:
        return []
    if rv.get("due") and rv.get("parts"):
        return [f"- 權重檢討：這一期到了，見下一節（{rv['scored']} 週的整份篩選分數）。"]
    h = rv["horizon_days"] // 7
    return [f"- 權重檢討：已存 {rv['saved']} 週的整份篩選分數，其中 {rv['matured']} 週已滿 {h} 週、可以算成績；"
            f"滿 {rv['min_weeks']} 週會在週報出第一次「權重檢討」，之後每 {rv['every']} 週一次。權重不會自動改。"]


def weight_review_section(rv: dict | None) -> list[str]:
    """到期時的「權重檢討」：每一項分數高的那一群，之後的報酬是不是真的比較好（weights.py）。"""
    if not rv or not rv.get("due") or not rv.get("parts"):
        return []
    h = rv["horizon_days"] // 7
    n = rv["scored"]
    rows = [[md(p["label"]), num(p["weight"], 2) if p["weight"] is not None else "—", p["weeks"], pct(p["spread"], 2),
             pct(p["hit"], 0, False), num(p["ic"], 2, True), num(p["t"], 1, True), md(p["verdict"])] for p in rv["parts"]]
    return ["## 權重檢討", "",
            f"用 {n} 週的整份篩選分數（{rv['first']} 起，最近算好的是 {rv['last_scored']} 那一週）檢查每一項：分數最高的五分之一，"
            f"之後 {h} 週的還原報酬比最低的五分之一平均高多少（產業傾向與個股新聞是 AI 看好的減看壞的）。"
            "正的代表分數高的之後真的比較好。", "",
            table(["項目", "目前權重", "週數", "高分組 − 低分組", "高分組較好的週數", "排名相關", "可信度（t 值）", "結論"], rows), "",
            f"- 每週的 {h} 週期間互相重疊，{n} 週大約只相當於 {n * 7 / rv['horizon_days']:.0f} 段不重疊的期間，t 值已經照這個打折。",
            f"- 結論：t ≥ {weights.T_STRONG:g}「有效」；t ≤ −{weights.T_STRONG:g}「反向，建議檢討」；累積 {weights.LONG_WEEKS} 週以上而 "
            f"|t| < {weights.T_WEAK:g}「一年看不出效果，建議檢討」；其他是「還看不出來」。週數不到 {rv['min_weeks']} 的是「樣本還不夠」。",
            "- 權重不會自動改。要改的話，改設定檔 settings 的 screen.weights。", ""]


def render(cfg: Config, fp: FactPack, output: dict | None, synth: SynthesisResult | None,
           validation: Validation | None, dry_run: bool, error: str | None = None) -> str:
    band = tuple(cfg.s("neutral_band", default=[0.45, 0.55]))
    if output:
        output = humanize(output, fp)
    # 名稱以事實包為準：重畫舊報告時，觀察清單可能已經改過
    names = {t.code: t.name for t in cfg.targets} | {t["code"]: t["name"] for t in fp.targets}
    out: list[str] = [f"# 全球情勢 × 台股週報（資料日 {fp.as_of}）", "", DISCLAIMER, ""]
    meta = [f"產生時間（UTC）：{fp.generated_at}"]
    if synth:
        meta.append(f"模型：{synth.served_model}" + ("（伺服器端備援模型）" if synth.fallback_ran else ""))
        tok = f"tokens：輸入 {synth.input_tokens:,}、輸出 {synth.output_tokens:,}"
        if synth.cost_usd is not None:
            tok += f"；估計費用約 US${synth.cost_usd:.2f}（依設定的單價" + ("，備援模型實際單價可能不同" if synth.fallback_ran else "") + "）"
        meta.append(tok)
    if dry_run:
        meta.append("**dry-run：未呼叫 AI，只列出資料。**")
    out += ["- " + m for m in meta] + [""]

    if validation and validation.errors:
        out += ["## ⚠️ AI 輸出檢查未通過", "", "以下問題代表這份報告的 AI 段落可能不可靠：", ""]
        out += [f"- {md(e)}" for e in validation.errors] + [""]

    scr = fp.sections.get("screen") or {}
    rows_by = {t["code"]: t for t in fp.targets}
    has_stocks = bool(output) and "targets" in output
    legacy = has_stocks and "picks" not in output   # 改成「全市場篩選」之前產生的報告：照原本的版面
    if legacy:
        out += legacy_ai_sections(output, fp, names, band)
    else:
        picks = [c for c in (output or {}).get("picks") or [] if c in rows_by] if has_stocks else None
        judged = {t.get("code"): t for t in (output or {}).get("targets") or []} if has_stocks else {}
        if output:
            out += ["## 一句話總結", "", md(output.get("headline"), True), ""]
        elif error:
            out += ["## AI 摘要", "", f"**AI 彙整失敗：** {md(error)}", "",
                    "以下只有程式算出來的部分；排除問題後可重新執行 `twanalyst report`。", ""]
        else:
            out += ["## AI 摘要", "", "（dry-run：未呼叫 AI。以下的候選是程式只用動能與營收篩出來的，沒有經過 AI 對全球情勢的判斷，也沒有逐檔評估。）", ""]
        if output and error:
            out += [f"**AI 彙整只完成一部分：** {md(error)}", "",
                    "全球情勢的判斷已完成；下面的候選沒有經過逐檔評估。排除問題後可重新執行 `twanalyst report`。", ""]
        # 依據在前、結論在後：全球情勢 → 市場關注度 → 推薦 → 持股（2026-12-11 使用者要求）
        if output:
            out += global_sections(output, fp)
        out += attention_section(fp)
        out += picks_section(fp, scr, picks, judged, band)
        out += holdings_section(cfg, fp, output if has_stocks else None, judged)
        if has_stocks:
            out += detail_sections(fp, output, picks or [], judged, band)
        out += screen_section(cfg, fp, scr, picks)
        if output and output.get("sensitivity_notes"):
            out += ["## AI 對篩選與歷史檢驗的說明", "", md(output["sensitivity_notes"], True), ""]
        if output and output.get("data_gaps"):
            out += ["## AI 指出的資料缺口", ""] + [f"- {md(g)}" for g in output["data_gaps"]] + [""]

    # ---- 資料段落（不依賴 AI） ----
    s = fp.sections
    out += ["## 曝險假設與歷史檢驗", "",
            "同週週資料的單變數迴歸（標的週報酬 ~ 因子週變化），代表過去一起動的方向與強度，不代表可預測。"
            "β 的單位跟著因子走（例如每億元、每點），不同因子之間不能比大小；"
            "「1σ影響」＝因子週變化一個標準差時，同週報酬平均差多少（β × 標準差），可以跨因子比較。", ""]
    out += chart("exposure")
    arrow = {1: "↑", -1: "↓", 0: "?"}
    rows = [[f"{md(r['code'])} {md(names.get(r['code'], ''))}", md(r["factor_label"]), arrow[r["sign"]],
             sig(r["beta"]), pct(r.get("effect_1sd")), num(r["t"], 1, True), num(r["corr"], 2, True), r["n"],
             md(r["verdict"]), f"[{r['id']}](#fact-{r['id']})"] for r in s.get("sensitivity", [])]
    out += [table(["標的", "因子", "假設", "β", "1σ影響", "t", "相關", "週數", "結果", "事實"], rows), ""]

    out += ["## 總經與風險指標", ""] + chart("macro")
    rows = []
    for m in s.get("macro", []):
        if m["freq"] == "daily":
            chg1 = pct(m["chg_1w"], 2) if m["transform"] == "pct" else num(m["chg_1w"], 2, True)
            chg4 = pct(m["chg_4w"], 2) if m["transform"] == "pct" else num(m["chg_4w"], 2, True)
            rows.append([md(m["label"]), num(m["last"], 2), m["last_date"], chg1, chg4, num(m["z_1w"], 1, True),
                         pct(m["pct_rank_3y"], 0, False), f"[{m['id']}](#fact-{m['id']})"])
        else:
            chg1 = pct(m["chg_1m"], 2) if m["transform"] == "pct" else num(m["chg_1m"], 2, True)
            chg12 = pct(m["chg_12m"], 2) if m["transform"] == "pct" else num(m["chg_12m"], 2, True)
            rows.append([md(m["label"]), num(m["last"], 2), m["period"], f"月 {chg1}", f"年 {chg12}", "—", "—",
                         f"[{m['id']}](#fact-{m['id']})"])
    for r in s.get("risk", []):
        if "last_date" in r:
            rows.append([md(r["label"]), num(r["last"], 1), r["last_date"], num(r["chg_1w"], 1, True),
                         num(r["chg_4w"], 1, True), num(r["z_1w"], 1, True), pct(r["pct_rank_3y"], 0, False),
                         f"[{r['id']}](#fact-{r['id']})"])
        else:
            rows.append([md(r["label"]), num(r["last"], 3), r["period"], f"月 {pct(r['chg_1m'])}", "—", "—",
                         pct(r.get("pct_rank_3y"), 0, False), f"[{r['id']}](#fact-{r['id']})"])
    out += [table(["指標", "最新", "日期", "1週/月", "4週/年", "z", "3年百分位", "事實"], rows), ""]
    out += domestic_section(fp)
    out += world_section(fp)
    out += taiwan_news_section(fp)

    out += ["## 全球新聞主題（GDELT）", ""]
    rows = [[md(n["label"]), f"{n['recent_count_avg']:,.0f}", num(n["ratio"], 2), num(n["z"], 1, True),
             num(n["tone_recent"], 2, True), num(n["tone_base"], 2, True), n["last_date"], f"[{n['id']}](#fact-{n['id']})"]
            for n in s.get("news", [])]
    out += [table(["主題", "近7天日均篇數", "熱度倍數", "z", "語氣", "前期語氣", "資料至", "事實"], rows), ""]
    gaps = s.get("news_gaps")
    if gaps:
        f = fp.fact(gaps["id"])
        out += [f"- **這份報告缺的全球新聞**：{md(f.text if f else '')} [{gaps['id']}](#fact-{gaps['id']})", ""]
    if s.get("headlines"):
        out += ["<details><summary>代表性標題</summary>", ""]
        out += [headline_line(h) for h in s["headlines"]]
        out += ["", "</details>", ""]

    if s.get("pm"):
        out += ["## 預測市場（Polymarket）", ""]
        rows = [[md(m["question"]), pct(m["prob_yes"], 1, False), pp(m["chg_1w"]), md(m["end_date"] or "—"),
                 num(m["volume"], 0), f"[{m['id']}](#fact-{m['id']})"] for m in s["pm"]]
        out += [table(["市場", "Yes 機率", "1週變化", "到期", "累計成交量", "事實"], rows), ""]

    out += ["## 台股大盤", ""] + chart("market")
    out += [f"- {md(f.text)} [{f.id}](#fact-{f.id})" for f in fp.facts if f.cat == "market"] or ["- （沒有資料）"]
    out += [""]

    out += ["## 觀察標的資料" if legacy else "## 逐檔資料", ""] + chart("targets")
    rows = []
    picked = set((output or {}).get("picks") or [])
    for t in s.get("targets", []):
        role = "推薦" if t["code"] in picked else factpack_role(t.get("role"))
        rows.append([f"{md(t['code'])} {md(t['name'])}"] + ([] if legacy else [role])
                    + [num(t.get("last_close")), t.get("last_date", "—"),
                       pct(t.get("ret_1w")), pct(t.get("ret_4w")), pct(t.get("ret_12w")), pp(t.get("rel_4w")),
                       num(t.get("pe")), num(t.get("dividend_yield")), num(t.get("rev_yoy"), 1, True),
                       pct(t.get("base_rate"), 0, False)])
    out += [table(["標的"] + ([] if legacy else ["身分"])
                  + ["收盤", "日期", "1週", "4週", "12週", f"相對{fp.benchmark}(4週)", "本益比", "殖利率%", "營收年增%", "基準率"],
                  rows), ""]

    ind = s.get("industry") or {}
    if ind.get("items"):
        out += [f"## 產業月營收（{ind['ym']}）", ""]
        rows = [[md(i["industry"]), pct(i["yoy"]), pct(i["prev_yoy"]), i["n"], f"[{i['id']}](#fact-{i['id']})"]
                for i in ind["items"]]
        if ind.get("total"):
            rows.insert(0, ["全體上市櫃", pct(ind["total"]["yoy"]), "—", ind["total"]["n"],
                            f"[{ind['total']['id']}](#fact-{ind['total']['id']})"])
        out += [table(["產業", "年增", "上月年增", "家數", "事實"], rows), ""]

    events = [f"- {md(f.text)} [{f.id}](#fact-{f.id})" for f in fp.facts if f.cat == "event"]
    if events:
        out += ["## 即將除權息", ""] + events + [""]

    out += ["## 過往判斷驗證", ""]
    track = fp.track or {}
    o = track.get("overall", {})
    if o.get("n"):
        out += [f"- 已驗證 {o['n']} 筆；平均 Brier {o['brier']:.3f}，基準率 Brier {o['base_brier']:.3f}，"
                f"技能分數 {num(o.get('skill'), 2, True)}（> 0 代表勝過基準率）",
                f"- 非中性判斷 {o['calls']} 筆，命中 {o['hits']} 筆；平均機率 {o['avg_prob']:.2f}，實際上漲比例 {o['up_rate']:.2f}"]
        if o.get("n_vs_half"):
            out += [f"- 其中 {o['n_vs_half']} 筆判斷當時還算不出基準率（歷史資料不足），是和固定 0.5 比較；"
                    "0.5 是很寬鬆的比較對象，勝過它不代表勝過真正的基準率。"]
        out += [f"- 各期間重疊（每週一份、每份看 {fp.horizon_weeks} 週），各標的也彼此連動，"
                "所以獨立樣本比筆數少，筆數少時分數波動很大。"]
    else:
        out += [f"- 尚無到期可驗證的判斷（待驗證 {track.get('pending', 0)} 筆）。"]
    by_role = track.get("by_role") or {}
    if any(k in by_role for k in ("pick", "passed")):
        rows = [[journal.ROLE_LABELS[k], r["n"], num(r["avg_prob"], 2), num(r["up_rate"], 2), pct(r.get("avg_return")),
                 num(r["brier"], 3), num(r["base_brier"], 3)] for k in journal.ROLES if (r := by_role.get(k))]
        out += ["", table(["身分", "筆數", "平均機率", "實際上漲比例", f"平均{fp.horizon_weeks}週報酬", "Brier", "基準 Brier"], rows), "",
                "- 「推薦」和「候選但沒推薦」相比，才看得出 AI 的挑選有沒有用；和同期大盤相比，才看得出整套篩選有沒有用。"
                "「候選但沒推薦」不計入上面的整體分數。"]
    out += weight_review_status(s.get("weight_review"))
    out += [""]
    out += weight_review_section(s.get("weight_review"))

    out += ["## 資料狀態與警示", ""]
    rows = [[st["source"], st["last_status"], st["last_run"] or "—", st["last_ok"] or "—", md(st["message"])]
            for st in fp.source_status]
    out += [table(["來源", "最近狀態", "最近執行", "最近成功", "訊息"], rows), ""]
    prog = s.get("progress")
    if prog:
        out += ["### 資料累積進度", "", table(progress.HEADERS, progress.table_rows(prog)), ""]
        out += [f"- {n}" for n in progress.notes(prog)] + [""]
    warns = list(fp.warnings) + (validation.warnings if validation else [])
    if warns:
        out += ["<details><summary>警示（" + str(len(warns)) + "）</summary>", ""] + [f"- {md(w)}" for w in warns]
        out += ["", "</details>", ""]

    out += ["## 附錄：事實清單", ""]
    out += [f"- <a id=\"fact-{f.id}\"></a>**{f.id}** {md(f.text)}" for f in fp.facts]
    out += ["", "## 資料來源與授權", "",
            "- 臺灣證券交易所 OpenAPI、證券櫃檯買賣中心 OpenAPI（依政府資料開放授權條款使用，資料來源：臺灣證券交易所、證券櫃檯買賣中心）"]
    out += macro_credits(cfg, fp)
    out += ["- Caldara, Dario and Matteo Iacoviello (2022), \"Measuring Geopolitical Risk,\" American Economic Review, "
            "April, 112(4), pp.1194-1225；資料取自 matteoiacoviello.com（Creative Commons BY）",
            "- The GDELT Project（DOC 2.0 API）",
            "- Polymarket（Gamma API）",
            "- 中央社（中央通訊社）RSS：只用標題與連結，供個人研究、非商業使用；新聞的著作權屬於中央通訊社",
            "- 上市櫃公司重大訊息：臺灣證券交易所、證券櫃檯買賣中心 OpenAPI",
            "- 國家發展委員會「景氣指標及燈號」（政府資料開放平台資料集 6099）",
            "- NOAA Climate Prediction Center, Oceanic Niño Index (ONI)",
            "- PTT 批踢踢實業坊 Stock 板：只計算標題的篇數，不保存標題與內文",
            "- Federal Reserve Board：FOMC 聲明與經濟預測（federalreserve.gov，公有領域）",
            "- 中央銀行新聞稿（cbc.gov.tw，政府資料開放授權條款－第 1 版）",
            "- U.S. Geological Survey 地震目錄（earthquake.usgs.gov，公有領域）",
            "- GDACS 全球災害警報與協調系統（© European Union，CC BY 4.0；資訊僅供參考）",
            "- World Health Organization, Disease Outbreak News：只用標題（CC BY-NC-SA 3.0 IGO）",
            "- arXiv API：只用各分類的論文篇數（中繼資料 CC0）。Thank you to arXiv for use of its open access interoperability."]
    if any(m.source == "finmind" for m in cfg.macro_series) or any(
            st["source"] == "finmind" and st["last_ok"] for st in fp.source_status):
        out += ["- FinMind（僅供研究參考；原始資料不得轉散布）：台股歷史股價與法人資料、美股指數、美國公債殖利率、原油價格、臺幣匯率、"
                "個股新聞的標題與連結（新聞的著作權屬於各家媒體）"]
    if cfg.s("ptt", "enabled", default=False):
        out += ["- PTT（只使用看板索引頁的每日計數）"]
    return "\n".join(out) + "\n"
