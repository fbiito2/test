"""讀 .xlsx 的一張工作表（只用標準函式庫，不多裝套件）。

只給格式單純的資料表用：回傳每一列的儲存格，數字是 float、文字是 str、空格是 None。
不處理日期格式、公式重算、合併儲存格。檔案來自網路，所以要讀的每個部分解開後超過 MAX_PART_BYTES 就拒絕。"""

from __future__ import annotations

import io
import xml.etree.ElementTree as ET
import zipfile

MAIN = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
REL = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
MAX_PART_BYTES = 50 * 1024 * 1024


def _part(z: zipfile.ZipFile, name: str) -> bytes:
    try:
        info = z.getinfo(name)
    except KeyError:
        raise ValueError(f"xlsx 裡沒有 {name}") from None
    if info.file_size > MAX_PART_BYTES:
        raise ValueError(f"xlsx 的 {name} 解開後有 {info.file_size:,} bytes，超過上限 {MAX_PART_BYTES:,}")
    return z.read(info)


def _column(ref: str) -> int:
    """儲存格位址（例如 AB12）的欄號，從 0 起算。"""
    n = 0
    for ch in ref:
        if not ch.isalpha():
            break
        n = n * 26 + (ord(ch.upper()) - 64)
    return n - 1


def _shared_strings(z: zipfile.ZipFile) -> list[str]:
    if "xl/sharedStrings.xml" not in z.namelist():
        return []
    out = []
    for si in ET.fromstring(_part(z, "xl/sharedStrings.xml")).findall(f"{MAIN}si"):
        # 一般文字在 <t>；有局部格式的文字拆成多個 <r><t>。注音標示（<rPh>）不算
        out.append("".join(t.text or "" for t in si.findall(f"{MAIN}t"))
                   + "".join(t.text or "" for r in si.findall(f"{MAIN}r") for t in r.findall(f"{MAIN}t")))
    return out


def sheet_names(data: bytes) -> list[str]:
    with _open(data) as z:
        return [name for name, _ in _sheets(z)]


def _open(data: bytes) -> zipfile.ZipFile:
    try:
        return zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        raise ValueError("不是 xlsx 檔（開不了壓縮檔）") from None


def _sheets(z: zipfile.ZipFile) -> list[tuple[str, str]]:
    """（工作表名稱, 壓縮檔裡的路徑），照活頁簿裡的順序。"""
    book = ET.fromstring(_part(z, "xl/workbook.xml"))
    rels = {r.get("Id"): r.get("Target") or "" for r in ET.fromstring(_part(z, "xl/_rels/workbook.xml.rels"))}
    sheets = book.find(f"{MAIN}sheets")
    out = []
    for s in (sheets if sheets is not None else []):
        target = rels.get(s.get(f"{REL}id"), "")
        if target:
            out.append((s.get("name") or "", target.lstrip("/") if target.startswith("/") else "xl/" + target))
    if not out:
        raise ValueError("xlsx 裡找不到工作表")
    return out


def read_sheet(data: bytes, sheet: str | None = None) -> list[list]:
    """一張工作表的所有列。sheet＝工作表名稱；不給就讀第一張。"""
    with _open(data) as z:
        sheets = _sheets(z)
        path = next((p for name, p in sheets if sheet is None or name == sheet), None)
        if path is None:
            raise ValueError(f"xlsx 裡沒有工作表 {sheet!r}（有的是 {[n for n, _ in sheets]}）")
        shared = _shared_strings(z)
        rows: list[list] = []
        for row in ET.fromstring(_part(z, path)).iter(f"{MAIN}row"):
            out: list = []
            for c in row.findall(f"{MAIN}c"):
                i = _column(c.get("r", "")) if c.get("r") else len(out)
                while len(out) < i:
                    out.append(None)
                kind, v = c.get("t"), c.find(f"{MAIN}v")
                if kind == "s":
                    val = shared[int(v.text)] if v is not None and v.text is not None else None
                elif kind == "inlineStr":
                    val = "".join(t.text or "" for t in c.iter(f"{MAIN}t"))
                elif kind in ("str", "e"):   # 公式算出來的文字、錯誤值
                    val = v.text if v is not None else None
                elif v is None or v.text in (None, ""):
                    val = None
                else:
                    try:
                        val = float(v.text)
                    except ValueError:
                        val = v.text
                out.append(val)
            rows.append(out)
        return rows
