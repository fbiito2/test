"""聯準會理事會（Board of Governors of the Federal Reserve System）的統計發布檔。
federalreserve.gov 的內容是公有領域，要求註明出處（https://www.federalreserve.gov/disclaimer.htm ，2026-12-21 讀）。

dataset（settings.yaml 的 macro_series）＝哪一個統計發布：
  h10  H.10 Foreign Exchange Rates：美元指數與各國匯率（日資料；每週一公布到上週五）
  g17  G.17 Industrial Production and Capacity Utilization（月資料；每月中公布上個月）
key＝序列的 SERIES_NAME，例：JRXWTFB_N.B（名目廣義美元指數，日）、IP.B50001.S（工業生產總指數，季調，月）。

每個發布是一個 zip：https://www.federalreserve.gov/releases/<發布>/data/FRB_<發布>_xml.zip ，裡面的 <發布>_data.xml
（SDMX 格式）有那個發布的全部序列與全部歷史。2026-12-21 實測：H.10 的 zip 1.8 MB（解開 24 MB）、G.17 的 zip 8.6 MB
（解開 87 MB）。逐個元素邊讀邊丟，要的序列讀到就停（這兩個序列都排在檔案最前面），不會把整個檔案放進記憶體。
沒有資料的日子（假日）OBS_STATUS 是 ND、值是 -9999，要略過。月資料的日期在檔案裡是月底，存的時候記在當月 1 日
（和其他月資料一致）。

**這種打包檔有期限。** 2026-12-21 抓到的檔案裡，聯準會自己的公告（Header 的 Source）寫：資料下載程式（Data Download
Program）的打包檔功能 2027-03-31 停用、2027-07-01 整個移除，完整資料請看各發布的網頁。到時候這個網址很可能不能用
（照公告推的，還沒發生）：那時這裡會報錯（收集的狀態是 partial），要改成從發布頁（…/releases/h10/、…/releases/g17/）取。"""

from __future__ import annotations

import io
import xml.etree.ElementTree as ET
import zipfile
from datetime import date
from typing import Iterable

from twanalyst.context import Context

URL = "https://www.federalreserve.gov/releases/{rel}/data/FRB_{rel}_xml.zip"
HOST = "www.federalreserve.gov"
RELEASES = ("h10", "g17")
MAX_XML_BYTES = 400 * 1024 * 1024   # 解開後超過這個大小就不讀（檔案來自網路）


def parse_release(data: bytes, names: Iterable[str]) -> dict[str, list[tuple[str, float]]]:
    """從發布檔取出指定的序列：{SERIES_NAME: [(YYYY-MM-DD, 值), …]}，只留 OBS_STATUS 是 A 的觀測。
    同一個序列在檔案裡出現不只一次時（G.17 的同一個序列列在好幾個表裡）取第一次。檔案裡沒有的序列不會出現在結果裡。"""
    want = set(names)
    out: dict[str, list[tuple[str, float]]] = {}
    try:
        z = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        raise ValueError("不是 zip 檔") from None
    with z:
        member = next((i for i in z.infolist() if i.filename.lower().endswith("_data.xml")), None)
        if member is None:
            raise ValueError(f"zip 裡沒有 *_data.xml（有的是 {[i.filename for i in z.infolist()][:6]}）")
        if member.file_size > MAX_XML_BYTES:
            raise ValueError(f"{member.filename} 解開後有 {member.file_size:,} bytes，超過上限 {MAX_XML_BYTES:,}")
        cur: str | None = None
        obs: dict[str, float] = {}
        with z.open(member) as fh:
            for event, el in ET.iterparse(fh, events=("start", "end")):
                tag = el.tag.rsplit("}", 1)[-1]
                if event == "start":
                    if tag == "Series":
                        name = el.get("SERIES_NAME")
                        cur, obs = (name if name in want and name not in out else None), {}
                elif tag == "Obs":
                    if cur is not None and el.get("OBS_STATUS") == "A":
                        try:
                            d = date.fromisoformat(el.get("TIME_PERIOD") or "").isoformat()
                            obs[d] = float(el.get("OBS_VALUE"))
                        except (TypeError, ValueError):
                            pass
                elif tag == "Series":
                    if cur is not None:
                        out[cur] = sorted(obs.items())
                        cur = None
                    el.clear()   # 讀完一個序列就把它的觀測丟掉，記憶體才不會一直長
                    if len(out) == len(want):
                        break
    return out


def month_start(rows: list[tuple[str, float]]) -> list[tuple[str, float]]:
    """月資料：把日期（檔案裡是月底）改記在當月 1 日。"""
    return sorted({d[:8] + "01": v for d, v in rows}.items())


def fetch(ctx: Context, entries: list, start: str) -> tuple[dict[str, list[tuple[str, float]]], list[str]]:
    ctx.http.set_min_interval(HOST, float(ctx.cfg.s("macro", "min_interval_seconds", default=2.0)))
    out: dict[str, list[tuple[str, float]]] = {}
    errors: list[str] = []
    by_release: dict[str, list] = {}
    for ms in entries:
        if ms.dataset not in RELEASES or not ms.key:
            errors.append(f"{ms.id}: dataset 需為 {list(RELEASES)}，並用 key 指定 SERIES_NAME")
            continue
        by_release.setdefault(ms.dataset, []).append(ms)
    for rel, group in by_release.items():
        try:
            resp = ctx.http.get(URL.format(rel=rel), timeout=(15, 300))
            found = parse_release(resp.content, [ms.key for ms in group])
        except Exception as e:  # 一個發布檔失敗不影響另一個
            errors += [f"{ms.id}: {e}" for ms in group]
            continue
        for ms in group:
            rows = found.get(ms.key)
            if not rows:
                errors.append(f"{ms.id}: {rel.upper()} 的發布檔裡沒有序列 {ms.key}（或沒有任何觀測）")
                continue
            out[ms.id] = month_start(rows) if ms.freq == "monthly" else rows
    return out, errors
