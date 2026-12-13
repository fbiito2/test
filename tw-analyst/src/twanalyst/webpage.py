"""把 Markdown 週報做成一頁可以直接用瀏覽器開的 HTML：樣式、圖表、互動都在同一個檔案裡，不連外。

build(markdown, charts)：markdown 是 report.render() 的輸出；charts 是 charts.build_all() 的結果，
會放進 Markdown 裡對應的 <!-- chart:名稱 --> 位置。
"""

from __future__ import annotations

import html
import re

from markdown_it import MarkdownIt
from markdown_it.common.utils import escapeHtml

# 週報的 Markdown 裡只該出現這幾種原始 HTML（都是 report.render() 自己寫的）；其他一律當成文字顯示。
_RAW_OK = re.compile(r'<a id="(fact-[A-Z]\d+|t-[0-9A-Za-z]+)">|</a>|<details><summary>[^<>]*</summary>|</details>|'
                     r'<!-- chart:[a-z]+ -->')
_PLACEHOLDER = re.compile(r"<!-- chart:([a-z]+) -->\n?")

# 標題開頭 → (段落代號, 上方導覽列顯示的短名稱)
SECTIONS = [("⚠️", "check", "檢查未通過"), ("AI 摘要", "summary", "AI 摘要"), ("一句話總結", "summary", "總結"),
            # 「本期推薦：<起算日> 收盤起 N 週，到 <期滿日>（…）」（2026-12-13 起；之前叫「本週推薦」，舊的報告檔還是那個標題）
            ("本期推薦", "picks", "本期推薦"), ("本週推薦", "picks", "本週推薦"),
            ("本週候選", "picks", "本週候選"), ("我的持股", "holdings", "我的持股"),
            ("市場關注度", "attention", "市場關注度"),
            ("全球情勢", "global", "全球情勢"), ("各面向的判讀", "domains", "各面向判讀"),
            ("本週主要變化", "changes", "主要變化"), ("情境", "scenarios", "情境"),
            ("全球 →", "transmission", "傳導路徑"), ("因子展望", "outlook", "因子與產業"),
            ("逐檔說明", "details", "逐檔說明"), ("沒有推薦", "passed", "沒推薦的候選"), ("篩選過程", "screen", "篩選過程"),
            ("標的判斷", "calls", "標的判斷"), ("AI 對篩選", "ai-notes", "AI 說明"),
            ("AI 對歷史檢驗", "ai-notes", "檢驗說明"), ("AI 指出的資料缺口", "gaps", "資料缺口"),
            ("曝險假設", "exposure", "曝險假設"), ("總經", "macro", "總經指標"), ("國內景氣", "domestic", "景氣與氣候"),
            ("官方政策聲明", "policy", "官方聲明"), ("全球事件", "world", "全球事件"),
            ("台灣新聞", "twnews", "台灣新聞輿論"), ("全球新聞", "news", "新聞主題"),
            ("預測市場", "markets", "預測市場"), ("台股大盤", "taiex", "大盤"), ("觀察標的", "watchlist", "觀察標的"),
            ("逐檔資料", "watchlist", "逐檔資料"),
            ("產業月營收", "revenue", "產業營收"), ("即將除權息", "events", "除權息"), ("過往判斷", "track", "判斷驗證"),
            ("權重檢討", "weights", "權重檢討"),
            ("資料狀態", "status", "資料狀態"), ("附錄", "facts", "事實清單"), ("資料來源", "sources", "資料來源")]

# 頁首的圖表捷徑：(圖表名稱, 顯示的文字)，順序和圖在頁面裡出現的順序相同
CHART_LINKS = [("scenarios", "情境機率"), ("outlook", "因子展望"), ("tilts", "產業傾向"), ("news", "個股新聞輿論"),
               ("attention", "市場關注度"), ("attrend", "關注度走勢"),
               ("picks", "推薦的機率"), ("holdings", "持股位置"), ("calls", "AI 機率與基準率"),
               ("screen", "篩選分數"), ("exposure", "敏感度矩陣"), ("macro", "3 年百分位"), ("market", "大盤與外資"),
               ("targets", "12 週走勢")]

MIN_COL_EM = (7, 16)   # 文字欄的最小寬度上限：一般的欄 7em；內容很長的欄（訊息、題目）16em
LONG_TEXT_EM = 24      # 最長的一格超過這個寬度就算「內容很長的欄」

_NUM = re.compile(r"[+\-−]?\d[\d,]*(\.\d+)?(e[+\-]?\d+)?\s*(%|個百分點)?(\s*✓)?")
# 不換行的欄：日期（可以帶時間、區間，或「起」「或更早」）、事實編號、「8／11 檔」這種計數、四個字以內的標籤、
# 百分比後面帶一小段括號說明（「4.44%（4 週前 2.13%）」）
_NOWRAP = re.compile(r"\d{4}-\d{2}-\d{2}([T ][\d:+\-]+)?(\s*~\s*\d{4}-\d{2}-\d{2})?( 起| 或更早)?|[A-Z]\d+"
                     r"|\d+／\d+ 檔|[\u4e00-\u9fff]{1,4}|[+\-−]?[\d.]+%(（[^（）]{1,12}）)?")


def _raw_html(self, tokens, idx, options, env) -> str:
    s = tokens[idx].content
    return s if _RAW_OK.fullmatch(s.strip()) else escapeHtml(s)


def _markdown() -> MarkdownIt:
    md = MarkdownIt("commonmark", {"html": True}).enable("table")
    md.add_render_rule("html_block", _raw_html)
    md.add_render_rule("html_inline", _raw_html)
    return md


def _plain(s: str) -> str:
    return html.unescape(re.sub(r"<[^>]+>", "", s)).strip()


def _text_width(s: str) -> float:
    """一段文字排成一行大約多寬（單位 em）：中日韓文字與全形符號算 1，其餘算 0.55。"""
    return sum(1.0 if ord(ch) >= 0x2E80 else 0.55 for ch in s)


def _fix_table(m: re.Match) -> str:
    """表格包進可以橫向捲動的容器；整欄都是數字的靠右對齊，整欄都是日期、事實編號、計數或短標籤的不換行。
    其餘的文字欄給一個最小寬度（依內容長短，最多 MIN_COL_EM）：畫面窄的時候表格改成橫向捲動，文字欄不會被擠成一個字一行。"""
    t = m.group(0)
    rows = re.findall(r"<tr[^>]*>.*?</tr>", t, re.S)
    grid = [re.findall(r"<(t[dh])(\s[^>]*)?>(.*?)</\1>", r, re.S) for r in rows]
    cls, width = [], []
    for j in range(max((len(r) for r in grid), default=0)):
        cells = [_plain(r[j][2]) for r in grid if j < len(r)]
        vals = [v for v in cells[1:] if v not in ("", "—")]
        cls.append("num" if vals and all(_NUM.fullmatch(v) for v in vals)
                   else "nw" if vals and all(_NOWRAP.fullmatch(v) for v in vals) else "")
        longest = max((_text_width(v) for v in cells), default=0.0)
        width.append("" if cls[-1] else f"{min(longest, MIN_COL_EM[1] if longest > LONG_TEXT_EM else MIN_COL_EM[0]):.1f}em")

    def fix_row(rm: re.Match) -> str:
        k = -1

        def open_tag(om: re.Match) -> str:
            nonlocal k
            k += 1
            c = cls[k] if k < len(cls) else ""
            w = width[k] if k < len(width) else ""
            rest = om.group(2) or ""
            if c:
                return f'<{om.group(1)} class="{c}"{rest}>'
            return f'<{om.group(1)} style="min-width:{w}"{rest}>' if w and "style=" not in rest else om.group(0)

        return re.sub(r"<(t[dh])(\s[^>]*)?>", open_tag, rm.group(0))

    return '<div class="scroll">' + re.sub(r"<tr[^>]*>.*?</tr>", fix_row, t, flags=re.S) + "</div>"


def build(markdown: str, charts: dict[str, str] | None = None) -> str:
    body = _markdown().render(markdown)

    m = re.search(r"<h1[^>]*>(.*?)</h1>\s*", body, re.S)
    title_html = m.group(1) if m else "週報"
    if m:
        body = body[:m.start()] + body[m.end():]
    cut = body.find("<h2")
    intro, rest = (body[:cut], body[cut:]) if cut >= 0 else (body, "")

    nav: list[tuple[str, str]] = []

    def h2(mm: re.Match) -> str:
        text = mm.group(1)
        plain = _plain(text)
        sid, label = f"sec-{len(nav) + 1}", plain
        for prefix, s, lab in SECTIONS:
            if plain.startswith(prefix):
                sid, label = s, lab
                break
        if any(sid == used for used, _ in nav):
            sid = f"{sid}-{len(nav) + 1}"
        nav.append((sid, label))
        return f'<h2 id="{sid}">{text}</h2>'

    rest = re.sub(r"<h2[^>]*>(.*?)</h2>", h2, rest, flags=re.S)
    rest = re.sub(r"<table>.*?</table>", _fix_table, rest, flags=re.S)
    # 圖表最後才放進去：圖表裡自己的表格（敏感度矩陣）不經過上面的表格處理
    charts = charts or {}
    placed: set[str] = set()

    def place(pm: re.Match) -> str:
        placed.add(pm.group(1))
        return charts.get(pm.group(1), "")

    rest = _PLACEHOLDER.sub(place, rest)
    intro = _PLACEHOLDER.sub("", intro)
    jump = "".join(f'<a href="#chart-{k}">{label}</a>' for k, label in CHART_LINKS if k in placed and charts.get(k))
    if jump:  # 圖表散在各段落裡，頁首放一排捷徑可以直接跳過去
        rest = f'<nav class="figs" aria-label="圖表"><b>圖表</b>{jump}</nav>\n' + rest

    links = "".join(f'<a href="#{sid}">{html.escape(label)}</a>' for sid, label in nav)
    slots = {"DARK": DARK, "TITLE": html.escape(_plain(title_html)), "H1": title_html, "INTRO": intro.strip(),
             "LINKS": links, "REST": rest.strip()}
    # 只掃樣板一次：填進去的內容裡就算剛好有 __REST__ 這種字樣，也不會再被代換
    return re.sub(r"__(DARK|TITLE|H1|INTRO|LINKS|REST)__", lambda sm: slots[sm.group(1)], PAGE)


DARK = ("--bg:#0d0f0e;--ink:#ebeeec;--mute:#a2a9a5;--line:#2a2f2c;--field:#102219;--fieldink:#b8f5d0;--hl:#15281e;"
        "--up:#eb6263;--down:#338ced;--flat:#7d8480;--grid:#232726;--axis:#4a504d;--zone:#1b1f1d;"
        "--up1:#39201f;--up2:#612f2e;--up3:#8e3f3f;--down1:#15283b;--down2:#1b3e63;--down3:#23578f;"
        "--mid:#3d423f;--midink:#ffffff;color-scheme:dark")

PAGE = """<!DOCTYPE html>
<html lang="zh-Hant">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>__TITLE__</title>
<style>
/* 顏色：紅＝正值／上漲／買超／偏多，藍＝負值／下跌／賣超／偏空，灰＝中性。亮、暗兩套各自選色。 */
:root{--bg:#ffffff;--ink:#111312;--mute:#585e5b;--line:#e2e5e3;--field:#b8f5d0;--fieldink:#0a1f13;--hl:#e7fbef;
--up:#ec4647;--down:#257de0;--flat:#8a908c;--grid:#e7e9e8;--axis:#b9bebb;--zone:#eceeed;
--up1:#fce1e2;--up2:#f9c0c0;--up3:#f59b9c;--down1:#dceafa;--down2:#b5d3f4;--down3:#89b9ee;
--mid:#d9dcda;--midink:#111312;color-scheme:light}
/* 一律白底（2026-12-12 使用者：「週報也是黑底」）：不跟著 Windows／瀏覽器的深色模式；要深色時在 <html> 加 data-theme="dark" */
:root[data-theme="dark"]{__DARK__}
*{box-sizing:border-box;min-width:0}
[hidden]{display:none!important}
html{scroll-padding-top:72px;scroll-behavior:smooth}
@media (prefers-reduced-motion:reduce){html{scroll-behavior:auto}}
body{margin:0;background:var(--bg);color:var(--ink);font:16px/1.65 system-ui,-apple-system,"PingFang TC","Noto Sans TC","Microsoft JhengHei",sans-serif;overflow-x:clip}
.band{padding:clamp(28px,4vw,56px) max(5vw,16px)}
.wrap{max-width:1080px;margin:0 auto}
.head{background:var(--field);color:var(--fieldink)}
h1,h2,h3{text-wrap:balance}
/* 標題三層要一眼分得出來（2026-12-12 使用者：「主標大標小標題都不明顯」）：h1 最大最粗、h2 上方粗線、h3 左邊直條 */
h1{font-size:clamp(32px,5vw,50px);line-height:1.12;margin:0 0 18px;font-weight:800;letter-spacing:.01em}
.head blockquote{margin:0 0 14px;padding:0;border:0;color:inherit;font-size:14px;max-width:75ch}
.head blockquote p{margin:0}
.head ul{margin:0;padding-left:1.2em;font-size:14px}
h2{font-size:clamp(24px,3vw,30px);line-height:1.25;margin:64px 0 18px;padding-top:16px;border-top:4px solid var(--ink);font-weight:800}
h2:first-child,.figs+h2{margin-top:0}
h3{font-size:20px;line-height:1.35;margin:36px 0 12px;padding-left:12px;border-left:4px solid var(--ink);font-weight:700}
h2+h3{margin-top:20px}
p,li{max-width:78ch}
a{color:inherit;text-decoration-color:var(--mute);text-underline-offset:3px}
a:hover{text-decoration-color:currentColor}
a:focus-visible,summary:focus-visible,.seg-part:focus-visible{outline:2px solid var(--ink);outline-offset:2px}
code{font-size:.92em;overflow-wrap:anywhere}
.toc{display:flex;gap:2px 20px;padding:0 max(5vw,16px);border-bottom:1px solid var(--line);background:var(--bg);font-size:14px;white-space:nowrap}
.toc a{flex:none;display:inline-flex;align-items:center;min-height:44px;text-decoration:none;color:var(--mute)}
.toc a:hover{color:var(--ink)}
@media (min-width:900px){.toc{position:sticky;top:0;z-index:2}}
pre,.scroll{overflow-x:auto}
.scroll{margin:0 0 18px}
table{border-collapse:collapse;width:100%;font-size:14px;line-height:1.45}
th{text-align:start;font-weight:600;border-bottom:2px solid var(--ink);padding:8px 10px;vertical-align:bottom}
td{border-bottom:1px solid var(--line);padding:7px 10px;vertical-align:top;overflow-wrap:anywhere}
.num{text-align:end;white-space:nowrap;font-variant-numeric:tabular-nums}
.nw{white-space:nowrap}
tbody tr:hover{background:var(--hl)}
details{margin:6px 0 20px;border-left:2px solid var(--line);padding-left:14px}
summary{cursor:pointer;font-weight:600;padding:10px 0}
details ul{margin-top:4px}
li{margin:4px 0}
li:has(> a[id]:target){background:var(--hl);outline:6px solid var(--hl)}
blockquote{margin:0 0 16px;padding-left:14px;border-left:2px solid var(--line);color:var(--mute)}
@media (max-width:600px){table{font-size:13px}th,td{padding:6px 8px}}

/* ---- 圖表 ---- */
.figs{display:flex;flex-wrap:wrap;align-items:center;gap:8px;margin:0 0 32px;font-size:14px}
.figs b{margin-right:4px}
.figs a{display:inline-flex;align-items:center;min-height:40px;padding:0 14px;border:1px solid var(--line);border-radius:999px;text-decoration:none}
.figs a:hover{border-color:var(--ink)}
.up{--c:var(--up)}.down{--c:var(--down)}.flat{--c:var(--flat)}.mid{--c:var(--mid)}
.chart{margin:0 0 22px;padding:16px;border:1px solid var(--line);border-radius:10px;max-width:860px}
.chart figcaption{margin:0 0 14px;font-size:15px;line-height:1.4}
.chart figcaption b{display:block}
.chart figcaption span{display:block;margin-top:2px;color:var(--mute);font-size:13px}
.chart .note{margin:10px 0 0;max-width:none;font-size:13px;color:var(--mute)}
.chart .scroll{margin:0}
.legend{display:flex;flex-wrap:wrap;gap:4px 16px;margin:12px 0 0;padding:0;list-style:none;font-size:13px;color:var(--mute)}
.legend li{display:inline-flex;align-items:center;gap:6px;margin:0;max-width:none}
.legend i{flex:none;position:static;margin:0}
.sw{width:12px;height:12px;border-radius:3px;background:var(--c)}
.sw.zone{background:var(--zone);border:1px solid var(--line)}
.sw.up3{background:var(--up3)}.sw.down3{background:var(--down3)}
.sw.ns{background:none;border:1px solid var(--axis)}
.sw.against{background:none;box-shadow:inset 0 0 0 2px var(--ink)}
.key{width:16px;height:2px;background:var(--ink)}
.key.axis{height:1px;background:var(--axis)}
.key.v{width:1px;height:12px}

.seg{display:flex;gap:2px;height:28px}
.seg-part{flex:0 1 0;display:flex;align-items:center;border-radius:4px;background:var(--c);color:#fff;font-size:13px;font-weight:600;white-space:nowrap}
.seg-part.mid{color:var(--midink)}
.seg-part span{padding-left:8px}

.db-row,.pr-row{display:grid;grid-template-columns:minmax(0,11em) minmax(0,1fr) auto;gap:0 12px;align-items:center;min-height:30px;font-size:14px}
.pr-row{grid-template-columns:minmax(0,17em) minmax(0,1fr) 2.4em}
.db-row:not(.db-axis):hover,.pr-row:not(.pr-axis):hover{background:var(--hl)}
.db-name,.pr-name{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.db-track,.pr-track{position:relative;height:30px;margin:0 7px}
.db-track i,.pr-track i{position:absolute}
.db-grid{top:0;bottom:0;width:1px;margin-left:-.5px;background:var(--axis)}
.db-band{top:0;bottom:0;background:var(--zone)}
.db-link{top:50%;height:2px;margin-top:-1px;background:var(--axis)}
.db-base,.db-dot{top:50%;width:10px;height:10px;margin:-5px 0 0 -5px;border-radius:50%}
.db-base{border:2px solid var(--mute);background:var(--bg)}
.db-dot{background:var(--c);box-shadow:0 0 0 2px var(--bg)}
.db-val{color:var(--mute);white-space:nowrap;font-variant-numeric:tabular-nums}
.rk{display:inline-block;min-width:1.5em;margin-right:4px;color:var(--mute);font-variant-numeric:tabular-nums}
.db-track.hp{background:linear-gradient(var(--axis),var(--axis)) center/100% 1px no-repeat}
.db-track.hp .db-band{top:6px;bottom:6px}
.lv{width:0;height:0;border-left:5px solid transparent;border-right:5px solid transparent}
.lv.add{border-bottom:7px solid var(--ink)}
.lv.trim{border-top:7px solid var(--ink)}
.db-track .lv{top:50%;margin-left:-5px}
.db-track .lv.add{margin-top:6px}
.db-track .lv.trim{margin-top:-13px}
.db-val b{display:inline-block;min-width:2.7em;margin-right:4px;text-align:end;color:var(--ink);font-weight:600}
@media (min-width:601px){.db.att .db-row{grid-template-columns:minmax(0,13em) minmax(0,1fr) auto}
.db.sbs.wide .db-row{grid-template-columns:minmax(0,19em) minmax(0,1fr) auto}}
.db-axis,.pr-axis{min-height:18px;font-size:11px;color:var(--mute)}
.db-axis .db-track,.pr-axis .pr-track{height:18px;background:none}
.db-axis span,.pr-axis span{position:absolute;top:2px;transform:translateX(-50%);font-variant-numeric:tabular-nums}
.db-axis span.first{left:0;transform:none}.db-axis span.last{right:0;transform:none}
.sb .sb-bar{top:50%;height:14px;margin-top:-7px;background:var(--c)}
.sb .sb-bar.up{border-radius:0 4px 4px 0}.sb .sb-bar.down{border-radius:4px 0 0 4px}
.sb-tag{display:inline-block;margin-left:6px;padding:0 6px;border:1px solid var(--axis);border-radius:4px;font-size:12px;line-height:18px;color:var(--ink)}
.pr-track{height:24px;background:linear-gradient(var(--axis),var(--axis)) center/100% 1px no-repeat}
.pr-zone{top:4px;bottom:4px;width:10%;background:var(--zone)}
.pr-zone.lo{left:0}.pr-zone.hi{right:0}
.pr-val{text-align:end;font-weight:600;font-variant-numeric:tabular-nums}
@media (max-width:600px){
.db-row,.pr-row{grid-template-columns:minmax(0,1fr) auto;padding-top:5px;line-height:1.4}
.db-track,.pr-track{grid-column:1/-1;grid-row:2;height:20px}
.pr-zone{top:3px;bottom:3px}
.db-axis>div:not(.db-track),.pr-axis>div:not(.pr-track){display:none}
.db-axis .db-track,.pr-axis .pr-track{grid-row:1}
}
/* 欄寬由外層決定、每一列（含刻度列）共用：各列的橫軸才會對齊，刻度也才對得到點的位置 */
@supports (grid-template-columns:subgrid){
.db,.pr{display:grid;grid-template-columns:minmax(0,11em) minmax(0,1fr) auto;column-gap:12px;font-size:14px}
.pr{grid-template-columns:minmax(0,17em) minmax(0,1fr) 2.4em}
.db.att{grid-template-columns:minmax(0,13em) minmax(0,1fr) auto}
.db.sbs.wide{grid-template-columns:minmax(0,19em) minmax(0,1fr) auto}
.db-row,.pr-row,.db.att .db-row,.db.sbs.wide .db-row{grid-column:1/-1;grid-template-columns:subgrid}
@media (max-width:600px){.db,.pr,.db.att,.db.sbs.wide{grid-template-columns:minmax(0,1fr) auto}}
}

.ts-cap{margin:12px 0 4px;font-size:13px;color:var(--mute)}
.ts-cap:first-child{margin-top:0}
.ts-panel{display:grid;grid-template-columns:52px minmax(0,1fr)}
.ts-y{position:relative;height:var(--h);font-size:11px;color:var(--mute);font-variant-numeric:tabular-nums}
.ts-y span{position:absolute;right:8px;transform:translateY(-50%);white-space:nowrap}
.ts-plot,.sp-plot{position:relative;height:var(--h);touch-action:pan-y}
.chart svg{display:block;width:100%;height:100%;overflow:visible}
.chart .grid{stroke:var(--grid);stroke-width:1;vector-effect:non-scaling-stroke}
.chart .axis{stroke:var(--axis);stroke-width:1;vector-effect:non-scaling-stroke}
.chart .ln{fill:none;stroke:var(--ink);stroke-width:2;stroke-linejoin:round;stroke-linecap:round;vector-effect:non-scaling-stroke}
.chart rect{fill:var(--c)}
.ts-dot{position:absolute;width:8px;height:8px;margin:-4px 0 0 -4px;border-radius:50%;background:var(--c,var(--ink));box-shadow:0 0 0 2px var(--bg);pointer-events:none}
.cross{position:absolute;top:0;bottom:0;width:1px;margin-left:-.5px;background:var(--mute);pointer-events:none}
.ts-x{position:relative;height:22px;font-size:11px;color:var(--mute);font-variant-numeric:tabular-nums}
.ts-x span{position:absolute;top:5px;transform:translateX(-50%);white-space:nowrap}
.ts-x .first{left:0;transform:none}.ts-x .last{right:0;transform:none}

.sps{display:grid;grid-template-columns:repeat(auto-fill,minmax(132px,1fr));gap:16px}
.sps.wide{grid-template-columns:repeat(auto-fill,minmax(180px,1fr))}
.sp-name{font-size:13px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.sp-plot{--h:56px;margin:4px 0}
.sp-val{font-size:13px;color:var(--mute);font-variant-numeric:tabular-nums}
.sp-val b{color:var(--ink);font-weight:600}

.mx{width:auto;min-width:100%;border-collapse:separate;border-spacing:2px;font-size:13px}
.mx th,.mx td{padding:6px 8px;border:0;border-radius:4px;text-align:center;white-space:nowrap;vertical-align:middle;font-variant-numeric:tabular-nums}
.mx thead th{font-weight:600;color:var(--mute)}
.mx th[scope=row],.mx thead th:first-child{position:sticky;left:0;z-index:1;background:var(--bg);text-align:start;font-weight:400;color:var(--ink)}
.mx tbody tr:hover{background:none}
.mx .ns{color:var(--mute)}
.mx .up1{background:var(--up1)}.mx .up2{background:var(--up2)}.mx .up3{background:var(--up3)}
.mx .down1{background:var(--down1)}.mx .down2{background:var(--down2)}.mx .down3{background:var(--down3)}
.mx .against{box-shadow:inset 0 0 0 2px var(--ink)}
@media (max-width:600px){
.mx th,.mx td{padding:6px}
.mx th[scope=row]{line-height:1.25}
.mx th[scope=row] span{display:block;max-width:6.5em;overflow:hidden;text-overflow:ellipsis;font-size:11px;color:var(--mute)}
}

.tip{position:fixed;z-index:9;left:0;top:0;max-width:min(300px,calc(100vw - 16px));padding:7px 10px;border-radius:6px;background:var(--ink);color:var(--bg);font-size:13px;line-height:1.45;white-space:pre-line;pointer-events:none;box-shadow:0 2px 10px rgba(0,0,0,.25)}
</style>
</head>
<body>
<header class="band head"><div class="wrap">
<h1>__H1__</h1>
__INTRO__
</div></header>
<nav class="toc scroll" aria-label="段落">__LINKS__</nav>
<main class="band"><div class="wrap">
__REST__
</div></main>
<script>
// 圖表的提示框：data-tip 是單一說明；data-tips 是一串（每個時間點一則），依游標的橫向位置取用並顯示十字線。
(function(){
  var tip=document.createElement('div');tip.className='tip';tip.hidden=true;document.body.appendChild(tip);
  var shown=[];
  function clear(){shown.forEach(function(c){c.hidden=true});shown=[]}
  function hide(){tip.hidden=true;clear()}
  function place(text,x,y){
    tip.textContent=text;tip.hidden=false;
    var w=tip.offsetWidth,h=tip.offsetHeight,vw=document.documentElement.clientWidth;
    tip.style.left=Math.min(Math.max(8,x-w/2),Math.max(8,vw-w-8))+'px';
    tip.style.top=(y-h-14<8?y+18:y-h-14)+'px';
  }
  function at(e){
    var el=e.target.closest?e.target.closest('[data-tips],[data-tip]'):null;
    if(!el){hide();return}
    clear();
    if(el.hasAttribute('data-tips')){
      var a=el._tips||(el._tips=JSON.parse(el.getAttribute('data-tips'))),r=el.getBoundingClientRect(),n=a.length;
      var i=Math.min(n-1,Math.max(0,Math.floor((e.clientX-r.left)/r.width*n)));
      (el.closest('[data-sync]')||el).querySelectorAll('.cross').forEach(function(c){
        c.style.left=((i+.5)/n*100)+'%';c.hidden=false;shown.push(c)});
      place(a[i],e.clientX,e.clientY);
    }else{place(el.getAttribute('data-tip'),e.clientX,e.clientY)}
  }
  document.addEventListener('pointermove',at);
  document.addEventListener('pointerdown',at);
  document.addEventListener('focusin',function(e){
    var el=e.target.closest?e.target.closest('[data-tip]'):null;
    if(el){var r=el.getBoundingClientRect();place(el.getAttribute('data-tip'),r.left+r.width/2,r.top)}
  });
  document.addEventListener('focusout',hide);
  document.documentElement.addEventListener('pointerleave',hide);
  window.addEventListener('scroll',hide,{passive:true});
})();
</script>
</body>
</html>
"""
