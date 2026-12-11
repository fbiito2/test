"""週報 Markdown：外部資料、AI 輸出的文字都要跳脫，不能截斷連結、變成 HTML、強調或標題。"""

import re

from twanalyst.factpack import Fact, FactPack
from twanalyst.report import cite, humanize, md, md_url, render

EVIL = "Taiwan [Exclusive] <script>alert(1)</script> *drills* _x_ `y` ~z~ a|b \\"


def test_md_escapes_inline_markup():
    assert md(EVIL) == r"Taiwan \[Exclusive\] \<script\>alert(1)\</script\> \*drills\* \_x\_ \`y\` \~z\~ a|b \\"
    assert md("第一行\n  第二行") == "第一行 第二行"  # 清單項目與表格裡不能斷行
    assert md(None) == ""
    # 夾在字母、數字中間的 _ 不會變成強調，保留原樣；在字的邊界上的才跳脫
    assert md("TWANALYST_MODEL、GPRC_TWN 與 __init__") == r"TWANALYST_MODEL、GPRC_TWN 與 \_\_init\_\_"


def test_md_keep_lines_escapes_block_markers():
    text = "# 標題\n- 清單\n12. 編號\n  > 引言\n普通"
    assert md(text, keep_lines=True) == "\\# 標題\n\\- 清單\n12\\. 編號\n\\> 引言\n普通"


def test_md_url_and_cite():
    assert md_url("https://example.com/a b<c>") == "<https://example.com/a%20b%3Cc%3E>"
    assert md_url("javascript:alert(1)") is None and md_url(None) is None
    assert cite(["M1", "x](javascript:alert(1))"]) == r"〔[M1](#fact-M1)、x\](javascript:alert(1))〕"
    assert cite([]) == "" and cite(None) == ""


def test_render_escapes_outside_text(cfg):
    fp = FactPack(
        as_of="2026-12-10", generated_at="2026-12-10T00:00:00+00:00", horizon_weeks=4, benchmark="0050",
        facts=[Fact("H1", "headline", f"[GDELT 標題｜台海情勢] 2026-12-09 example.com：{EVIL}"),
               Fact("T1", "market", "[台股] <b>加權指數</b>")],
        targets=[],
        sections={"headlines": [{"id": "H1", "date": "2026-12-09", "domain": "example.com", "title": EVIL,
                                 "url": "https://example.com/a b"},
                                {"id": "H2", "date": "2026-12-09", "domain": "example.com", "title": "no link",
                                 "url": "javascript:alert(1)"}],
                  "pm": [{"id": "P1", "question": "Will <b>X</b> happen? A|B", "prob_yes": 0.5, "chg_1w": None,
                          "end_date": None, "volume": 1}]},
        source_status=[{"source": "gdelt", "last_status": "error", "last_run": None, "last_ok": None,
                        "message": "HTTP 403 <html><body>Forbidden</body></html>"}],
        warnings=["<img src=x onerror=alert(1)>"])
    output = {"headline": "# 不是標題 <i>x</i>", "global_summary": "第一段\n- 不是清單",
              "top_changes": [{"title": "[點我](https://evil.example)", "detail": "*不是強調*",
                               "taiwan_impact": "<u>u</u>", "fact_ids": ["H1", "x](javascript:alert(1))"]}]}
    out = render(cfg, fp, output, None, None, dry_run=False)

    # 沒被跳脫的 HTML 只剩報告自己的事實錨點與摺疊區塊（<https://…> 是連結網址，不算）
    tags = set(re.findall(r"(?<!\\)(?<!\]\()<(/?[A-Za-z][A-Za-z0-9]*)", out))
    assert tags <= {"a", "/a", "details", "/details", "summary", "/summary"}
    assert len(re.findall(r"(?<!\\)<a\b", out)) == len(re.findall(r'<a id="fact-[A-Z]\d+"></a>', out))
    assert not re.search(r"(?<!\\)\]\(\s*<?javascript:", out, re.I)

    assert "- [H1] 2026-12-09 example.com：[" + md(EVIL) + "](<https://example.com/a%20b>)" in out
    assert "- [H2] 2026-12-09 example.com：no link\n" in out  # 不是 http(s) 就不做成連結
    assert r"| Will \<b\>X\</b\> happen? A\|B |" in out
    assert r"HTTP 403 \<html\>\<body\>Forbidden\</body\>\</html\>" in out
    assert r"- \<img src=x onerror=alert(1)\>" in out
    assert r"- \[台股\] \<b\>加權指數\</b\> [T1](#fact-T1)" in out
    assert r"\# 不是標題 \<i\>x\</i\>" in out and "第一段\n\\- 不是清單" in out
    assert r"### 1. \[點我\](https://evil.example)" in out
    assert r"\*不是強調\* 〔[H1](#fact-H1)、x\](javascript:alert(1))〕" in out
    assert r"**對台股的意義：** \<u\>u\</u\>" in out


def test_humanize_replaces_internal_names_only_in_text_written_for_people():
    # 2026-12-10 的報告：「與本次global_view迴避半導體的判斷方向相反」。報告顯示時換成中文，代號欄位不動
    fp = FactPack(as_of="2026-12-10", generated_at="t", horizon_weeks=4, benchmark="0050", facts=[], targets=[],
                  sections={"factors": [{"key": "usd_twd", "label": "美元兌新台幣週變化", "id": "F1"}]},
                  source_status=[], warnings=[])
    output = {"portfolio_note": "與本次global_view迴避半導體的判斷方向相反",
              "factor_outlook": [{"factor": "usd_twd", "direction": "up", "reason": "usd_twd 走升", "fact_ids": ["F1"]}],
              "holdings": [{"code": "2330", "action": "續抱", "add_level": "low_12w", "trim_level": "ma60",
                            "rationale": "選 low_12w 與 ma60；機率高於 base_rate", "fact_ids": ["L1"]}],
              "targets": [{"code": "2330", "thesis": "prob_up_4w 0.57", "evidence": [{"point": "candidates 之外", "fact_ids": []}],
                           "watch_next": ["global_view 是否改變"]}]}
    h = humanize(output, fp)
    assert h["portfolio_note"] == "與本次全球判斷迴避半導體的判斷方向相反"
    assert h["factor_outlook"][0]["reason"] == "美元兌新台幣週變化 走升"
    assert h["holdings"][0]["rationale"] == "選 近 12 週最低收盤 與 60 日均線；機率高於 基準率"
    assert h["targets"][0]["thesis"] == "4 週上漲機率 0.57"
    assert h["targets"][0]["evidence"][0]["point"] == "候選 之外" and h["targets"][0]["watch_next"] == ["全球判斷 是否改變"]
    # 程式要拿去比對的欄位不動
    assert h["factor_outlook"][0]["factor"] == "usd_twd" and h["holdings"][0]["add_level"] == "low_12w"
    assert h["holdings"][0]["trim_level"] == "ma60" and h["holdings"][0]["code"] == "2330"
    assert output["portfolio_note"].startswith("與本次global_view")  # 原本的 dict 沒被改到
