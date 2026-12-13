"""檢查 AI 輸出：事實編號存在、標的在清單內、機率合理、情境機率加總為 1、每檔都有反證與失效條件；
七個面向（財經、政治、天災與氣候、疫情、輿論、流行、科學）是不是都有交代、引用的是不是那一類的事實；
推薦是不是剛好那幾檔候選、持股的動作與價位代號是不是程式給的選項。
錯誤（errors）會在報告中醒目標示；數字比對只產生警示（warnings），因為推論中的數字不一定逐字出現在事實裡。"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from twanalyst import domains
from twanalyst import holdings as hold
from twanalyst.factpack import FactPack
from twanalyst.synthesize import GLOBAL_LINKS, GLOBAL_PREFIXES, MAX_STOCK_NEWS

_NUM = re.compile(r"[-+−]?\d[\d,]*\.\d+%?|[-+−]?\d[\d,]*%")
# 「全球情勢的影響」寫到這檔自己的因子敏感度或曝險檢驗的字樣：這時要引用這檔的 K 或 X 事實
_SENSITIVITY = re.compile(r"敏感度|經檢驗|曝險假設|t\s*=\s*[-+−]?\d|R²|1σ|一個標準差")
MAX_HINTS = 3      # 數字在引用的事實裡找不到時，最多列出幾筆「其實在這裡找得到」的事實
DIRECTIONS = ("up", "down", "flat")
STANCES = ("favor", "avoid")
MAX_TILTS = 6

# AI 輸出裡寫給人看的文字欄位。其餘欄位是代號、列舉值、數字或事實編號，程式要拿去比對，不能改動
TEXT_FIELDS = frozenset({"headline", "global_summary", "title", "detail", "taiwan_impact", "description", "triggers",
                         "driver", "channel", "reason", "data_gaps", "thesis", "point", "invalidation", "watch_next",
                         "rationale", "portfolio_note", "sensitivity_notes", "observation", "path"})
# 程式內部的英文名稱：小寫、用底線連接（例如 global_view、prob_up_4w、low_12w）
_INTERNAL_NAME = re.compile(r"(?<![A-Za-z0-9_])[a-z][a-z0-9]*(?:_[a-z0-9]+)+(?![A-Za-z0-9_])")


def map_text(output, fn):
    """對 AI 輸出裡寫給人看的文字欄位逐一套用 fn，回傳新的副本（原本的 dict 不動）。"""
    def walk(x, key=None):
        if isinstance(x, dict):
            return {k: walk(v, k) for k, v in x.items()}
        if isinstance(x, list):
            return [walk(v, key) for v in x]
        if isinstance(x, str) and key in TEXT_FIELDS:
            return fn(x)
        return x
    return walk(output)


def internal_names(output) -> set[str]:
    """AI 寫給人看的文字裡出現的程式內部英文名稱。"""
    found: set[str] = set()

    def collect(s: str) -> str:
        found.update(_INTERNAL_NAME.findall(s))
        return s
    map_text(output, collect)
    return found


@dataclass
class Validation:
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    valid_codes: set[str] = field(default_factory=set)     # targets 裡通過檢查、可以記錄判斷的代號
    valid_passed: set[str] = field(default_factory=set)    # passed 裡通過檢查的代號（沒推薦的候選）

    @property
    def ok(self) -> bool:
        return not self.errors


def _norm_num(s: str) -> str:
    """比對用的數字：去掉千分位、正負號與百分號，小數去掉尾端的 0（「跌 3.0%」和「-3%」算同一個數字）。
    2026-12-12 起不分正負號：AI 常把事實裡的「-5.0%」寫成「跌 5.0%」「年減 5%」，12-12 的週報 23 條數字警示有 18 條是這種誤報，
    真正放錯事實編號的 5 條被淹沒。代價是正負號寫反不再被抓到。"""
    n = s.replace(",", "").replace("−", "-").rstrip("%").lstrip("+-")
    if "." in n:
        n = n.rstrip("0").rstrip(".") or "0"
    return n


def _numbers(text: str) -> dict[str, str]:
    """文字裡的數字：比對用的形式 → 原文（警示裡顯示原文）。"""
    out: dict[str, str] = {}
    for m in _NUM.findall(text or ""):
        out.setdefault(_norm_num(m), m)
    return out


def _prob(p) -> bool:
    return isinstance(p, (int, float)) and not isinstance(p, bool) and 0 <= p <= 1


def validate(output: dict, fp: FactPack, codes: list[str] | None = None) -> Validation:
    """codes：可以評估的代號；省略時用事實包裡的標的（候選、持股、固定追蹤）。"""
    v = Validation()
    ids = fp.ids()
    role = {t["code"]: t.get("role") or "watch" for t in fp.targets}
    codes = list(codes) if codes is not None else list(role)
    candidates = [c for c in codes if role.get(c) == "candidate"]
    held = [c for c in codes if role.get(c) == "holding"]
    meta = {t["code"]: t for t in fp.targets}

    def check_ids(where: str, fids, required: bool = True) -> None:
        fids = list(fids or [])
        if required and not fids:
            v.errors.append(f"{where}：沒有引用任何事實編號")
        bad = [f for f in fids if f not in ids]
        if bad:
            v.errors.append(f"{where}：引用了不存在的事實編號 {bad}")

    # 每個數字出現在哪幾筆事實：引用的事實裡找不到時，指出其實在哪一筆（多半是事實編號放錯）
    num_index: dict[str, list[str]] = {}
    for f in fp.facts:
        for n in _numbers(f.text):
            num_index.setdefault(n, []).append(f.id)
    # AI 自己給的機率（例如持股理由裡寫「機率 0.44」）不是事實裡的數字
    own: set[str] = set()
    for t in list(output.get("targets") or []) + list(output.get("passed") or []):
        if _prob(t.get("prob_up_4w")):
            own.add(_norm_num(str(t["prob_up_4w"])))
    for s in output.get("scenarios") or []:
        if _prob(s.get("probability")):
            own.add(_norm_num(str(s["probability"])))

    def check_numbers(where: str, text: str, fids) -> None:
        fids = [str(f) for f in fids or []]
        cited = " ".join(f.text for fid in fids if (f := fp.fact(fid)))
        if not cited:
            return
        have = _numbers(cited)
        missing = {n: orig for n, orig in _numbers(text).items() if n not in have and n not in own}
        if not missing:
            return
        hints = [f"{missing[n]} 在 {'、'.join(hits)}" for n in sorted(missing)
                 if (hits := [h for h in num_index.get(n, []) if h not in fids]) and len(hits) <= MAX_HINTS]
        msg = f"{where}：數字 {[missing[n] for n in sorted(missing)]} 在引用的事實中找不到"
        if hints:
            msg += f"（{'；'.join(hints)} 找得到，可能是引用的事實編號放錯）"
        v.warnings.append(msg + "，請人工確認")

    # ---- 全球情勢 ----
    sc = output.get("scenarios") or []
    names = sorted(str(s.get("name")) for s in sc)
    if names != ["base", "bear", "bull"]:
        v.errors.append(f"情境必須剛好是 base、bull、bear 各一個，收到 {names}")
    total = 0.0
    for s in sc:
        p = s.get("probability")
        if not _prob(p):
            v.errors.append(f"情境 {s.get('name')} 的機率不在 0–1：{p!r}")
            continue
        total += float(p)
        check_ids(f"情境 {s.get('name')}", s.get("fact_ids"))
    if sc and abs(total - 1) > 0.02:
        v.errors.append(f"情境機率加總為 {total:.3f}，不是 1")

    for i, c in enumerate(output.get("top_changes") or [], 1):
        check_ids(f"本週變化 #{i}（{c.get('title', '')[:20]}）", c.get("fact_ids"))
    industries = {i["industry"] for i in fp.sections.get("industries", []) if i.get("tiltable")}
    for i, t in enumerate(output.get("transmission") or [], 1):
        check_ids(f"傳導路徑 #{i}（{t.get('driver', '')[:20]}）", t.get("fact_ids"))
        bad = [c for c in t.get("affected_codes") or [] if c not in codes]  # 舊格式的報告用代號
        if bad:
            v.errors.append(f"傳導路徑 #{i}：不在觀察清單的代號 {bad}")
        bad = [x for x in t.get("affected_industries") or [] if industries and x not in industries]
        if bad:
            v.errors.append(f"傳導路徑 #{i}：不在產業清單裡的產業 {bad}")

    # ---- 因子展望與產業傾向（程式拿去篩選全市場） ----
    factor_keys = [f["key"] for f in fp.sections.get("factors", [])]
    seen_f: set[str] = set()
    for f in output.get("factor_outlook") or []:
        key = str(f.get("factor"))
        where = f"因子展望 {key}"
        if key not in factor_keys:
            v.errors.append(f"{where}：不在因子清單裡")
            continue
        if key in seen_f:
            v.errors.append(f"{where}：重複出現")
            continue
        seen_f.add(key)
        if f.get("direction") not in DIRECTIONS:
            v.errors.append(f"{where}：方向必須是 up、down 或 flat，收到 {f.get('direction')!r}")
        if not _prob(f.get("confidence")):
            v.errors.append(f"{where}：信心不在 0–1：{f.get('confidence')!r}")
        check_ids(where, f.get("fact_ids"), required=f.get("direction") in ("up", "down"))
    if "factor_outlook" in output or factor_keys:
        absent = [k for k in factor_keys if k not in seen_f]
        if absent and output.get("scenarios"):
            v.warnings.append(f"AI 沒有對這些因子表態（篩選時當作沒有方向）：{absent}")
    seen_i: set[str] = set()
    tilts = output.get("industry_tilts") or []
    for t in tilts:
        ind = str(t.get("industry"))
        where = f"產業傾向 {ind}"
        if industries and ind not in industries:
            v.errors.append(f"{where}：不在產業清單裡")
            continue
        if ind in seen_i:
            v.errors.append(f"{where}：重複出現")
            continue
        seen_i.add(ind)
        if t.get("stance") not in STANCES:
            v.errors.append(f"{where}：必須是 favor 或 avoid，收到 {t.get('stance')!r}")
        if not _prob(t.get("confidence")):
            v.errors.append(f"{where}：信心不在 0–1：{t.get('confidence')!r}")
        check_ids(where, t.get("fact_ids"))
    if len(tilts) > MAX_TILTS:
        v.warnings.append(f"產業傾向列了 {len(tilts)} 個，超過要求的 {MAX_TILTS} 個")
    news_by_code: dict = fp.sections.get("news_by_code") or {}
    seen_n: set[str] = set()
    stock_news = output.get("stock_news") or []
    for s in stock_news:
        code = str(s.get("code"))
        where = f"新聞輿論 {code}"
        if code not in news_by_code:
            v.errors.append(f"{where}：不在可以表態的清單裡（這週沒有提到它的新聞、重大訊息或 PTT 事實）")
            continue
        if code in seen_n:
            v.errors.append(f"{where}：重複出現（篩選只用第一筆）")
            continue
        seen_n.add(code)
        if s.get("stance") not in STANCES:
            v.errors.append(f"{where}：必須是 favor 或 avoid，收到 {s.get('stance')!r}")
        if not _prob(s.get("confidence")):
            v.errors.append(f"{where}：信心不在 0–1：{s.get('confidence')!r}")
        check_ids(where, s.get("fact_ids"))
        if s.get("fact_ids") and not set(map(str, s["fact_ids"])) & set(news_by_code[code]):
            v.errors.append(f"{where}：沒有引用提到這檔的新聞、重大訊息或 PTT 事實（這一筆沒有放進篩選分數）")
        check_numbers(where, s.get("reason", ""), s.get("fact_ids"))
    if len(stock_news) > MAX_STOCK_NEWS:
        v.warnings.append(f"新聞輿論列了 {len(stock_news)} 檔，超過要求的 {MAX_STOCK_NEWS} 檔")

    # ---- 各面向的判讀（2026-12-13 起必填）：七類都要交代，而且引用的要是那一類的事實 ----
    # 使用者要的是用全球的政治、氣候、輿論、流行、科學等各種因素判斷台股；沒有這一段檢查，AI 只挑財經的寫也不會被發現。
    listed_by = {d["domain"]: [str(x) for x in d.get("fact_ids") or []] for d in fp.sections.get("domains") or []}
    reads = output.get("domain_reads")
    if listed_by and reads is None and output.get("scenarios"):
        v.errors.append(f"沒有寫各面向的判讀（{'、'.join(domains.LABELS[k] for k in listed_by)} 各一筆）")
    seen_d: set[str] = set()
    for r in reads or []:
        key = str(r.get("domain"))
        where = f"各面向判讀「{domains.LABELS.get(key, key)}」"
        if listed_by and key not in listed_by:
            v.errors.append(f"{where}：不是清單裡的面向")
            continue
        if key in seen_d:
            v.errors.append(f"{where}：重複出現")
            continue
        seen_d.add(key)
        listed = listed_by.get(key, [])
        read = r.get("read")
        if read not in domains.READS:
            v.errors.append(f"{where}：判讀必須是 {'、'.join(domains.READS)} 其中之一，收到 {read!r}")
            continue
        if read == "no_data":
            if listed:
                v.errors.append(f"{where}：這一類列了 {len(listed)} 筆事實，不能寫「沒有資料」")
            continue
        if not listed:
            v.errors.append(f"{where}：這一類沒有列任何事實，只能寫「沒有資料」，收到「{domains.READ_LABELS[read]}」")
            continue
        if r.get("direction") not in domains.DIRECTIONS:
            v.errors.append(f"{where}：方向必須是 {'、'.join(domains.DIRECTIONS)} 其中之一，收到 {r.get('direction')!r}")
        if not _prob(r.get("confidence")):
            v.errors.append(f"{where}：信心不在 0–1：{r.get('confidence')!r}")
        fids = [str(f) for f in r.get("fact_ids") or []]
        check_ids(where, fids)
        if fids and not set(fids) & set(listed):
            v.errors.append(f"{where}：沒有引用任何列給這一類的事實（這一類有 {len(listed)} 筆）")
        outside = [f for f in fids if f in ids and f not in listed]
        if outside and set(fids) & set(listed):
            v.warnings.append(f"{where}：另外引用了不屬於這一類的事實 {outside}")
        if not str(r.get("observation") or "").strip():
            v.errors.append(f"{where}：沒有寫這一類看到什麼")
        if not str(r.get("path") or "").strip():
            v.errors.append(f"{where}：沒有寫怎麼傳到台股（沒有明確影響時要寫為什麼沒有）")
        bad = [x for x in r.get("industries") or [] if industries and x not in industries]
        if bad:
            v.errors.append(f"{where}：不在產業清單裡的產業 {bad}")
        bad = [x for x in r.get("factors") or [] if x not in factor_keys]
        if bad:
            v.errors.append(f"{where}：不在因子清單裡的因子 {bad}")
        check_numbers(where, f"{r.get('observation', '')} {r.get('path', '')}", fids)
        if read == "impact" and not domains.reached(r, output):
            # 判讀說有影響，卻沒有反映在程式拿去算分數的兩張表裡：這一類等於沒有進篩選分數
            v.warnings.append(f"{where}：判讀是有明確影響，但它列的產業與因子沒有出現在產業傾向或因子展望裡"
                              "（這一類的判讀沒有進篩選分數），請看這一筆寫的原因")
    if reads is not None and listed_by:
        missing = [domains.LABELS[k] for k in listed_by if k not in seen_d]
        if missing:
            v.errors.append(f"各面向判讀少了：{'、'.join(missing)}")

    # ---- 推薦與沒推薦的候選 ----
    picks: list[str] = []
    for c in output.get("picks") or []:
        c = str(c)
        if c not in candidates:
            v.errors.append(f"推薦 {c}：不是這次篩出的候選")
        elif c in picks:
            v.errors.append(f"推薦 {c}：重複出現")
        else:
            picks.append(c)
    wanted = int(fp.sections.get("picks_wanted", 0) or 0)
    if candidates and "targets" in output and len(picks) != wanted:
        v.errors.append(f"應該推薦 {wanted} 檔，實際是 {len(picks)} 檔")
    passed_prob: dict[str, float] = {}
    for p in output.get("passed") or []:
        c = str(p.get("code"))
        where = f"沒推薦的候選 {c}"
        if c not in candidates:
            v.errors.append(f"{where}：不是這次篩出的候選")
        elif c in picks:
            v.errors.append(f"{where}：同時出現在推薦名單裡")
        elif c in passed_prob:
            v.errors.append(f"{where}：重複出現")
        elif not _prob(p.get("prob_up_4w")):
            v.errors.append(f"{where}：prob_up_4w 不在 0–1：{p.get('prob_up_4w')!r}")
        else:
            passed_prob[c] = float(p["prob_up_4w"])
            v.valid_passed.add(c)
    if candidates and "targets" in output:
        loose = [c for c in candidates if c not in picks and c not in passed_prob]
        if loose:
            v.warnings.append(f"這些候選既沒有被推薦、也沒有說明為什麼不選：{loose}")

    # ---- 逐檔評估 ----
    has_attention = any(fid.startswith("A") for fid in ids)
    legacy_basis: list[str] = []   # 改版前的報告沒有這兩項（2026-12-11 起才有）

    def check_basis(where: str, t: dict) -> None:
        """每檔必填的兩項依據：全球情勢的影響（要引用全球或大盤的事實）、市場關注度（要引用 A 事實）。"""
        g = t.get("global_link") or {}
        if not str(g.get("point") or "").strip():
            v.errors.append(f"{where}：沒有寫全球情勢的影響")
        if g.get("direction") not in GLOBAL_LINKS:
            v.errors.append(f"{where}：全球情勢的影響方向必須是 {'、'.join(GLOBAL_LINKS)} 其中之一，收到 {g.get('direction')!r}")
        check_ids(f"{where} 全球情勢的影響", g.get("fact_ids"))
        if g.get("fact_ids") and not any(str(f)[:1] in GLOBAL_PREFIXES and f in ids for f in g["fact_ids"]):
            v.errors.append(f"{where}：全球情勢的影響沒有引用任何全球或大盤的事實（{'、'.join(GLOBAL_PREFIXES)} 開頭）")
        # 2026-12-12：12-12 的週報有 15 檔寫的是這檔自己的敏感度檢驗，卻只引用全球事實（提示詞第 9 條已補上要求）
        code = str(t.get("code"))
        if _SENSITIVITY.search(str(g.get("point") or "")) and not any(
                str(f)[:1] in ("K", "X") and (fx := fp.fact(str(f))) is not None and fx.code in (code, None)
                for f in g.get("fact_ids") or []):
            v.warnings.append(f"{where} 全球情勢的影響：寫到這檔的因子敏感度或曝險檢驗，但沒有引用這檔的 K 或 X 事實，請人工確認")
        check_numbers(f"{where} 全球情勢的影響", g.get("point", ""), g.get("fact_ids"))
        a = t.get("attention_read") or {}
        if not str(a.get("point") or "").strip():
            v.errors.append(f"{where}：沒有寫市場關注度")
        check_ids(f"{where} 市場關注度", a.get("fact_ids"), required=has_attention)
        if has_attention and a.get("fact_ids") and not any(str(f).startswith("A") and f in ids for f in a["fact_ids"]):
            v.errors.append(f"{where}：市場關注度沒有引用任何 A 開頭的事實")
        check_numbers(f"{where} 市場關注度", a.get("point", ""), a.get("fact_ids"))

    seen: list[str] = []
    probs: dict[str, float] = {}
    for t in output.get("targets") or []:
        code = str(t.get("code"))
        where = f"標的 {code}"
        ok = True
        if code not in codes:
            v.errors.append(f"{where}：不在這次評估的清單中")
            continue
        if code in seen:
            v.errors.append(f"{where}：重複出現")
            continue
        seen.append(code)
        p = t.get("prob_up_4w")
        if not _prob(p):
            v.errors.append(f"{where}：prob_up_4w 不在 0–1：{p!r}")
            ok = False
        else:
            probs[code] = float(p)
            if p < 0.2 or p > 0.8:
                v.warnings.append(f"{where}：機率 {p:.2f} 偏極端，請確認證據是否足夠強")
        if not t.get("evidence"):
            v.errors.append(f"{where}：沒有證據")
        if not t.get("counter_evidence"):
            v.errors.append(f"{where}：沒有反方證據")
        if not str(t.get("invalidation") or "").strip():
            v.errors.append(f"{where}：沒有失效條件")
        for kind, items in (("證據", t.get("evidence") or []), ("反證", t.get("counter_evidence") or [])):
            for j, pt in enumerate(items, 1):
                check_ids(f"{where} {kind} #{j}", pt.get("fact_ids"))
                check_numbers(f"{where} {kind} #{j}", pt.get("point", ""), pt.get("fact_ids"))
        if "global_link" in t or "attention_read" in t:
            check_basis(where, t)
        else:
            legacy_basis.append(code)
        if code in passed_prob:
            v.warnings.append(f"{where}：同時出現在逐檔評估與「沒推薦的候選」，機率以逐檔評估的為準")
            v.valid_passed.discard(code)
        if ok:
            v.valid_codes.add(code)

    if legacy_basis and len(legacy_basis) < len(seen):
        v.errors.append(f"這些標的沒有寫全球情勢的影響與市場關注度：{legacy_basis}")
    elif legacy_basis:
        v.warnings.append("這份報告是改版前產生的：逐檔評估沒有「全球情勢的影響」與「市場關注度」兩項")
    if "targets" in output:
        must = picks + [c for c in codes if role.get(c) != "candidate"]
        absent = [c for c in must if c not in seen]
        if absent:
            v.warnings.append(f"AI 沒有對這些標的給出判斷：{absent}")
        low = [c for c in picks if c in probs]
        if low and passed_prob:
            floor_code = min(low, key=lambda c: probs[c])
            higher = [f"{c} {p:.2f}" for c, p in passed_prob.items() if p > probs[floor_code] + 1e-9]
            if higher:
                v.warnings.append(f"沒被推薦的候選裡有機率比推薦的還高的（{'、'.join(higher)}；推薦裡最低的是 "
                                  f"{floor_code} {probs[floor_code]:.2f}）：請看「沒推薦的候選」裡寫的理由")

    # ---- 持股 ----
    seen_h: set[str] = set()
    for h in output.get("holdings") or []:
        code = str(h.get("code"))
        where = f"持股 {code}"
        if code not in held:
            v.errors.append(f"{where}：不在持股清單中")
            continue
        if code in seen_h:
            v.errors.append(f"{where}：重複出現")
            continue
        seen_h.add(code)
        if h.get("action") not in hold.ACTIONS:
            v.errors.append(f"{where}：動作必須是 {'、'.join(hold.ACTIONS)} 其中之一，收到 {h.get('action')!r}")
        have = meta.get(code, {}).get("levels") or {}
        for key, label in (("add_level", "加碼參考價位"), ("trim_level", "減碼參考價位")):
            lv = h.get(key)
            if lv not in (None, hold.NONE) and lv not in have:
                v.errors.append(f"{where}：{label} {lv!r} 不是程式提供給這檔的價位代號（可用：{'、'.join(have) or '無'}）")
        if not str(h.get("rationale") or "").strip():
            v.errors.append(f"{where}：沒有說明理由")
        check_ids(where, h.get("fact_ids"))
        check_numbers(where, h.get("rationale", ""), h.get("fact_ids"))
    if "targets" in output:
        absent = [c for c in held if c not in seen_h]
        if absent:
            v.warnings.append(f"AI 沒有對這些持股給出動作：{absent}")

    leaked = internal_names(output)
    if leaked:
        v.warnings.append(f"AI 的文字裡出現程式內部的英文名稱 {sorted(leaked)}：有對應中文的，報告顯示時已換成中文；"
                          "其餘請人工確認意思")
    return v
