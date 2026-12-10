"""把事實包與 AI 輸出組成繁體中文 Markdown 週報。"""

from __future__ import annotations

import re

from twanalyst import progress
from twanalyst.config import Config
from twanalyst.factpack import FactPack, num, pct, pp, sig
from twanalyst.journal import label_for
from twanalyst.signals import finite
from twanalyst.synthesize import SynthesisResult
from twanalyst.validate import Validation

DISCLAIMER = ("> 本報告由程式彙整公開資料、再由 AI 依編號事實摘要而成，僅供個人研究參考，不構成投資建議。"
              "每個機率判斷都會在期滿後自動以還原報酬驗證。"
              "請勿以收費方式將本報告提供給他人（可能涉及《證券投資信託及顧問法》對證券投資顧問的規範）。")

SCENARIO_NAMES = {"base": "基本情境", "bull": "樂觀情境", "bear": "悲觀情境"}
DIRECTION = {"positive": "正面", "negative": "負面", "mixed": "方向不一"}
CONFIDENCE = {"low": "低", "medium": "中", "high": "高"}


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


def chart(name: str) -> list[str]:
    """圖表的位置記號。HTML 註解在 Markdown 裡看不到；網頁版（webpage.build）會把圖放在這裡。"""
    return [f"<!-- chart:{name} -->", ""]


def table(headers: list[str], rows: list[list[str]]) -> str:
    def esc(x) -> str:
        return str(x).replace("|", "\\|").replace("\n", " ")
    lines = ["| " + " | ".join(headers) + " |", "|" + "|".join(["---"] * len(headers)) + "|"]
    lines += ["| " + " | ".join(esc(c) for c in r) + " |" for r in rows]
    return "\n".join(lines)


def render(cfg: Config, fp: FactPack, output: dict | None, synth: SynthesisResult | None,
           validation: Validation | None, dry_run: bool, error: str | None = None) -> str:
    band = tuple(cfg.s("neutral_band", default=[0.45, 0.55]))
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

    if output:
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
    elif error:
        out += ["## AI 摘要", "", f"**AI 彙整失敗：** {md(error)}", "",
                "以下只有資料段落；排除問題後可重新執行 `twanalyst report`。", ""]
    else:
        out += ["## AI 摘要", "", "（dry-run：未呼叫 AI，本段從缺。）", ""]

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

    out += ["## 全球新聞主題（GDELT）", ""]
    rows = [[md(n["label"]), f"{n['recent_count_avg']:,.0f}", num(n["ratio"], 2), num(n["z"], 1, True),
             num(n["tone_recent"], 2, True), num(n["tone_base"], 2, True), n["last_date"], f"[{n['id']}](#fact-{n['id']})"]
            for n in s.get("news", [])]
    out += [table(["主題", "近7天日均篇數", "熱度倍數", "z", "語氣", "前期語氣", "資料至", "事實"], rows), ""]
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

    out += ["## 觀察標的資料", ""] + chart("targets")
    rows = []
    for t in s.get("targets", []):
        rows.append([f"{md(t['code'])} {md(t['name'])}", num(t.get("last_close")), t.get("last_date", "—"),
                     pct(t.get("ret_1w")), pct(t.get("ret_4w")), pct(t.get("ret_12w")), pp(t.get("rel_4w")),
                     num(t.get("pe")), num(t.get("dividend_yield")), num(t.get("rev_yoy"), 1, True),
                     pct(t.get("base_rate"), 0, False)])
    out += [table(["標的", "收盤", "日期", "1週", "4週", "12週", f"相對{fp.benchmark}(4週)", "本益比", "殖利率%",
                   "營收年增%", "基準率"], rows), ""]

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
    out += [""]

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
            "- 臺灣證券交易所 OpenAPI、證券櫃檯買賣中心 OpenAPI（依政府資料開放授權條款使用，資料來源：臺灣證券交易所、證券櫃檯買賣中心）",
            "- FRED, Federal Reserve Bank of St. Louis",
            "- Caldara, Dario and Matteo Iacoviello (2022), \"Measuring Geopolitical Risk,\" American Economic Review, "
            "April, 112(4), pp.1194-1225；資料取自 matteoiacoviello.com（Creative Commons BY）",
            "- The GDELT Project（DOC 2.0 API）",
            "- Polymarket（Gamma API）"]
    if any(st["source"] == "finmind" and st["last_ok"] for st in fp.source_status):
        out += ["- FinMind（僅供研究參考；原始資料不得轉散布）"]
    if cfg.s("ptt", "enabled", default=False):
        out += ["- PTT（只使用看板索引頁的每日計數）"]
    return "\n".join(out) + "\n"
