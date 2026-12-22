"""各面向的判讀（2026-12-13 加入）：事實依面向分組、AI 七類都要交代、檢查、週報的那一段。全部用合成資料，不連網。

使用者：「我要的是由全球各情勢、政治、氣候、輿論、流行、科學等等全球的各項因數來判斷台灣股市」。
多收資料之後他問「該推導分析有加強嗎？」——當時的答案是輸入加了、推導的結構沒變：AI 只挑財經的寫也不會被發現。
這裡測的就是把那個洞補起來的部分。"""

import copy

import pytest

from conftest import with_local
from test_journal_e2e import AS_OF, global_output_for, populate, populate_universe, result
from twanalyst import domains, factpack, screen
from twanalyst.config import ConfigError
from twanalyst.report import render
from twanalyst.synthesize import SYSTEM_GLOBAL, global_schema
from twanalyst.validate import validate

ALL = ["finance", "politics", "climate", "epidemic", "opinion", "trends", "science"]


@pytest.fixture
def fp(conn, cfg):
    """有全市場篩選的第一階段事實包（所以有因子與產業清單）。"""
    populate(conn, cfg)
    populate_universe(conn, cfg)
    return factpack.build_global(conn, cfg, AS_OF, screen.prepare(conn, cfg, AS_OF))


def by_domain(fp) -> dict[str, list[str]]:
    return {d["domain"]: d["fact_ids"] for d in fp.sections["domains"]}


def text_of(fp, ids) -> list[str]:
    return [fp.fact(i).text for i in ids]


def read_for(view: dict, domain: str) -> dict:
    return next(r for r in view["domain_reads"] if r["domain"] == domain)


def test_facts_are_grouped_into_seven_domains(fp, cfg):
    assert domains.KEYS == tuple(ALL) and [d["domain"] for d in fp.sections["domains"]] == ALL
    assert [d["label"] for d in fp.sections["domains"]] == ["財經", "政治", "天災與氣候", "疫情", "輿論", "流行", "科學與技術"]
    by = by_domain(fp)
    assert all(by[k] for k in ALL)                       # 合成資料裡七類都有事實
    t = {k: text_of(fp, v) for k, v in by.items()}

    def has(domain: str, start: str) -> bool:
        return any(x.startswith(start) for x in t[domain])

    # 財經：利率與股市、台股大盤、國發會景氣、財經的新聞主題與因子
    assert has("finance", "[FinMind US10Y]") and has("finance", "[台股]") and has("finance", "[國發會]")
    assert has("finance", "[FinMind US10Y2Y] 美債10年減2年利差") and has("finance", "[紐約聯準銀行 EFFR]")
    assert has("finance", "[美國勞工統計局 US_CPI]") and has("finance", "[聯準會理事會 USD_BROAD]")
    assert has("finance", "[GDELT] 主題「AI 晶片與資料中心需求」") and has("finance", "[因子 nasdaq]")
    # 政治：地緣風險、政策不確定性指數、政治與衝突的新聞主題、中央社的關稅標題
    assert has("politics", "[GPR]") and has("politics", "[policyuncertainty.com US_EPU]")
    assert has("politics", "[policyuncertainty.com GLOBAL_EPU]") and has("politics", "[policyuncertainty.com EMV_NATSEC]")
    assert has("politics", "[GDELT] 主題「戰爭與武裝衝突」") and has("politics", "[GDELT] 主題「台海情勢」")
    assert has("politics", "[因子 gprd]") and has("politics", "[因子 trade_policy]")
    assert any("美國宣布新一輪關稅措施" in x for x in t["politics"])
    # 天災與氣候、疫情、輿論、流行、科學
    assert has("climate", "[NOAA] 聖嬰指數") and has("climate", "[GDELT] 主題「天災與極端天氣」") and has("climate", "[因子 oni]")
    assert has("epidemic", "[policyuncertainty.com EMV_INFECT]") and has("epidemic", "[GDELT] 主題「疫情與公共衛生」")
    assert has("epidemic", "[因子 infect]")
    # 輿論：2026-12-21 起沒有消費者信心指數了（原本經 FRED 取；密西根大學自己的檔案，使用條款沒有寫清楚個人能不能用）
    assert has("opinion", "[PTT 股票板] 2026-12-07") and has("opinion", "[GDELT] 主題「抗議")
    assert not any("消費者信心" in x for x in t["opinion"])
    assert t["trends"] == [x for x in t["trends"] if "消費與流行" in x] and len(t["trends"]) == 1
    assert has("science", "[GDELT] 主題「科學與技術突破」")
    # 只提到股票、沒有關鍵詞的中央社標題算財經；逐檔的重大訊息與 PTT 逐檔篇數不在任何一類（那是個股新聞輿論用的）
    assert any("台積電擴充先進製程產能" in x for x in t["finance"])
    listed = {i for ids in by.values() for i in ids}
    assert not any(fp.fact(i).cat == "announcement" for i in listed)
    assert not any(fp.fact(i).text.startswith("[PTT 股票板] 2330") for i in listed)
    # 沒有重複；每一筆都是第一次呼叫就給 AI 的事實
    assert all(len(v) == len(set(v)) for v in by.values())
    sent = {f["id"] for f in fp.prompt_global()["facts"]}
    assert listed <= sent
    assert [(d["domain"], d["fact_ids"]) for d in fp.prompt_global()["domains"]] == [(k, by[k]) for k in ALL]


def test_the_prompt_asks_for_every_domain(fp):
    prompt = fp.prompt_global()
    schema = global_schema([f["factor"] for f in prompt["factors"]], [i["industry"] for i in prompt["industries"]],
                           None, [d["domain"] for d in prompt["domains"]])
    item = schema["properties"]["domain_reads"]["items"]
    assert item["properties"]["domain"]["enum"] == ALL and item["properties"]["read"]["enum"] == list(domains.READS)
    assert set(item["required"]) == {"domain", "read", "observation", "path", "direction", "confidence", "industries",
                                     "factors", "fact_ids"}
    assert "domain_reads" in schema["required"] and list(schema["properties"])[:3] == ["headline", "global_summary", "domain_reads"]
    assert "domain_reads" not in global_schema(["nasdaq"], ["半導體業"])["properties"]     # 舊的呼叫方式：不問
    for words in ("14. domain_reads", "一類都不能少", "不可以選 no_data", "不要為了每一類都有影響而勉強找關聯",
                  "沒有進篩選分數"):
        assert words in SYSTEM_GLOBAL
    # 第二次呼叫看得到第一次寫的各面向判讀，它引用的事實也一起帶過去
    view = global_output_for(prompt)
    second = fp.prompt_stocks(view)
    assert second[factpack.GLOBAL_VIEW_KEY]["domain_reads"] == view["domain_reads"]
    cited = {i for r in view["domain_reads"] for i in r["fact_ids"]}
    assert cited and cited <= {f["id"] for f in second["facts"]}


def test_a_complete_table_passes_and_gaps_are_errors(fp):
    by = by_domain(fp)
    view = global_output_for(fp.prompt_global())
    v = validate(view, fp)
    assert v.ok, v.errors
    assert not any("各面向判讀" in w for w in v.warnings)
    assert [r["read"] for r in view["domain_reads"]] == ["impact"] + ["no_clear_impact"] * 6

    def errors(change) -> list[str]:
        bad = copy.deepcopy(view)
        change(bad)
        return [e for e in validate(bad, fp).errors if "面向" in e]

    # 少一類、整張表沒寫、重複、不是清單裡的面向
    assert errors(lambda o: o["domain_reads"].pop()) == ["各面向判讀少了：科學與技術"]
    assert errors(lambda o: o.pop("domain_reads")) == [
        "沒有寫各面向的判讀（財經、政治、天災與氣候、疫情、輿論、流行、科學與技術 各一筆）"]
    assert errors(lambda o: o["domain_reads"].append(dict(o["domain_reads"][1]))) == ["各面向判讀「政治」：重複出現"]
    assert errors(lambda o: o["domain_reads"][1].update(domain="sports")) == [
        "各面向判讀「sports」：不是清單裡的面向", "各面向判讀少了：政治"]
    # 有事實卻說沒有資料：不可以（這就是「只看財經」會走的捷徑）
    assert errors(lambda o: read_for(o, "politics").update(read="no_data", fact_ids=[])) == [
        f"各面向判讀「政治」：這一類列了 {len(by['politics'])} 筆事實，不能寫「沒有資料」"]
    # 引用的不是這一類的事實；沒有引用
    other = by["finance"][0]
    assert errors(lambda o: read_for(o, "climate").update(fact_ids=[other])) == [
        f"各面向判讀「天災與氣候」：沒有引用任何列給這一類的事實（這一類有 {len(by['climate'])} 筆）"]
    assert errors(lambda o: read_for(o, "climate").update(fact_ids=[])) == ["各面向判讀「天災與氣候」：沒有引用任何事實編號"]
    assert errors(lambda o: read_for(o, "climate").update(fact_ids=["Z99"])) == [
        "各面向判讀「天災與氣候」：引用了不存在的事實編號 ['Z99']",
        f"各面向判讀「天災與氣候」：沒有引用任何列給這一類的事實（這一類有 {len(by['climate'])} 筆）"]
    # 沒寫看到什麼、沒寫怎麼傳到台股、方向與信心不對、產業與因子不在清單裡
    assert errors(lambda o: read_for(o, "epidemic").update(observation=" ", path="")) == [
        "各面向判讀「疫情」：沒有寫這一類看到什麼", "各面向判讀「疫情」：沒有寫怎麼傳到台股（沒有明確影響時要寫為什麼沒有）"]
    assert errors(lambda o: read_for(o, "opinion").update(read="maybe")) == [
        "各面向判讀「輿論」：判讀必須是 impact、no_clear_impact、no_data 其中之一，收到 'maybe'"]
    assert errors(lambda o: read_for(o, "opinion").update(direction="up", confidence=1.5)) == [
        "各面向判讀「輿論」：方向必須是 positive、negative、mixed、none 其中之一，收到 'up'", "各面向判讀「輿論」：信心不在 0–1：1.5"]
    assert errors(lambda o: read_for(o, "science").update(industries=["不存在的產業"], factors=["nope"])) == [
        "各面向判讀「科學與技術」：不在產業清單裡的產業 ['不存在的產業']", "各面向判讀「科學與技術」：不在因子清單裡的因子 ['nope']"]
    # 另外引用了別類的事實：只警示
    mixed = copy.deepcopy(view)
    read_for(mixed, "climate")["fact_ids"].append(other)
    vm = validate(mixed, fp)
    assert vm.ok and f"各面向判讀「天災與氣候」：另外引用了不屬於這一類的事實 ['{other}']" in vm.warnings


def test_a_domain_without_facts_must_say_no_data(conn, cfg):
    populate(conn, cfg)
    conn.execute("DELETE FROM series_obs WHERE source='gdelt' AND series_id LIKE 'consumer_trends:%'")   # 「流行」唯一的來源
    conn.commit()
    fp = factpack.build_global(conn, cfg, AS_OF, None)
    assert by_domain(fp)["trends"] == []
    view = global_output_for(fp.prompt_global())
    assert read_for(view, "trends")["read"] == "no_data" and validate(view, fp).ok
    read_for(view, "trends").update(read="no_clear_impact", observation="沒什麼", path="沒什麼")
    assert "各面向判讀「流行」：這一類沒有列任何事實，只能寫「沒有資料」，收到「沒有明確影響」" in validate(view, fp).errors
    # 2026-12-13 之前存的事實包沒有面向清單：不檢查
    fp.sections.pop("domains")
    view.pop("domain_reads")
    assert not any("面向" in e for e in validate(view, fp).errors)


def test_reads_that_never_reach_the_score_are_flagged(fp, cfg):
    prompt = fp.prompt_global()
    industries = [i["industry"] for i in prompt["industries"]]
    view = global_output_for(prompt)
    tilted = view["industry_tilts"][0]["industry"]
    other = next(i for i in industries if i != tilted)
    # 政治：判讀有明確影響，但提到的產業不在產業傾向、提到的因子是「看不出方向」→ 沒有進篩選分數
    read_for(view, "politics").update(read="impact", direction="negative", confidence=0.7, industries=[other],
                                      factors=["gprd"], observation="測試：衝突升溫", path="測試：風險趨避")
    # 疫情：沒有明確影響，什麼都沒列
    assert domains.reached(read_for(view, "finance"), view) == [
        {"kind": "industry", "name": tilted, "stance": "favor", "confidence": 0.5},
        {"kind": "factor", "name": "nasdaq", "direction": "up", "confidence": 0.8}]
    assert domains.reached(read_for(view, "politics"), view) == []
    v = validate(view, fp)
    assert v.ok, v.errors
    flagged = [w for w in v.warnings if w.startswith("各面向判讀")]
    assert flagged == ["各面向判讀「政治」：判讀是有明確影響，但它列的產業與因子沒有出現在產業傾向或因子展望裡"
                       "（這一類的判讀沒有進篩選分數），請看這一筆寫的原因"]

    md = render(cfg, fp, view, result(view), v, dry_run=False, error="第二步（逐檔評估）失敗：測試")
    dom = md.split("## 各面向的判讀")[1].split("## 本週主要變化")[0]
    rows = {line.split("**")[1]: line for line in dom.splitlines() if line.startswith("| **")}
    assert list(rows) == ["財經", "政治", "天災與氣候", "疫情", "輿論", "流行", "科學與技術"]
    assert "有明確影響 2 類（其中 1 類進了篩選分數）、沒有明確影響 5 類、沒有資料 0 類" in dom
    assert "| 有明確影響（不利，信心 0.70） | 測試：衝突升溫 | 測試：風險趨避 | **沒有**：這一類的判讀沒有進篩選分數 |" in rows["政治"]
    assert f"產業傾向：{tilted}（看好）；因子展望：那斯達克（高於過去平均）" in rows["財經"]
    n = len(by_domain(fp)["epidemic"])
    assert rows["疫情"].startswith(f"| **疫情**（{n} 筆事實） | 沒有明確影響（信心 0.30） |") and "(#fact-" in rows["疫情"]
    assert "「進篩選分數的地方」不是 AI 寫的，是程式比對的" in dom
    # 政治那一類的因子後來有了方向：就算進了分數
    next(f for f in view["factor_outlook"] if f["factor"] == "gprd").update(direction="up", confidence=0.4,
                                                                           fact_ids=[next(f["fact_id"] for f in prompt["factors"]
                                                                                          if f["factor"] == "gprd")])
    assert not [w for w in validate(view, fp).warnings if w.startswith("各面向判讀")]


def test_report_without_the_table_and_bad_settings(fp, cfg):
    view = global_output_for(fp.prompt_global())
    view.pop("domain_reads")
    md = render(cfg, fp, view, result(view), None, dry_run=False, error="第二步失敗")
    assert "## 各面向的判讀" not in md and "## 全球情勢" in md          # 沒有這張表（改版前的輸出）：整段不出現
    # AI 漏了一類：表格照樣七列，那一列寫明沒有寫
    view = global_output_for(fp.prompt_global())
    view["domain_reads"] = [r for r in view["domain_reads"] if r["domain"] != "trends"]
    md = render(cfg, fp, view, result(view), None, dry_run=False, error="第二步失敗")
    assert f"| **流行**（{len(by_domain(fp)['trends'])} 筆事實） | （AI 沒有寫這一類） |" in md
    # 設定檔的面向寫錯：啟動時就講清楚
    for name, text in (("themes", "themes:\n  - {key: x, label: X, query: 'x', domain: sports}\n"),
                       ("exposure", "factors:\n  bad: {label: x, source: gpr, series: X, transform: diff, agg: last, domain: sports}\n"),
                       ("settings", "macro_series:\n  - {id: X, source: epu, dataset: us_daily, label: x, unit: '', "
                                    "transform: diff, freq: daily, domain: sports}\n"),
                       ("settings", "news: {cna_term_domains: {sports: ['棒球']}}\n")):
        (cfg.config_dir / "themes.local.yaml").unlink(missing_ok=True)
        (cfg.config_dir / "exposure.local.yaml").unlink(missing_ok=True)
        (cfg.config_dir / "settings.local.yaml").unlink(missing_ok=True)
        with pytest.raises(ConfigError) as e:
            with_local(cfg, name, text)
        assert "sports" in str(e.value) and ("domain" in str(e.value) or "面向" in str(e.value))
    # 出廠設定：非財經的主題、指數、因子都標了面向
    assert {t.key: t.domain for t in cfg.themes if t.domain != "finance"} == {
        "export_controls": "politics", "taiwan_strait": "politics", "us_tariffs": "politics", "tw_market_media": "opinion",
        "war_conflict": "politics", "world_politics": "politics", "us_politics": "politics", "sanctions": "politics",
        "disasters": "climate", "climate_energy": "climate", "epidemic": "epidemic", "social_unrest": "opinion",
        "consumer_trends": "trends", "science_tech": "science"}
    assert {k: f.domain for k, f in cfg.factors.items() if f.domain != "finance"} == {
        "epu": "politics", "gprd": "politics", "oni": "climate", "global_epu": "politics", "trade_policy": "politics",
        "elections": "politics", "infect": "epidemic"}
    terms = domains.term_domains(cfg.settings)
    assert set(terms) <= set(cfg.settings["news"]["cna_terms"])           # 每個標了面向的關鍵詞都真的在關鍵詞清單裡
    assert (terms["關稅"], terms["地震"], terms["疫情"], terms["抗議"], terms["熱賣"], terms["量子"]) == (
        "politics", "climate", "epidemic", "opinion", "trends", "science")
    assert "半導體" not in terms                                           # 沒列到的算財經
