"""AI 呼叫的參數、回應解析（含伺服器端備援、拒答、截斷）與輸出檢查。全部使用假物件，不連網。"""

import copy
import json
from types import SimpleNamespace as NS

import pytest

from twanalyst.factpack import Fact, FactPack
from twanalyst.synthesize import (SynthesisError, SynthesisRefused, output_schema, parse_message, synthesize)
from twanalyst.validate import validate

CODES = ["2330", "2317"]


def fake_pack() -> FactPack:
    facts = [Fact("M1", "macro", "[FRED DGS10] 美國10年期公債殖利率：4.12%（2026-12-05）；1週 +0.08 百分點"),
             Fact("N1", "news", "[GDELT] 主題「台海情勢」：為前 83 天平均的 1.80 倍"),
             Fact("S1", "target", "[價格] 台積電(2330) 還原報酬 4週 -5.0%", "2330"),
             Fact("S2", "target", "[價格] 鴻海(2317) 還原報酬 4週 +2.0%", "2317"),
             Fact("X1", "exposure", "[曝險假設] … → 支持", "2330")]
    return FactPack(as_of="2026-12-09", generated_at="t", horizon_weeks=4, benchmark="0050", facts=facts,
                    targets=[{"code": c, "base_rate": 0.55} for c in CODES], sections={}, source_status=[], warnings=[])


def good_output() -> dict:
    def tgt(code, p, fid):
        return {"code": code, "prob_up_4w": p, "thesis": "測試論點",
                "evidence": [{"point": "殖利率上升 0.08 百分點", "fact_ids": ["M1"]}],
                "counter_evidence": [{"point": "近 4 週表現", "fact_ids": [fid]}],
                "invalidation": "殖利率回落", "watch_next": ["CPI"]}
    return {"headline": "h", "global_summary": "g（M1）",
            "top_changes": [{"title": "t", "detail": "d", "taiwan_impact": "i", "fact_ids": ["M1", "N1"]}],
            "scenarios": [{"name": "base", "probability": 0.5, "description": "", "triggers": [], "fact_ids": ["M1"]},
                          {"name": "bull", "probability": 0.25, "description": "", "triggers": [], "fact_ids": ["N1"]},
                          {"name": "bear", "probability": 0.25, "description": "", "triggers": [], "fact_ids": ["N1"]}],
            "transmission": [{"driver": "美債", "channel": "評價", "affected_codes": ["2330"], "direction": "negative",
                              "confidence": "medium", "fact_ids": ["M1", "X1"]}],
            "targets": [tgt("2330", 0.5, "S1"), tgt("2317", 0.6, "S2")],
            "sensitivity_notes": "", "data_gaps": []}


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


def test_parse_refusal_and_truncation():
    with pytest.raises(SynthesisRefused) as e:
        parse_message(msg([], stop="refusal", stop_details=NS(category="general_harms", explanation="x")), "m")
    assert e.value.category == "general_harms"
    with pytest.raises(SynthesisError, match="max_tokens"):
        parse_message(msg([text_block('{"a":')], stop="max_tokens"), "m")
    with pytest.raises(SynthesisError, match="JSON"):
        parse_message(msg([text_block("not json")]), "m")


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


def test_synthesize_request_shape(cfg, monkeypatch):
    monkeypatch.setenv("TWANALYST_MODEL", "test-model-id")
    client = FakeClient(msg([text_block(json.dumps(good_output()))]))
    r = synthesize({"facts": []}, cfg, CODES, client=client)
    k = client.kwargs
    assert k["model"] == "test-model-id" and k["max_tokens"] == 64000
    assert k["betas"] == ["server-side-fallback-2026-07-01"] and k["fallbacks"] == "default"
    assert k["output_config"]["effort"] == "high"
    assert k["output_config"]["format"]["type"] == "json_schema"
    assert "<factpack>" in k["messages"][0]["content"] and k["messages"][-1]["role"] == "user"
    assert r.output["headline"] == "h"


def test_synthesize_requires_model(cfg):
    with pytest.raises(SynthesisError, match="TWANALYST_MODEL"):
        synthesize({}, cfg, CODES, client=FakeClient(None))


class RaisingClient(FakeClient):
    def __init__(self, exc):
        super().__init__(None)
        self.exc = exc

    def _stream(self, **kwargs):
        raise self.exc


def test_synthesize_wraps_sdk_errors_but_not_bugs(cfg, monkeypatch):
    import anthropic
    httpx = pytest.importorskip("httpx2")  # anthropic SDK 2.x 使用的 HTTP 函式庫
    monkeypatch.setenv("TWANALYST_MODEL", "test-model-id")
    # SDK 找不到憑證時拋出的 TypeError（訊息取自 SDK 原始碼）
    no_auth = TypeError('"Could not resolve authentication method. Expected one of api_key, auth_token, or credentials to be set."')
    with pytest.raises(SynthesisError, match="ant auth login"):
        synthesize({}, cfg, CODES, client=RaisingClient(no_auth))
    req = httpx.Request("POST", "https://api.anthropic.com/v1/messages")
    with pytest.raises(SynthesisError, match="無法連線"):
        synthesize({}, cfg, CODES, client=RaisingClient(anthropic.APIConnectionError(request=req)))
    with pytest.raises(ValueError):  # 程式錯誤不應被吞掉
        synthesize({}, cfg, CODES, client=RaisingClient(ValueError("bug")))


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
    s = output_schema(CODES)
    walk(s)
    assert s["properties"]["targets"]["items"]["properties"]["code"]["enum"] == CODES


# ---------- 輸出檢查 ----------

def test_validate_good_output():
    v = validate(good_output(), fake_pack(), CODES)
    assert v.ok, v.errors
    assert v.valid_codes == set(CODES)


def test_validate_catches_problems():
    o = good_output()
    o["scenarios"][0]["probability"] = 0.7               # 加總 1.2
    o["top_changes"][0]["fact_ids"] = ["Z9"]             # 不存在
    o["targets"][0]["counter_evidence"] = []             # 缺反證
    o["targets"][1]["prob_up_4w"] = 1.4                  # 超出範圍
    o["targets"].append(copy.deepcopy(o["targets"][0]))  # 重複
    v = validate(o, fake_pack(), CODES)
    joined = "\n".join(v.errors)
    assert "加總" in joined and "Z9" in joined and "反方證據" in joined and "0–1" in joined and "重複" in joined
    assert v.valid_codes == {"2330"}


def test_validate_number_mismatch_is_warning_only():
    o = good_output()
    o["targets"][0]["evidence"][0]["point"] = "殖利率大漲 0.35 百分點"
    v = validate(o, fake_pack(), CODES)
    assert v.ok and any("0.35" in w for w in v.warnings)
