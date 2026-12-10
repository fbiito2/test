"""呼叫 Claude 把事實包整理成結構化週報（JSON），並處理拒答、截斷與伺服器端備援。"""

from __future__ import annotations

import json
from dataclasses import dataclass

from twanalyst.config import Config

SYSTEM_PROMPT = """你是一位審慎的總體經濟與台股研究助理，替一位自行投資的軟體工程師整理每週研究摘要。
這份摘要只供他個人研究參考，不是投資建議，也不會用來代客操作。

輸入是一份「事實包」（JSON）。facts 中每筆事實都有編號（例如 M3、N2、S5），開頭的方括號標示資料來源。
請遵守以下規則：

1. 只能根據事實包推論。不得加入事實包以外的數字、事件、新聞或公司消息；需要但沒有的資訊寫進 data_gaps。
2. 每個論點都要在 fact_ids 列出支撐它的事實編號，只能用事實包裡存在的編號。
   事實照原數字引用；推論要寫清楚依據與因果關係（例如「美債殖利率上升 → 成長股評價承壓」）。
3. 全球與台灣要串起來：說明全球變化經由哪些傳導變數（利率、匯率、美股科技股、油價、地緣風險、外資流向、產業需求等）
   影響哪些觀察標的，寫進 transmission。
4. X 開頭的事實是「曝險假設」與過去最多約 3 年同週週資料的檢驗結果，代表過去一起動的程度，不代表能預測下一週。
   檢驗結果為「與假設相反」的假設不可當作主要論點。檢驗結果為「資料不足」代表還沒有足夠的歷史資料可以檢驗，
   只能當作未經驗證的假設，不可寫成已被資料支持。請在 sensitivity_notes 說明不一致之處與你的處理方式。
5. prob_up_4w 是「從各標的最後收盤日起 4 週後，還原報酬 > 0」的機率。targets 中提供每檔的基準率
   （最近最多 3 年、每週起算的 4 週上漲比例）。沒有強而一致的證據時，機率要貼近基準率；偏離越多，需要越多、彼此獨立的證據。
   基準率為 null（歷史資料還不夠）時，以 0.5 為錨點（判斷驗證時也是和 0.5 比較），並在 data_gaps 註明。
   除非證據極強，避免低於 0.2 或高於 0.8。
6. 每檔標的都必須有反方證據（counter_evidence）與可觀察的失效條件（invalidation）。
7. scenarios 剛好三個：base、bull、bear，機率加總為 1，並列出可觀察的觸發指標。
8. J 開頭的事實是過往判斷的驗證紀錄；若顯示系統性偏差（例如平均機率高於實際上漲比例），這次要修正。
9. 新聞標題（H）只代表媒體報導了什麼，不等於事件已確定發生；預測市場（P）是市場參與者的隱含機率。
10. 全部使用繁體中文，語氣中性，不使用「保證」「一定」等字眼，不給買賣價位或部位建議。
11. 各欄位寫純文字，不要用 Markdown 語法（粗體、標題、清單符號、連結）：報告會把這些符號照原樣顯示出來。"""


def _ids() -> dict:
    return {"type": "array", "items": {"type": "string"},
            "description": "支撐此點的事實編號，例如 [\"M3\", \"N2\"]；必須存在於事實包中"}


def _obj(props: dict, desc: str | None = None) -> dict:
    o = {"type": "object", "properties": props, "required": list(props), "additionalProperties": False}
    if desc:
        o["description"] = desc
    return o


def output_schema(codes: list[str]) -> dict:
    point = _obj({"point": {"type": "string"}, "fact_ids": _ids()})
    return _obj({
        "headline": {"type": "string", "description": "一句話總結本週最重要的變化與對台股的意義"},
        "global_summary": {"type": "string",
                           "description": "全球經濟、金融與地緣情勢摘要（3 到 6 句），事實性陳述以括號附事實編號，例如（M3）"},
        "top_changes": {"type": "array", "description": "本週最重要的 3 到 5 個變化，依重要性排序",
                        "items": _obj({"title": {"type": "string"}, "detail": {"type": "string"},
                                       "taiwan_impact": {"type": "string",
                                                         "description": "對台股或觀察標的的可能影響與傳導路徑"},
                                       "fact_ids": _ids()})},
        "scenarios": {"type": "array", "description": "剛好三個：base、bull、bear",
                      "items": _obj({"name": {"type": "string", "enum": ["base", "bull", "bear"]},
                                     "probability": {"type": "number", "description": "0 到 1，三個情境加總為 1"},
                                     "description": {"type": "string"},
                                     "triggers": {"type": "array", "items": {"type": "string"},
                                                  "description": "會讓這個情境成真的可觀察指標"},
                                     "fact_ids": _ids()})},
        "transmission": {"type": "array", "description": "全球驅動因素經由哪些變數影響哪些標的",
                         "items": _obj({"driver": {"type": "string"},
                                        "channel": {"type": "string", "description": "傳導變數與機制"},
                                        "affected_codes": {"type": "array", "items": {"type": "string", "enum": codes}},
                                        "direction": {"type": "string", "enum": ["positive", "negative", "mixed"]},
                                        "confidence": {"type": "string", "enum": ["low", "medium", "high"]},
                                        "fact_ids": _ids()})},
        "targets": {"type": "array", "description": "觀察清單中每一檔標的各一筆",
                    "items": _obj({"code": {"type": "string", "enum": codes},
                                   "prob_up_4w": {"type": "number",
                                                  "description": "最後收盤日起 4 週後還原報酬 > 0 的機率（0 到 1）"},
                                   "thesis": {"type": "string", "description": "核心看法（2 到 4 句）"},
                                   "evidence": {"type": "array", "items": point},
                                   "counter_evidence": {"type": "array", "items": point},
                                   "invalidation": {"type": "string", "description": "什麼可觀察的情況代表這個判斷錯了"},
                                   "watch_next": {"type": "array", "items": {"type": "string"}}})},
        "sensitivity_notes": {"type": "string", "description": "歷史檢驗與假設不一致之處，以及你如何處理"},
        "data_gaps": {"type": "array", "items": {"type": "string"}},
    })


class SynthesisError(RuntimeError):
    pass


class SynthesisRefused(SynthesisError):
    def __init__(self, category, explanation):
        super().__init__(f"模型拒答（category={category}）：{explanation}")
        self.category = category
        self.explanation = explanation


@dataclass
class SynthesisResult:
    output: dict
    model: str
    served_model: str
    fallback_ran: bool
    input_tokens: int
    output_tokens: int
    cost_usd: float | None
    stop_reason: str


def user_message(prompt: dict) -> str:
    return ("以下是本週的事實包（JSON）。請依系統指示輸出結構化週報。\n\n<factpack>\n"
            + json.dumps(prompt, ensure_ascii=False, indent=1) + "\n</factpack>")


def parse_message(msg, requested_model: str, pricing: dict | None = None) -> SynthesisResult:
    """處理最終訊息：先看 stop_reason，再取最後一個 fallback 區塊之後的文字。"""
    if msg.stop_reason == "refusal":
        sd = getattr(msg, "stop_details", None)
        raise SynthesisRefused(getattr(sd, "category", None), getattr(sd, "explanation", None))
    if msg.stop_reason == "max_tokens":
        raise SynthesisError("輸出達到 max_tokens 上限而被截斷；請調高 settings 的 max_tokens 或減少觀察標的")
    blocks = list(msg.content or [])
    last_fb = max((i for i, b in enumerate(blocks) if getattr(b, "type", None) == "fallback"), default=-1)
    text = "".join(b.text for b in blocks[last_fb + 1:] if getattr(b, "type", None) == "text")
    if not text.strip():
        raise SynthesisError(f"回應沒有文字內容（stop_reason={msg.stop_reason}）")
    try:
        output = json.loads(text)
    except json.JSONDecodeError as e:
        raise SynthesisError(f"回應不是合法 JSON：{e}") from e
    usage = msg.usage
    iterations = getattr(usage, "iterations", None) or []
    fallback_ran = any(getattr(it, "type", None) == "fallback_message" for it in iterations)
    if iterations:
        in_tok = sum(int(getattr(it, "input_tokens", 0) or 0) for it in iterations)
        out_tok = sum(int(getattr(it, "output_tokens", 0) or 0) for it in iterations)
    else:
        in_tok, out_tok = int(usage.input_tokens or 0), int(usage.output_tokens or 0)
    cost = None
    if pricing and pricing.get("input") is not None and pricing.get("output") is not None:
        cost = (in_tok * float(pricing["input"]) + out_tok * float(pricing["output"])) / 1e6
    return SynthesisResult(output=output, model=requested_model, served_model=getattr(msg, "model", requested_model),
                           fallback_ran=fallback_ran, input_tokens=in_tok, output_tokens=out_tok, cost_usd=cost,
                           stop_reason=str(msg.stop_reason))


def api_error(e: Exception) -> SynthesisError | None:
    """把 SDK 的例外轉成 SynthesisError，讓報告仍能存檔；其他例外（程式錯誤）回傳 None、照常拋出。"""
    import anthropic
    if (isinstance(e, (anthropic.AuthenticationError, anthropic.CredentialsError))
            or (isinstance(e, TypeError) and "authentication method" in str(e))):
        return SynthesisError("找不到可用的 Claude API 憑證：請先執行 `ant auth login`，或設定環境變數 ANTHROPIC_API_KEY"
                              f"（{type(e).__name__}）")
    if isinstance(e, anthropic.APIStatusError):
        return SynthesisError(f"Claude API 回應錯誤（HTTP {e.status_code}）：{e.message}")
    if isinstance(e, anthropic.APIConnectionError):
        return SynthesisError(f"無法連線到 Claude API：{e}")
    if isinstance(e, anthropic.AnthropicError):
        return SynthesisError(f"Claude API 錯誤（{type(e).__name__}）：{e}")
    return None


def synthesize(prompt: dict, cfg: Config, codes: list[str], client=None) -> SynthesisResult:
    model = cfg.model
    if not model:
        raise SynthesisError("尚未設定模型：請設定環境變數 TWANALYST_MODEL，或在 config/settings.local.yaml 寫入 model")
    kwargs = {
        "model": model,
        "max_tokens": int(cfg.s("max_tokens", default=64000)),
        "system": SYSTEM_PROMPT,
        "messages": [{"role": "user", "content": user_message(prompt)}],
        "output_config": {"effort": cfg.s("effort", default="high"),
                          "format": {"type": "json_schema", "schema": output_schema(codes)}},
    }
    if cfg.s("use_server_fallback", default=True):
        kwargs["betas"] = ["server-side-fallback-2026-07-01"]
        kwargs["fallbacks"] = "default"
    try:
        if client is None:
            import anthropic
            client = anthropic.Anthropic()  # 讀取 `ant auth login` 的登入資訊或 ANTHROPIC_API_KEY
        with client.beta.messages.stream(**kwargs) as stream:
            msg = stream.get_final_message()
    except Exception as e:
        wrapped = api_error(e)
        if wrapped is None:
            raise
        raise wrapped from e
    return parse_message(msg, model, cfg.s("pricing_usd_per_mtok"))
