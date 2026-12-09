"""檢查 AI 輸出：事實編號存在、標的在清單內、機率合理、情境機率加總為 1、每檔都有反證與失效條件。
錯誤（errors）會在報告中醒目標示；數字比對只產生警示（warnings），因為推論中的數字不一定逐字出現在事實裡。"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from twanalyst.factpack import FactPack

_NUM = re.compile(r"[-+−]?\d[\d,]*\.\d+%?|[-+−]?\d[\d,]*%")


@dataclass
class Validation:
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    valid_codes: set[str] = field(default_factory=set)

    @property
    def ok(self) -> bool:
        return not self.errors


def _norm_num(s: str) -> str:
    return s.replace(",", "").replace("−", "-").lstrip("+").rstrip("%")


def _numbers(text: str) -> set[str]:
    return {_norm_num(m) for m in _NUM.findall(text or "")}


def validate(output: dict, fp: FactPack, codes: list[str]) -> Validation:
    v = Validation()
    ids = fp.ids()

    def check_ids(where: str, fids, required: bool = True) -> None:
        fids = list(fids or [])
        if required and not fids:
            v.errors.append(f"{where}：沒有引用任何事實編號")
        bad = [f for f in fids if f not in ids]
        if bad:
            v.errors.append(f"{where}：引用了不存在的事實編號 {bad}")

    sc = output.get("scenarios") or []
    names = sorted(str(s.get("name")) for s in sc)
    if names != ["base", "bear", "bull"]:
        v.errors.append(f"情境必須剛好是 base、bull、bear 各一個，收到 {names}")
    total = 0.0
    for s in sc:
        p = s.get("probability")
        if not isinstance(p, (int, float)) or not 0 <= p <= 1:
            v.errors.append(f"情境 {s.get('name')} 的機率不在 0–1：{p!r}")
            continue
        total += float(p)
        check_ids(f"情境 {s.get('name')}", s.get("fact_ids"))
    if sc and abs(total - 1) > 0.02:
        v.errors.append(f"情境機率加總為 {total:.3f}，不是 1")

    for i, c in enumerate(output.get("top_changes") or [], 1):
        check_ids(f"本週變化 #{i}（{c.get('title', '')[:20]}）", c.get("fact_ids"))
    for i, t in enumerate(output.get("transmission") or [], 1):
        check_ids(f"傳導路徑 #{i}（{t.get('driver', '')[:20]}）", t.get("fact_ids"))
        bad = [c for c in t.get("affected_codes") or [] if c not in codes]
        if bad:
            v.errors.append(f"傳導路徑 #{i}：不在觀察清單的代號 {bad}")

    seen: list[str] = []
    for t in output.get("targets") or []:
        code = str(t.get("code"))
        where = f"標的 {code}"
        ok = True
        if code not in codes:
            v.errors.append(f"{where}：不在觀察清單中")
            continue
        if code in seen:
            v.errors.append(f"{where}：重複出現")
            continue
        seen.append(code)
        p = t.get("prob_up_4w")
        if not isinstance(p, (int, float)) or not 0 <= p <= 1:
            v.errors.append(f"{where}：prob_up_4w 不在 0–1：{p!r}")
            ok = False
        elif p < 0.2 or p > 0.8:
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
                cited = " ".join(f.text for fid in pt.get("fact_ids") or [] if (f := fp.fact(fid)))
                missing = _numbers(pt.get("point", "")) - _numbers(cited)
                if missing and cited:
                    v.warnings.append(f"{where} {kind} #{j}：數字 {sorted(missing)} 在引用的事實中找不到，請人工確認")
        if ok:
            v.valid_codes.add(code)

    absent = [c for c in codes if c not in seen]
    if absent:
        v.warnings.append(f"AI 沒有對這些標的給出判斷：{absent}")
    return v
