"""AI 呼叫的參數（一份週報呼叫兩次）、回應解析（含伺服器端備援、拒答、截斷）與輸出檢查。全部使用假物件，不連網。"""

import copy
import json
import threading
from dataclasses import replace
from types import SimpleNamespace as NS

import pytest

from twanalyst import holdings as hold
from twanalyst.factpack import Fact, FactPack
from twanalyst.synthesize import (SYSTEM_GLOBAL, SYSTEM_STOCKS, Spent, SynthesisError, SynthesisRefused, SynthesisResult,
                                  add_spent, combine, global_schema, parse_message, spent_note, stocks_schema,
                                  synthesize_global, synthesize_stocks)
from twanalyst.validate import validate

CANDIDATES = ["1101", "1102", "1103"]
ALL = CANDIDATES + ["2330", "0050"]


def fake_pack(**sections) -> FactPack:
    """三檔候選（要推薦兩檔）、一檔持股（2330）、一檔固定追蹤（0050）。"""
    facts = [Fact("M1", "macro", "[FinMind US10Y] 美國10年期公債殖利率：4.12%（2026-12-05）；1週 +0.08 百分點"),
             Fact("N1", "news", "[GDELT] 主題「台海情勢」：為前 83 天平均的 1.80 倍"),
             Fact("F1", "factor", "[因子 nasdaq] 那斯達克週報酬：最近一週 +1.20%"),
             Fact("F2", "factor", "[因子 us10y] 美國10年期殖利率週變化：最近一週 +0.08"),
             Fact("I1", "industry_stat", "[產業] 半導體業：篩選名單內 5 檔"),
             Fact("S1", "target", "[價格] 候選甲(1101) 還原報酬 4週 -5.0%", "1101", "stock"),
             Fact("S2", "target", "[價格] 候選乙(1102) 還原報酬 4週 +2.0%", "1102", "stock"),
             Fact("S3", "target", "[價格] 候選丙(1103) 還原報酬 4週 +9.0%", "1103", "stock"),
             Fact("S4", "target", "[價格] 台積電(2330) 還原報酬 4週 +3.0%", "2330", "stock"),
             Fact("S5", "target", "[價格] 元大台灣50(0050) 還原報酬 4週 +1.0%", "0050", "stock"),
             Fact("Q1", "holding", "[持股] 台積電(2330)：持有 1,000 股，每股成本 900.00，未實現損益 +100,000 元（+11.1%）",
                  "2330", "stock"),
             Fact("L1", "level", "[參考價位] 台積電(2330) 現價 1,000.00。可以選的價位代號：ma60、low_12w、cost", "2330", "stock"),
             Fact("X1", "exposure", "[曝險假設] … → 支持", "2330", "stock")]
    targets = [{"code": c, "name": n, "role": "candidate", "base_rate": 0.55}
               for c, n in zip(CANDIDATES, ("候選甲", "候選乙", "候選丙"))]
    targets += [{"code": "2330", "name": "台積電", "role": "holding", "base_rate": 0.55,
                 "levels": {"ma60": 950.0, "low_12w": 900.0, "cost": 900.0}},
                {"code": "0050", "name": "元大台灣50", "role": "watch", "base_rate": None}]
    base = {"factors": [{"key": "nasdaq", "label": "那斯達克週報酬", "id": "F1"},
                        {"key": "us10y", "label": "美國10年期殖利率週變化", "id": "F2"}],
            "industries": [{"industry": "半導體業", "n": 5, "tiltable": True, "id": "I1"},
                           {"industry": "水泥工業", "n": 2, "tiltable": False}],
            "picks_wanted": 2}
    return FactPack(as_of="2026-12-09", generated_at="t", horizon_weeks=4, benchmark="0050", facts=facts,
                    targets=targets, sections=base | sections, source_status=[], warnings=[])


def tgt(code, p, fid):
    return {"code": code, "prob_up_4w": p, "thesis": "測試論點",
            "global_link": {"direction": "negative", "point": "美債殖利率上升壓抑評價", "fact_ids": ["M1"]},
            "attention_read": {"point": "這次沒有關注度資料", "fact_ids": []},
            "evidence": [{"point": "殖利率上升 0.08 百分點", "fact_ids": ["M1"]}],
            "counter_evidence": [{"point": "近 4 週表現", "fact_ids": [fid]}],
            "invalidation": "殖利率回落", "watch_next": ["CPI"]}


def global_part() -> dict:
    return {"headline": "h", "global_summary": "g（M1）",
            "top_changes": [{"title": "t", "detail": "d", "taiwan_impact": "i", "fact_ids": ["M1", "N1"]}],
            "scenarios": [{"name": "base", "probability": 0.5, "description": "", "triggers": [], "fact_ids": ["M1"]},
                          {"name": "bull", "probability": 0.25, "description": "", "triggers": [], "fact_ids": ["N1"]},
                          {"name": "bear", "probability": 0.25, "description": "", "triggers": [], "fact_ids": ["N1"]}],
            "transmission": [{"driver": "美債", "channel": "評價", "affected_industries": ["半導體業"],
                              "direction": "negative", "confidence": "medium", "fact_ids": ["M1"]}],
            "factor_outlook": [{"factor": "nasdaq", "direction": "up", "confidence": 0.6, "reason": "r", "fact_ids": ["F1"]},
                               {"factor": "us10y", "direction": "flat", "confidence": 0.2, "reason": "r", "fact_ids": []}],
            "industry_tilts": [{"industry": "半導體業", "stance": "favor", "confidence": 0.5, "reason": "r",
                                "fact_ids": ["I1"]}],
            "data_gaps": []}


def good_output() -> dict:
    return global_part() | {
        "picks": ["1102", "1101"],
        "passed": [{"code": "1103", "prob_up_4w": 0.45, "reason": "近期漲多"}],
        "targets": [tgt("1102", 0.6, "S2"), tgt("1101", 0.56, "S1"), tgt("2330", 0.5, "S4"), tgt("0050", 0.5, "S5")],
        "holdings": [{"code": "2330", "action": "續抱", "add_level": "ma60", "trim_level": "low_12w",
                      "rationale": "未實現損益 +11.1%，續抱", "fact_ids": ["Q1", "L1"]}],
        "portfolio_note": "只有一檔", "sensitivity_notes": "", "data_gaps": []}


def text_block(t):
    return NS(type="text", text=t)


def msg(content, stop="end_turn", model="m-primary", iterations=None, usage=(100, 50), stop_details=None):
    return NS(content=content, stop_reason=stop, model=model, stop_details=stop_details,
              usage=NS(input_tokens=usage[0], output_tokens=usage[1], iterations=iterations))


# ---------- 解析 ----------

def test_parse_plain_message_and_cost():
    r = parse_message(msg([text_block(json.dumps({"a": 1}))]), "m-primary", {"input": 4.0, "output": 20.0})
    assert r.output == {"a": 1} and not r.fallback_ran
    assert (r.input_tokens, r.output_tokens) == (100, 50)
    assert r.cost_usd == pytest.approx((100 * 4 + 50 * 20) / 1e6)


def test_parse_takes_text_after_last_fallback_block():
    content = [text_block('{"partial": tr'),
               NS(type="fallback", from_=NS(model="m-primary"), to=NS(model="m-fallback")),
               text_block(json.dumps({"ok": True}))]
    its = [NS(type="message", input_tokens=10, output_tokens=5), NS(type="fallback_message", input_tokens=12, output_tokens=40)]
    r = parse_message(msg(content, model="m-fallback", iterations=its), "m-primary", {"input": None, "output": None})
    assert r.output == {"ok": True} and r.fallback_ran and r.served_model == "m-fallback"
    assert (r.input_tokens, r.output_tokens) == (22, 45) and r.cost_usd is None


def test_parse_joins_the_text_when_the_fallback_continues_mid_output():
    # 串流途中被拒：備援模型「接著」被拒之前的文字往下寫，兩段接起來才是完整的 JSON
    content = [text_block('{"a": 1, "b"'), NS(type="fallback", from_=NS(model="m-primary"), to=NS(model="m-fallback")),
               text_block(': 2}')]
    its = [NS(type="message", input_tokens=10, output_tokens=5), NS(type="fallback_message", input_tokens=12, output_tokens=4)]
    r = parse_message(msg(content, model="m-fallback", iterations=its), "m-primary")
    assert r.output == {"a": 1, "b": 2} and r.fallback_ran


def test_parse_refusal_and_truncation():
    with pytest.raises(SynthesisRefused) as e:
        parse_message(msg([], stop="refusal", stop_details=NS(category="general_harms", explanation="x")), "m")
    assert e.value.category == "general_harms"
    with pytest.raises(SynthesisError, match="max_tokens"):
        parse_message(msg([text_block('{"a":')], stop="max_tokens"), "m")
    with pytest.raises(SynthesisError, match="JSON"):
        parse_message(msg([text_block("not json")]), "m")


def test_failed_calls_carry_what_they_cost():
    # 截斷、拒答、不是 JSON 都照樣計費：錯誤裡帶著用量，報告與資料庫才記得到（2026-12-12 之前不記帳）
    price = {"input": 8.0, "output": 40.0}
    with pytest.raises(SynthesisError, match="effort 調低") as e:
        parse_message(msg([text_block('{"a":')], stop="max_tokens", usage=(60000, 128000), model="m-fable"), "m", price)
    s = e.value.spent
    assert (s.input_tokens, s.output_tokens, s.served_model) == (60000, 128000, "m-fable")
    assert s.cost_usd == pytest.approx((60000 * 8 + 128000 * 40) / 1e6)
    assert spent_note(e.value) == f"（這一步已用掉輸入 60,000、輸出 128,000 tokens，估計 US${s.cost_usd:.2f}，照樣計費）"
    with pytest.raises(SynthesisRefused) as e:
        parse_message(msg([], stop="refusal", usage=(500, 0), stop_details=NS(category="cyber", explanation="x")), "m", price)
    assert e.value.spent.input_tokens == 500
    with pytest.raises(SynthesisError) as e:
        parse_message(msg([text_block("not json")], usage=(7, 3)), "m")
    assert (e.value.spent.input_tokens, e.value.spent.output_tokens, e.value.spent.cost_usd) == (7, 3, None)
    assert spent_note(SynthesisError("連線失敗")) == ""   # 不知道用了多少（連線錯誤、逾時）時不寫
    # 加進成功那部分的總數；有一筆算不出費用就不給總費用
    ok = SynthesisResult(output={}, model="m", served_model="m", fallback_ran=False, input_tokens=10, output_tokens=5,
                         cost_usd=0.01, stop_reason="end_turn")
    total = add_spent(ok, [Spent(100, 50, 0.2, "m")])
    assert (total.input_tokens, total.output_tokens) == (110, 55) and total.cost_usd == pytest.approx(0.21)
    assert add_spent(ok, [Spent(1, 1, None, "m")]).cost_usd is None and add_spent(ok, []) is ok


# ---------- 呼叫參數 ----------

class FakeStream:
    def __init__(self, m):
        self.m = m

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def get_final_message(self):
        return self.m


class FakeClient:
    def __init__(self, m):
        self.kwargs = None
        self.beta = NS(messages=NS(stream=self._stream))
        self.m = m

    def _stream(self, **kwargs):
        self.kwargs = kwargs
        return FakeStream(self.m)


def test_request_shape_of_both_calls(cfg, monkeypatch):
    monkeypatch.setenv("TWANALYST_MODEL", "test-model-id")
    client = FakeClient(msg([text_block(json.dumps({"headline": "h"}))]))

    # 第一次：全球情勢。可以表態的因子與產業來自事實包，寫進 schema 的 enum
    prompt = {"factors": [{"factor": "nasdaq", "label": "那斯達克週報酬", "fact_id": "F1"}],
              "industries": [{"industry": "半導體業", "stocks_in_screen": 5, "fact_id": "I1"}], "facts": []}
    r = synthesize_global(prompt, cfg, client=client)
    k = client.kwargs
    assert k["model"] == "test-model-id" and k["max_tokens"] == 64000 and k["system"] == SYSTEM_GLOBAL
    assert k["betas"] == ["server-side-fallback-2026-07-01"] and k["fallbacks"] == "default"
    assert k["output_config"]["effort"] == "high" and k["output_config"]["format"]["type"] == "json_schema"
    content = k["messages"][0]["content"]
    assert "<factpack>" in content and "只有全球與大盤" in content and k["messages"][-1]["role"] == "user"
    props = k["output_config"]["format"]["schema"]["properties"]
    assert props["factor_outlook"]["items"]["properties"]["factor"]["enum"] == ["nasdaq"]
    assert props["industry_tilts"]["items"]["properties"]["industry"]["enum"] == ["半導體業"]
    # 傳導路徑的受影響產業：定義裡是一段文字（用頓號隔開），收到後拆回清單，名稱由程式檢查
    assert props["transmission"]["items"]["properties"]["affected_industries"]["type"] == "string"
    assert "targets" not in props and "picks" not in props
    assert r.output["headline"] == "h"

    # 第二次：逐檔評估。候選、持股、固定追蹤的代號各自限制在自己的欄位
    prompt = {"candidates": ["1101", "1102"], "holdings": ["2330"], "watch": ["0050"], "picks_wanted": 1, "facts": []}
    synthesize_stocks(prompt, cfg, client=client)
    k = client.kwargs
    assert k["system"] == SYSTEM_STOCKS and "逐檔評估" in k["messages"][0]["content"]
    props = k["output_config"]["format"]["schema"]["properties"]
    assert props["picks"]["items"]["enum"] == ["1101", "1102"]
    assert props["passed"]["items"]["properties"]["code"]["enum"] == ["1101", "1102"]
    assert props["targets"]["items"]["properties"]["code"]["enum"] == ["1101", "1102", "2330", "0050"]
    h = props["holdings"]["items"]["properties"]
    assert h["code"]["enum"] == ["2330"] and h["action"]["enum"] == list(hold.ACTIONS)
    assert h["add_level"]["enum"] == [*hold.LEVELS, hold.NONE] == h["trim_level"]["enum"]
    assert "scenarios" not in props and "factor_outlook" not in props


def test_schema_leaves_out_what_this_report_does_not_have():
    # 沒有候選（篩選沒做成）、沒有持股：不要求 picks、passed、holdings
    props = stocks_schema([], [], ["0050"])["properties"]
    assert set(props) == {"targets", "sensitivity_notes", "data_gaps"}
    assert props["targets"]["items"]["properties"]["code"]["enum"] == ["0050"]
    assert {"holdings", "portfolio_note"} <= set(stocks_schema([], ["2330"], [])["properties"])
    # 沒有因子與產業清單（篩選名單還沒有資料）：不要求這兩張表；空的清單不能寫成 enum
    props = global_schema([], [])["properties"]
    assert "factor_outlook" not in props and "industry_tilts" not in props
    assert props["transmission"]["items"]["properties"]["affected_industries"]["type"] == "string"


def _enum_values(node) -> int:
    """定義裡所有 enum 的值加起來有幾個。"""
    if isinstance(node, dict):
        return len(node.get("enum") or []) + sum(_enum_values(v) for v in node.values())
    if isinstance(node, list):
        return sum(_enum_values(v) for v in node)
    return 0


def test_schema_stays_within_the_size_the_api_accepts_and_has_leaner_levels():
    """2026-12-13：加了「各面向的判讀」之後，第一次呼叫的定義被 API 整個拒絕（HTTP 400，compiled grammar is too large），
    那份週報沒有產生出來。當天實測的規則：欄位數＋陣列數 ≤ 63 才收（synthesize.SCHEMA_BUDGET，說明在 GLOBAL_LEVELS 上面）。
    之後改定義（加欄位、加表）超過這個數，這個測試會先擋下來。"""
    from twanalyst.synthesize import SCHEMA_BUDGET, schema_size

    factors = [f"factor{i}" for i in range(18)]
    industries = [f"產業{i}" for i in range(23)]
    news = [str(1101 + i) for i in range(65)]
    doms = ["finance", "politics", "climate", "epidemic", "opinion", "trends", "science"]
    assert SCHEMA_BUDGET == 63
    # 算法本身：物件的欄位數＋陣列數
    assert schema_size({"type": "object", "properties": {"a": {"type": "string"}, "b": {"type": "array", "items": {
        "type": "object", "properties": {"c": {"type": "number"}}}}}}) == 2 + 1 + 1

    full = global_schema(factors, industries, news, doms)
    p = full["properties"]
    assert schema_size(full) == 63 <= SCHEMA_BUDGET                 # 12-13 實測收下的那一份
    assert schema_size(global_schema(factors, industries, news * 3, doms)) == 63   # 新聞多的那一週也一樣大
    # 各面向判讀的 9 個欄位都在；直接決定分數與歸類的三個名稱寫成 enum
    reads = p["domain_reads"]["items"]["properties"]
    assert list(reads) == ["domain", "read", "observation", "path", "direction", "confidence", "industries", "factors", "fact_ids"]
    assert reads["domain"]["enum"] == doms
    assert p["factor_outlook"]["items"]["properties"]["factor"]["enum"] == factors
    assert p["industry_tilts"]["items"]["properties"]["industry"]["enum"] == industries
    # 內容只是一串名稱或條列的欄位：定義裡是文字（省大小），收到後由 normalize_output 拆回清單
    for field in (reads["industries"], reads["factors"], p["transmission"]["items"]["properties"]["affected_industries"]):
        assert field["type"] == "string" and "頓號" in field["description"] and "一字不差" in field["description"]
    for field in (p["scenarios"]["items"]["properties"]["triggers"], p["data_gaps"]):
        assert field["type"] == "string" and "一項一行" in field["description"]
    assert reads["fact_ids"]["type"] == "array" and p["top_changes"]["items"]["properties"]["fact_ids"]["type"] == "array"

    # 更精簡的一級：事實編號也寫成文字、名稱清單不寫 enum；內容一樣完整（各面向判讀還在）
    lean = global_schema(factors, industries, news, doms, level=1)
    q = lean["properties"]
    assert schema_size(lean) == 56 and set(q) == set(p)
    assert list(q["domain_reads"]["items"]["properties"]) == list(reads)
    for field in (q["factor_outlook"]["items"]["properties"]["factor"], q["industry_tilts"]["items"]["properties"]["industry"],
                  q["domain_reads"]["items"]["properties"]["domain"]):
        assert "enum" not in field and field["type"] == "string" and "一字不差" in field["description"]
    for name in ("domain_reads", "top_changes", "scenarios", "transmission", "factor_outlook", "industry_tilts", "stock_news"):
        ids = q[name]["items"]["properties"]["fact_ids"]
        assert ids["type"] == "string" and "頓號" in ids["description"]
    assert _enum_values(lean) < _enum_values(full)
    # 固定的小選項都還在
    assert q["domain_reads"]["items"]["properties"]["read"]["enum"] == ["impact", "no_clear_impact", "no_data"]
    assert q["factor_outlook"]["items"]["properties"]["direction"]["enum"] == ["up", "down", "flat"]

    last = global_schema(factors, industries, news, doms, level=2)
    assert set(last["properties"]) == set(p) - {"domain_reads"} and "domain_reads" not in last["required"]
    assert schema_size(last) == 45

    # 第二次呼叫：20 檔候選、6 檔持股，離上限還遠
    codes = [str(2000 + i) for i in range(20)]
    assert schema_size(stocks_schema(codes, codes[:6], ["0050"])) == 47 <= SCHEMA_BUDGET
    s0 = stocks_schema(CANDIDATES, ["2330"], ["0050"])["properties"]
    s1 = stocks_schema(CANDIDATES, ["2330"], ["0050"], level=1)["properties"]
    assert set(s0) == set(s1)
    for field in (s1["picks"]["items"], s1["passed"]["items"]["properties"]["code"], s1["targets"]["items"]["properties"]["code"],
                  s1["holdings"]["items"]["properties"]["code"]):
        assert "enum" not in field and field["type"] == "string"
    assert s1["holdings"]["items"]["properties"]["action"]["enum"] == list(hold.ACTIONS)


def test_text_lists_are_split_back_into_lists():
    """定義裡寫成文字的清單，收到後拆回清單：後面的檢查、篩選、報告看到的形狀和以前一樣。"""
    from twanalyst.synthesize import normalize_output

    raw = {"headline": "h", "data_gaps": "缺 11 月外銷訂單\n- 預測市場收不到\n\n",
           "domain_reads": [{"domain": "politics", "read": "impact", "industries": "半導體業、航運業", "factors": "us10y, global_epu",
                             "fact_ids": ["M1", "N1"]},
                            {"domain": "trends", "read": "no_data", "industries": "", "factors": "無", "fact_ids": []}],
           "scenarios": [{"name": "base", "probability": 0.5, "triggers": "美債殖利率跌破 4%\n• 外資連續買超", "fact_ids": "M1、N1"}],
           "transmission": [{"driver": "d", "affected_industries": "半導體業；電腦及週邊設備業", "fact_ids": "（M1）"}],
           "factor_outlook": [{"factor": "nasdaq", "fact_ids": ""}], "industry_tilts": [], "stock_news": []}
    out = normalize_output(raw)
    assert out["data_gaps"] == ["缺 11 月外銷訂單", "預測市場收不到"]
    assert out["domain_reads"][0]["industries"] == ["半導體業", "航運業"] and out["domain_reads"][0]["factors"] == ["us10y", "global_epu"]
    assert out["domain_reads"][1]["industries"] == [] and out["domain_reads"][1]["factors"] == []
    assert out["domain_reads"][0]["fact_ids"] == ["M1", "N1"]                      # 本來就是清單：不動
    assert out["scenarios"][0]["triggers"] == ["美債殖利率跌破 4%", "外資連續買超"] and out["scenarios"][0]["fact_ids"] == ["M1", "N1"]
    assert out["transmission"][0]["affected_industries"] == ["半導體業", "電腦及週邊設備業"]
    assert out["transmission"][0]["fact_ids"] == ["M1"] and out["factor_outlook"][0]["fact_ids"] == []
    assert out["industry_tilts"] == [] and out["headline"] == "h" and raw["data_gaps"].startswith("缺")   # 不改到原本的
    # 舊格式（全部是清單）進來：一模一樣出去
    old = global_part()
    assert normalize_output(old) == old


class FlakyClient(FakeClient):
    """前幾次呼叫丟出指定的例外，之後正常回應；記下每一次送出的參數。"""

    def __init__(self, m, errors):
        super().__init__(m)
        self.errors = list(errors)
        self.calls = []

    def _stream(self, **kwargs):
        self.calls.append(kwargs)
        if self.errors:
            raise self.errors.pop(0)
        return FakeStream(self.m)


def test_falls_back_to_a_leaner_schema_when_the_api_says_the_grammar_is_too_large(cfg, monkeypatch, capsys):
    import anthropic
    httpx = pytest.importorskip("httpx2")
    monkeypatch.setenv("TWANALYST_MODEL", "test-model-id")
    req = httpx.Request("POST", "https://api.anthropic.com/v1/messages")

    def too_large():
        # 2026-12-13 實際收到的訊息
        return anthropic.BadRequestError(
            "400 The compiled grammar is too large, which would cause performance issues. Simplify your tool schemas or "
            "reduce the number of strict tools. (request_id: req_x, path: /v1/messages, type: invalid_request_error)",
            response=httpx.Response(400, request=req), body=None)

    prompt = {"factors": [{"factor": "nasdaq", "label": "那斯達克週報酬", "fact_id": "F1"}],
              "industries": [{"industry": "半導體業", "stocks_in_screen": 5, "fact_id": "I1"}],
              "news_stocks": [{"code": "2330", "name": "台積電", "fact_ids": ["H1"]}],
              "domains": [{"domain": "finance", "label": "財經", "fact_ids": ["M1"]}], "facts": []}
    ok = msg([text_block(json.dumps({"headline": "h"}))])

    # 完整的定義被拒絕一次：改送精簡的，成功；結果帶一句給報告的說明
    client = FlakyClient(ok, [too_large()])
    r = synthesize_global(prompt, cfg, client=client)
    assert r.output == {"headline": "h"} and len(client.calls) == 2
    sent = [c["output_config"]["format"]["schema"]["properties"] for c in client.calls]
    assert sent[0]["factor_outlook"]["items"]["properties"]["factor"]["enum"] == ["nasdaq"]
    assert "enum" not in sent[1]["factor_outlook"]["items"]["properties"]["factor"] and "domain_reads" in sent[1]
    assert len(r.notes) == 1 and "API 不收「完整的定義」" in r.notes[0] and "改用「更精簡的定義" in r.notes[0]
    # 定義裡寫成文字的清單，回來時已經拆回清單（這裡的假回應只有 headline，其他欄位不存在就不動）
    lean_reply = msg([text_block(json.dumps({"headline": "h", "data_gaps": "缺甲\n缺乙",
                                             "scenarios": [{"name": "base", "triggers": "指標一\n指標二", "fact_ids": "M1、N1"}]}))])
    got = synthesize_global(prompt, cfg, client=FlakyClient(lean_reply, [too_large()])).output
    assert got["data_gaps"] == ["缺甲", "缺乙"] and got["scenarios"][0]["triggers"] == ["指標一", "指標二"]
    assert got["scenarios"][0]["fact_ids"] == ["M1", "N1"]
    assert "第一次 AI 呼叫（全球情勢）：API 不收「完整的定義」" in capsys.readouterr().out
    assert client.calls[0]["messages"] == client.calls[1]["messages"]   # 內容一樣，只換定義

    # 連精簡的也被拒絕：拿掉「各面向的判讀」再送（最後手段）
    client = FlakyClient(ok, [too_large(), too_large()])
    r = synthesize_global(prompt, cfg, client=client)
    assert len(client.calls) == 3 and "domain_reads" not in client.calls[2]["output_config"]["format"]["schema"]["properties"]
    assert "改用「最精簡的定義（沒有「各面向的判讀」這張表）」才成功" in r.notes[0]

    # 全部被拒絕：這一步失敗，訊息說明試過哪幾份；沒有用量
    with pytest.raises(SynthesisError, match="3 份輸出格式定義都被拒絕") as e:
        synthesize_global(prompt, cfg, client=FlakyClient(ok, [too_large(), too_large(), too_large()]))
    assert e.value.spent is None and "compiled grammar is too large" in str(e.value)

    # 一次就成功：不重送、沒有說明
    client = FlakyClient(ok, [])
    assert synthesize_global(prompt, cfg, client=client).notes == () and len(client.calls) == 1

    # 其他的 400（例如參數寫錯）不是定義太大：不重送
    other = anthropic.BadRequestError("400 max_tokens: must be at most 128000", response=httpx.Response(400, request=req), body=None)
    client = FlakyClient(ok, [other])
    with pytest.raises(SynthesisError, match="must be at most 128000"):
        synthesize_global(prompt, cfg, client=client)
    assert len(client.calls) == 1

    # 第二次呼叫也一樣：代號的 enum 拿掉再送
    client = FlakyClient(ok, [too_large()])
    r = synthesize_stocks({"candidates": ["1101", "1102"], "holdings": ["2330"], "watch": ["0050"], "facts": []}, cfg, client=client)
    codes = [c["output_config"]["format"]["schema"]["properties"]["targets"]["items"]["properties"]["code"] for c in client.calls]
    assert codes[0]["enum"] == ["1101", "1102", "2330", "0050"] and "enum" not in codes[1]
    assert "第二次 AI 呼叫（逐檔評估）：API 不收「完整的定義」" in r.notes[0]

    # 兩次呼叫的說明都留到合併後的結果（週報放進「資料狀態」）
    a = replace(r, notes=("甲",))
    assert combine(a, replace(r, notes=("乙",))).notes == ("甲", "乙") and add_spent(a, [Spent(1, 1, 0.0, "m")]).notes == ("甲",)


def test_requires_model(cfg):
    with pytest.raises(SynthesisError, match="TWANALYST_MODEL"):
        synthesize_global({}, cfg, client=FakeClient(None))
    with pytest.raises(SynthesisError, match="TWANALYST_MODEL"):
        synthesize_stocks({}, cfg, client=FakeClient(None))


class RaisingClient(FakeClient):
    def __init__(self, exc):
        super().__init__(None)
        self.exc = exc

    def _stream(self, **kwargs):
        raise self.exc


class HangingStream(FakeStream):
    """一直不結束的串流（伺服器一直送保持連線的資料、內容卻不來）：close() 之後才停下來。"""

    def __init__(self):
        super().__init__(None)
        self.closed = threading.Event()

    def close(self):
        self.closed.set()

    def get_final_message(self):
        assert self.closed.wait(10), "總時限沒有關掉串流"
        raise RuntimeError("stream closed")  # SDK 在連線被關掉時丟什麼例外沒有文件，任何例外都要當成逾時


def test_each_call_has_a_total_time_limit(cfg, monkeypatch):
    monkeypatch.setenv("TWANALYST_MODEL", "test-model-id")
    cfg.settings["ai_call_timeout_minutes"] = 0.002   # 0.12 秒
    stream = HangingStream()
    client = FakeClient(None)
    client.beta = NS(messages=NS(stream=lambda **k: stream))
    with pytest.raises(SynthesisError, match="分鐘還沒有完成，已中斷") as e:
        synthesize_global({}, cfg, client=client)
    assert stream.closed.is_set() and e.value.spent is None
    # 正常結束的呼叫不受影響（時限的計時器會取消）
    r = synthesize_global({}, cfg, client=FakeClient(msg([text_block(json.dumps({"headline": "h"}))])))
    assert r.output == {"headline": "h"}


def test_wraps_sdk_errors_but_not_bugs(cfg, monkeypatch):
    import anthropic
    httpx = pytest.importorskip("httpx2")  # anthropic SDK 2.x 使用的 HTTP 函式庫
    monkeypatch.setenv("TWANALYST_MODEL", "test-model-id")
    # SDK 找不到憑證時拋出的 TypeError（訊息取自 SDK 原始碼）
    no_auth = TypeError('"Could not resolve authentication method. Expected one of api_key, auth_token, or credentials to be set."')
    with pytest.raises(SynthesisError, match="ant auth login"):
        synthesize_global({}, cfg, client=RaisingClient(no_auth))
    req = httpx.Request("POST", "https://api.anthropic.com/v1/messages")
    with pytest.raises(SynthesisError, match="無法連線"):
        synthesize_stocks({}, cfg, client=RaisingClient(anthropic.APIConnectionError(request=req)))
    with pytest.raises(ValueError):  # 程式錯誤不應被吞掉
        synthesize_global({}, cfg, client=RaisingClient(ValueError("bug")))


def test_schema_objects_all_closed():
    def walk(node):
        if isinstance(node, dict):
            if node.get("type") == "object":
                assert node.get("additionalProperties") is False
                assert set(node["required"]) == set(node["properties"])
            for k in ("minimum", "maximum", "minLength", "maxLength", "minItems", "maxItems"):
                assert k not in node  # 結構化輸出不支援的限制
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)
    walk(global_schema(["nasdaq", "us10y"], ["半導體業"]))
    walk(stocks_schema(CANDIDATES, ["2330"], ["0050"]))
    walk(global_schema([], []))
    walk(stocks_schema([], [], []))


def test_combine_adds_up_both_calls():
    a = SynthesisResult(output={"headline": "h", "data_gaps": ["g1"]}, model="m", served_model="m1", fallback_ran=False,
                        input_tokens=100, output_tokens=10, cost_usd=0.1, stop_reason="end_turn")
    b = SynthesisResult(output={"targets": [], "data_gaps": ["g2"]}, model="m", served_model="m2", fallback_ran=True,
                        input_tokens=200, output_tokens=20, cost_usd=0.2, stop_reason="end_turn")
    c = combine(a, b)
    # 沒有候選、沒有持股時第二次不會輸出 picks、passed、holdings：補成空的，報告才知道這是新格式
    assert c.output == {"headline": "h", "targets": [], "data_gaps": ["g1", "g2"], "picks": [], "passed": [], "holdings": []}
    assert (c.input_tokens, c.output_tokens) == (300, 30) and c.cost_usd == pytest.approx(0.3)
    assert c.fallback_ran and c.served_model == "m1、m2"
    assert combine(a, replace(b, served_model="m1")).served_model == "m1"
    assert combine(a, replace(b, cost_usd=None)).cost_usd is None  # 有一次算不出費用就不給總數
    assert combine(a, None) is a                                   # 第二次沒有成功：只有第一次的結果


def test_prompts_carry_the_rules_each_step_needs():
    for text in (SYSTEM_GLOBAL, SYSTEM_STOCKS):
        assert "只能根據事實包推論" in text and "不要用 Markdown 語法" in text
    assert "factor_outlook" in SYSTEM_GLOBAL and "industry_tilts" in SYSTEM_GLOBAL and "最多 6 個" in SYSTEM_GLOBAL
    assert "picks_wanted" not in SYSTEM_GLOBAL
    assert "剛好 picks_wanted 檔" in SYSTEM_STOCKS and "即使整體看法偏空也要選滿" in SYSTEM_STOCKS
    assert "不可以自己寫出任何價位數字" in SYSTEM_STOCKS and "加碼、續抱、減碼、出場" in SYSTEM_STOCKS
    assert "篩選分數高不等於會漲" in SYSTEM_STOCKS
    # 2026-12-12：寫到這檔自己的敏感度檢驗時，要引用這檔的 K 或 X 事實（不是只引用全球事實）
    assert "fact_ids 也要列出那筆 K 或 X 事實" in SYSTEM_STOCKS


def test_prompts_do_not_teach_english_field_names_as_words():
    # 2026-12-10 的報告裡 AI 寫出「與本次global_view迴避半導體的判斷方向相反」：提示裡不再用這個名稱，並要求用中文
    assert "global_view" not in SYSTEM_STOCKS and "上一步的全球判斷" in SYSTEM_STOCKS
    for text in (SYSTEM_GLOBAL, SYSTEM_STOCKS):
        assert "不要寫出事實包或輸出格式的英文欄位名稱" in text
    prompt = fake_pack().prompt_stocks(global_part())
    assert "global_view" not in prompt and prompt["上一步的全球判斷"]["headline"] == "h"
    assert "global_view" not in json.dumps(prompt, ensure_ascii=False)


# ---------- 輸出檢查 ----------

def errors_of(output, fp=None) -> str:
    return "\n".join(validate(output, fp or fake_pack()).errors)


def warnings_of(output, fp=None) -> str:
    return "\n".join(validate(output, fp or fake_pack()).warnings)


def test_validate_good_output():
    v = validate(good_output(), fake_pack())
    assert v.ok, v.errors
    assert v.warnings == []
    assert v.valid_codes == {"1101", "1102", "2330", "0050"} and v.valid_passed == {"1103"}


def test_stocks_schema_and_rules_require_global_link_and_attention_read():
    item = stocks_schema(CANDIDATES, ["2330"], ["0050"])["properties"]["targets"]["items"]
    assert {"global_link", "attention_read"} <= set(item["required"])
    assert item["properties"]["global_link"]["properties"]["direction"]["enum"] == ["positive", "negative", "mixed", "weak"]
    assert "global_link" in SYSTEM_STOCKS and "attention_read" in SYSTEM_STOCKS


def test_validate_requires_global_link_and_attention_read():
    # 每檔都要寫全球情勢的影響（引用全球或大盤的事實）與市場關注度（事實包有 A 事實時要引用 A 事實）
    fp = fake_pack()
    fp.facts.append(Fact("A1", "attention", "[關注度] 量法：近 5 日成交金額占比排到過去 250 個交易日的前 10%"))
    o = good_output()
    for t in o["targets"]:
        t["attention_read"] = {"point": "成交在平常範圍", "fact_ids": ["A1"]}
    v = validate(o, fp)
    assert v.ok, v.errors
    o["targets"][0]["global_link"] = {"direction": "positive", "point": "", "fact_ids": ["S2"]}  # 沒寫、只引用逐檔事實
    o["targets"][1]["global_link"]["direction"] = "up"                                           # 不是選項
    o["targets"][2]["attention_read"]["fact_ids"] = ["M1"]                                       # 沒有引用 A 事實
    o["targets"][3]["attention_read"] = {"point": "", "fact_ids": []}
    joined = "\n".join(validate(o, fp).errors)
    assert "標的 1102：沒有寫全球情勢的影響" in joined
    assert "標的 1102：全球情勢的影響沒有引用任何全球或大盤的事實" in joined
    assert "標的 1101：全球情勢的影響方向必須是" in joined
    assert "標的 2330：市場關注度沒有引用任何 A 開頭的事實" in joined
    assert "標的 0050：沒有寫市場關注度" in joined and "標的 0050 市場關注度：沒有引用任何事實編號" in joined
    # 事實包沒有任何 A 事實時，市場關注度可以不引用（寫「這次沒有關注度資料」）
    assert validate(good_output(), fake_pack()).ok
    # 只有部分標的缺這兩項：錯誤；全部都缺（改版前產生的報告，重畫時會遇到）：只是警示
    o = good_output()
    del o["targets"][0]["global_link"], o["targets"][0]["attention_read"]
    assert "這些標的沒有寫全球情勢的影響與市場關注度：['1102']" in "\n".join(validate(o, fake_pack()).errors)
    for t in o["targets"]:
        t.pop("global_link", None)
        t.pop("attention_read", None)
    v = validate(o, fake_pack())
    assert v.ok and any("改版前產生" in w for w in v.warnings)


def test_validate_catches_problems():
    o = good_output()
    o["scenarios"][0]["probability"] = 0.7               # 加總 1.2
    o["top_changes"][0]["fact_ids"] = ["Z9"]             # 不存在
    o["targets"][0]["counter_evidence"] = []             # 缺反證
    o["targets"][1]["prob_up_4w"] = 1.4                  # 超出範圍
    o["targets"].append(copy.deepcopy(o["targets"][0]))  # 重複
    o["targets"].append(tgt("9999", 0.5, "S1"))          # 不在這次評估的清單
    v = validate(o, fake_pack())
    joined = "\n".join(v.errors)
    assert "加總" in joined and "Z9" in joined and "反方證據" in joined and "0–1" in joined and "重複" in joined
    assert "標的 9999：不在這次評估的清單中" in joined
    assert v.valid_codes == {"1102", "2330", "0050"}  # 1102 缺反證仍會記錄（機率是有效的），1101 機率無效不記錄


def test_validate_warns_when_ai_text_contains_internal_names():
    o = good_output()
    o["portfolio_note"] = "與本次global_view迴避半導體的判斷方向相反"
    o["holdings"][0]["rationale"] = "選 low_12w 當減碼價位"
    o["targets"][0]["evidence"][0]["point"] = "殖利率上升 0.08 百分點（prob_up_4w 只略高於 base_rate）"
    v = validate(o, fake_pack())
    assert v.ok, v.errors  # 只是警示，不影響判斷的記錄
    joined = "\n".join(v.warnings)
    assert "程式內部的英文名稱" in joined
    for name in ("global_view", "low_12w", "prob_up_4w", "base_rate"):
        assert name in joined
    # 代號、列舉值、因子代號所在的欄位不算（例如 factor_outlook 的 factor、持股的 add_level）
    assert "ma60" not in joined and "nasdaq" not in joined and "us10y" not in joined


def test_validate_number_mismatch_is_warning_only():
    o = good_output()
    o["targets"][0]["evidence"][0]["point"] = "殖利率大漲 0.35 百分點"
    o["holdings"][0]["rationale"] = "未實現損益 +25.0%，續抱"
    v = validate(o, fake_pack())
    assert v.ok and any("0.35" in w for w in v.warnings) and any("持股 2330" in w and "25.0" in w for w in v.warnings)
    o["targets"][2]["prob_up_4w"] = 0.85
    assert any("偏極端" in w for w in validate(o, fake_pack()).warnings)


def test_number_check_ignores_sign_and_format_and_points_to_the_right_fact():
    # 2026-12-12：12-12 的週報 23 條數字警示有 18 條是「-5.0%」寫成「跌 5.0%」這類誤報，真正放錯編號的被淹沒
    o = good_output()
    o["targets"][1]["counter_evidence"][0]["point"] = "近 4 週跌 5%"             # S1 是 -5.0%：不分正負號、尾端的 0
    o["passed"][0]["reason"] = "近期漲多"
    o["holdings"][0]["rationale"] = "4 週上漲機率 0.50、未實現損益 +11.1%，續抱"  # 0.50 是 AI 自己給的機率
    assert warnings_of(o) == ""
    # 數字對、編號錯：指出其實在哪一筆事實
    o["targets"][0]["counter_evidence"][0] = {"point": "近 4 週 +9.0%", "fact_ids": ["S2"]}  # 9.0% 在 S3
    joined = warnings_of(o)
    assert "標的 1102 反證 #1：數字 ['+9.0%'] 在引用的事實中找不到（+9.0% 在 S3 找得到，可能是引用的事實編號放錯）" in joined


def test_sensitivity_claims_must_cite_the_stocks_own_k_or_x_fact():
    o = good_output()
    o["targets"][2]["global_link"] = {"direction": "positive", "point": "外資與那斯達克的影響經檢驗顯著", "fact_ids": ["M1"]}
    joined = warnings_of(o)
    assert "標的 2330 全球情勢的影響：寫到這檔的因子敏感度或曝險檢驗，但沒有引用這檔的 K 或 X 事實" in joined
    assert validate(o, fake_pack()).ok   # 只是警示
    o["targets"][2]["global_link"]["fact_ids"] = ["M1", "X1"]   # X1 是 2330 自己的曝險檢驗
    assert "K 或 X 事實" not in warnings_of(o)


def test_validate_picks_must_be_the_wanted_number_of_candidates():
    o = good_output()
    o["picks"] = ["1102", "2330"]                       # 持股不是候選
    assert "推薦 2330：不是這次篩出的候選" in errors_of(o) and "應該推薦 2 檔，實際是 1 檔" in errors_of(o)
    o["picks"] = ["1102", "1102"]
    assert "推薦 1102：重複出現" in errors_of(o)
    o["picks"] = ["1102", "1101", "1103"]               # 多推薦一檔
    assert "應該推薦 2 檔，實際是 3 檔" in errors_of(o)

    o = good_output()
    o["passed"] = [{"code": "2330", "prob_up_4w": 0.4, "reason": "x"}, {"code": "1102", "prob_up_4w": 0.4, "reason": "x"},
                   {"code": "1103", "prob_up_4w": 7, "reason": "x"}]
    e = errors_of(o)
    assert "沒推薦的候選 2330：不是這次篩出的候選" in e and "沒推薦的候選 1102：同時出現在推薦名單裡" in e
    assert "沒推薦的候選 1103：prob_up_4w 不在 0–1" in e
    o["passed"] = [{"code": "1103", "prob_up_4w": 0.4, "reason": "x"}] * 2
    assert "沒推薦的候選 1103：重複出現" in errors_of(o)


def test_validate_warns_about_loose_ends_in_the_ranking():
    o = good_output()
    o["passed"] = []
    assert "既沒有被推薦、也沒有說明為什麼不選：['1103']" in warnings_of(o)

    o = good_output()
    o["passed"][0]["prob_up_4w"] = 0.58                 # 比推薦裡最低的 1101（0.56）高
    w = warnings_of(o)
    assert "沒被推薦的候選裡有機率比推薦的還高的（1103 0.58；推薦裡最低的是 1101 0.56）" in w

    o = good_output()
    o["targets"].append(tgt("1103", 0.5, "S3"))         # 沒推薦的候選也寫了完整評估：以完整評估的機率為準，只記一筆
    v = validate(o, fake_pack())
    assert v.ok and "1103" in v.valid_codes and v.valid_passed == set()
    assert any("同時出現在逐檔評估與「沒推薦的候選」" in w for w in v.warnings)

    o = good_output()
    o["targets"] = [t for t in o["targets"] if t["code"] not in ("1101", "0050")]
    o["holdings"] = []
    w = warnings_of(o)
    assert "AI 沒有對這些標的給出判斷：['1101', '0050']" in w and "AI 沒有對這些持股給出動作：['2330']" in w


def test_validate_factor_outlook_and_industry_tilts():
    o = good_output()
    o["factor_outlook"] = [{"factor": "made_up", "direction": "up", "confidence": 0.5, "fact_ids": ["F1"]},
                           {"factor": "nasdaq", "direction": "sideways", "confidence": 1.5, "fact_ids": ["F1"]},
                           {"factor": "nasdaq", "direction": "up", "confidence": 0.5, "fact_ids": ["F1"]},
                           {"factor": "us10y", "direction": "down", "confidence": 0.5, "fact_ids": []}]
    e = errors_of(o)
    assert "因子展望 made_up：不在因子清單裡" in e and "方向必須是 up、down 或 flat，收到 'sideways'" in e
    assert "因子展望 nasdaq：信心不在 0–1：1.5" in e and "因子展望 nasdaq：重複出現" in e
    assert "因子展望 us10y：沒有引用任何事實編號" in e  # 有方向就要有依據；flat 可以沒有

    o = good_output()
    o["factor_outlook"] = o["factor_outlook"][:1]
    v = validate(o, fake_pack())
    assert v.ok and any("AI 沒有對這些因子表態（篩選時當作沒有方向）：['us10y']" in w for w in v.warnings)

    o = good_output()
    o["industry_tilts"] = [{"industry": "水泥工業", "stance": "favor", "confidence": 0.5, "fact_ids": ["I1"]},  # 檔數太少
                           {"industry": "半導體業", "stance": "like", "confidence": -1, "fact_ids": []},
                           {"industry": "半導體業", "stance": "avoid", "confidence": 0.5, "fact_ids": ["I1"]}]
    o["transmission"][0]["affected_industries"] = ["半導體業", "太空產業"]
    e = errors_of(o)
    assert "產業傾向 水泥工業：不在產業清單裡" in e and "必須是 favor 或 avoid，收到 'like'" in e
    assert "產業傾向 半導體業：信心不在 0–1：-1" in e and "產業傾向 半導體業：沒有引用任何事實編號" in e
    assert "產業傾向 半導體業：重複出現" in e and "傳導路徑 #1：不在產業清單裡的產業 ['太空產業']" in e

    many = [{"industry": f"產業{i}", "n": 5, "tiltable": True} for i in range(7)]
    o = good_output()
    o["transmission"][0]["affected_industries"] = []
    o["industry_tilts"] = [{"industry": m["industry"], "stance": "favor", "confidence": 0.5, "fact_ids": ["I1"]} for m in many]
    v = validate(o, fake_pack(industries=many))
    assert v.ok and any("產業傾向列了 7 個，超過要求的 6 個" in w for w in v.warnings)


def test_validate_holdings_use_only_the_levels_the_program_offers():
    o = good_output()
    o["holdings"][0].update(add_level="none", trim_level="cost")
    assert validate(o, fake_pack()).ok                  # none 與這一檔有的代號都可以

    o["holdings"][0].update(action="買進", add_level="high_52w", trim_level="1,050 元", rationale=" ", fact_ids=[])
    o["holdings"] += [copy.deepcopy(o["holdings"][0]), {"code": "0050", "action": "續抱", "add_level": "none",
                                                        "trim_level": "none", "rationale": "r", "fact_ids": ["S5"]}]
    e = errors_of(o)
    assert "持股 2330：動作必須是 加碼、續抱、減碼、出場 其中之一，收到 '買進'" in e
    assert "持股 2330：加碼參考價位 'high_52w' 不是程式提供給這檔的價位代號（可用：ma60、low_12w、cost）" in e
    assert "持股 2330：減碼參考價位 '1,050 元' 不是程式提供給這檔的價位代號" in e  # AI 自己寫的價位不接受
    assert "持股 2330：沒有說明理由" in e and "持股 2330：沒有引用任何事實編號" in e
    assert "持股 2330：重複出現" in e and "持股 0050：不在持股清單中" in e


def test_validate_partial_output_from_the_first_call_only():
    # 第二次呼叫失敗時只有全球情勢：不檢查推薦檔數，也不提醒「沒有對這些標的給出判斷」
    v = validate(global_part(), fake_pack())
    assert v.ok, v.errors
    assert v.warnings == [] and v.valid_codes == set() and v.valid_passed == set()


def test_validate_old_reports_without_roles_or_picks():
    # 改成全市場篩選之前存的報告：標的沒有身分、傳導路徑寫的是代號、沒有 picks
    fp = fake_pack()
    fp.targets = [{"code": c, "base_rate": 0.55} for c in ("2330", "2317")]
    fp.sections = {}
    o = {k: v for k, v in global_part().items() if k not in ("factor_outlook", "industry_tilts")}
    o["transmission"] = [{"driver": "美債", "channel": "評價", "affected_codes": ["2330"], "direction": "negative",
                          "confidence": "medium", "fact_ids": ["M1", "X1"]}]
    o["targets"] = [tgt("2330", 0.5, "S4"), tgt("2317", 0.6, "S4")]
    v = validate(o, fp)
    assert v.ok, v.errors
    assert v.valid_codes == {"2330", "2317"} and v.warnings == []
    o["transmission"][0]["affected_codes"] = ["2330", "1101"]
    assert "傳導路徑 #1：不在觀察清單的代號 ['1101']" in "\n".join(validate(o, fp).errors)
