"""七個面向：把第一階段的事實依面向分組，讓 AI 對每一類都交代「看到什麼、怎麼傳到台股」。

2026-12-13 加入。使用者要的是「由全球各情勢、政治、氣候、輿論、流行、科學等等全球的各項因數來判斷台灣股市」（不只財經）。
光是多收資料不夠：原本的輸出格式沒有要求 AI 每一類都看，它只挑財經的寫，程式也不會發現。所以：

  1. index()：每一筆全球事實歸到一個面向（主題、指數、因子在設定檔裡用 domain 標；其他來源固定）。
  2. 第一次呼叫 AI 時把「每個面向有哪些事實」一起給它（FactPack.prompt_global 的 domains），
     要它寫 domain_reads：七個面向各一筆（synthesize.GLOBAL_RULES 第 14 條）。
  3. validate 檢查七類都有交代、引用的是那一類的事實；有事實卻說沒有資料、沒有事實卻說有影響，都是錯誤。
  4. reached()：這一類的判讀提到的產業與因子，有沒有出現在產業傾向與因子展望裡——也就是有沒有真的進到篩選分數。
     週報的「各面向的判讀」表列出來，判讀有影響卻沒有進分數的，檢查會列警示。

這個模組不引入套件裡其他模組（config 要引入它來檢查設定）。"""

from __future__ import annotations

# 順序就是週報與提示詞裡的順序
DOMAINS = (("finance", "財經"), ("politics", "政治"), ("climate", "天災與氣候"), ("epidemic", "疫情"),
           ("opinion", "輿論"), ("trends", "流行"), ("science", "科學與技術"))
KEYS = tuple(k for k, _ in DOMAINS)
LABELS = dict(DOMAINS)
DEFAULT = "finance"

# 判讀（domain_reads 的 read）
READS = ("impact", "no_clear_impact", "no_data")
READ_LABELS = {"impact": "有明確影響", "no_clear_impact": "沒有明確影響", "no_data": "沒有資料"}
# 方向
DIRECTIONS = ("positive", "negative", "mixed", "none")
DIRECTION_LABELS = {"positive": "有利", "negative": "不利", "mixed": "有利有弊", "none": "—"}

# 設定檔裡沒有 domain 欄位的來源：固定歸類
SOURCE_DOMAIN = {"gpr": "politics", "ndc": "finance", "noaa": "climate", "fed": "finance", "cbc": "finance",
                 "usgs": "climate", "gdacs": "climate", "who": "epidemic", "arxiv": "science", "ptt": "opinion"}
# Polymarket 依搜尋詞歸類（沒列到的算財經）
POLYMARKET_DOMAIN = {"taiwan": "politics", "tariff": "politics"}


def check(value, where: str) -> str:
    """設定檔裡的 domain 欄位：沒寫就是財經；寫錯就說清楚有哪些可以用。"""
    v = str(value or DEFAULT).strip()
    if v not in KEYS:
        raise ValueError(f"{where}：domain 必須是 {'、'.join(KEYS)} 其中之一，收到 {value!r}")
    return v


def term_domains(settings: dict) -> dict[str, str]:
    """中央社關鍵詞 → 面向（settings 的 news.cna_term_domains：面向 → 關鍵詞清單）。沒列到的關鍵詞算財經。"""
    out: dict[str, str] = {}
    for dom, terms in ((settings.get("news") or {}).get("cna_term_domains") or {}).items():
        if dom in KEYS:
            for t in terms or []:
                out[str(t)] = dom
    return out


def index(cfg, sections: dict) -> list[dict]:
    """每個面向有哪些事實。回傳七筆（順序固定）：{"domain", "label", "fact_ids"}；沒有事實的面向 fact_ids 是空的。

    只收「全球與大盤」的事實；逐檔的事實（重大訊息、PTT 逐檔篇數、候選股的資料）不在這裡，那些是個股新聞輿論用的。"""
    by: dict[str, list[str]] = {k: [] for k in KEYS}

    def put(domain: str, fid) -> None:
        if fid and fid not in by[domain]:
            by[domain].append(str(fid))

    theme_dom = {t.key: getattr(t, "domain", DEFAULT) for t in cfg.themes}
    macro_dom = {s.id: getattr(s, "domain", DEFAULT) for s in cfg.macro_series}
    factor_dom = {k: getattr(f, "domain", DEFAULT) for k, f in cfg.factors.items()}
    terms = term_domains(cfg.settings)

    for m in sections.get("macro") or []:
        put(macro_dom.get(m.get("series"), DEFAULT), m.get("id"))
    for r in sections.get("risk") or []:
        put(SOURCE_DOMAIN["gpr"], r.get("id"))
    for d in sections.get("domestic") or []:
        put(SOURCE_DOMAIN.get(d.get("source"), DEFAULT), d.get("id"))
    for p in sections.get("policy") or []:
        put(SOURCE_DOMAIN.get(p.get("source"), DEFAULT), p.get("id"))
    for e in sections.get("world") or []:
        put(SOURCE_DOMAIN.get(e.get("source"), DEFAULT), e.get("id"))
    for n in sections.get("news") or []:
        put(theme_dom.get(n.get("key"), DEFAULT), n.get("id"))
    for h in sections.get("headlines") or []:
        put(theme_dom.get(h.get("theme"), DEFAULT), h.get("id"))
    for h in (sections.get("cna") or {}).get("headlines") or []:
        # 中央社標題：依比對到的關鍵詞歸類（一則可以同時屬於兩類）；只提到股票、沒有關鍵詞的算財經
        doms = {terms.get(t, DEFAULT) for t in h.get("terms") or []} or {DEFAULT}
        for d in sorted(doms, key=KEYS.index):
            put(d, h.get("id"))
    for m in sections.get("pm") or []:
        put(POLYMARKET_DOMAIN.get(str(m.get("query") or ""), DEFAULT), m.get("id"))
    for m in sections.get("market") or []:
        put("finance", m.get("id"))
    ptt = sections.get("ptt") or {}
    put(SOURCE_DOMAIN["ptt"], ptt.get("id"))
    for f in sections.get("factors") or []:
        put(factor_dom.get(f.get("key"), DEFAULT), f.get("id"))
    ind = sections.get("industry") or {}
    put("finance", (ind.get("total") or {}).get("id"))
    for it in ind.get("items") or []:
        put("finance", it.get("id"))
    return [{"domain": k, "label": LABELS[k], "fact_ids": by[k]} for k in KEYS]


def reached(read: dict, output: dict) -> list[dict]:
    """這一筆判讀提到的產業與因子，有哪些出現在產業傾向與因子展望裡（＝進了篩選分數）。
    回傳 [{"kind": "industry"|"factor", "name", "stance"|"direction", "confidence"}]；看不出方向（flat）的因子不算。"""
    tilts = {str(t.get("industry")): t for t in output.get("industry_tilts") or []}
    outlook = {str(f.get("factor")): f for f in output.get("factor_outlook") or []}
    out = []
    for ind in read.get("industries") or []:
        t = tilts.get(str(ind))
        if t:
            out.append({"kind": "industry", "name": str(ind), "stance": t.get("stance"), "confidence": t.get("confidence")})
    for key in read.get("factors") or []:
        f = outlook.get(str(key))
        if f and f.get("direction") in ("up", "down"):
            out.append({"kind": "factor", "name": str(key), "direction": f.get("direction"), "confidence": f.get("confidence")})
    return out
