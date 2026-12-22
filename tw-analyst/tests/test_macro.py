"""總經序列改接來源（2026-12-21）：不再向 FRED 取資料，改向 FinMind、紐約聯準銀行、美國勞工統計局、
policyuncertainty.com、聯準會理事會收。不連網：回應都是照 2026-12-21 實際看到的格式自己寫的。
FinMind 與紐約聯準銀行那幾筆的數字是編的（FinMind 的資料不得轉散布）；其餘來源是公開資料，只放幾筆當例子。

原因：FRED 的網站從 2026 年 12 月中起拒絕腳本下載，使用條款也不准用腳本擷取、不准把內容存進資料庫。"""

import io
import re
import zipfile
from datetime import date

import pytest

from conftest import with_local
from test_journal_e2e import AS_OF, populate
from twanalyst import collect, factpack, signals, store
from twanalyst.config import MACRO_SOURCE_LABELS, MACRO_SOURCES, ConfigError
from twanalyst.context import Context
from twanalyst.http import HttpError
from twanalyst.report import render
from twanalyst.sources import PartialFailure, bls, epu, finmind, frb, macro, nyfed, resume_from, xlsx

TODAY = date(2026, 12, 21)

# ---------- 合成檔案 ----------

MAIN_NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
REL_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"


def col_letter(i: int) -> str:
    s = ""
    i += 1
    while i:
        i, r = divmod(i - 1, 26)
        s = chr(65 + r) + s
    return s


def xlsx_bytes(rows: list[list], sheet: str = "Sheet1", shared: bool = True, absolute: bool = False) -> bytes:
    """最小的 xlsx。shared=True：文字放共用字串表、工作表路徑是相對的（EMV_Data.xlsx 的樣子）；
    shared=False：文字直接寫在儲存格裡、路徑是絕對的（Global_Policy_Uncertainty_Data.xlsx 的樣子）。空格（None）不寫。"""
    strings: list[str] = []
    xml_rows = []
    for r, row in enumerate(rows, start=1):
        cells = []
        for c, v in enumerate(row):
            ref = f"{col_letter(c)}{r}"
            if v is None:
                continue
            if isinstance(v, str) and shared:
                strings.append(v)
                cells.append(f'<c r="{ref}" t="s"><v>{len(strings) - 1}</v></c>')
            elif isinstance(v, str):
                cells.append(f'<c r="{ref}" t="inlineStr"><is><t>{v}</t></is></c>')
            else:
                cells.append(f'<c r="{ref}"><v>{v}</v></c>')
        xml_rows.append(f'<row r="{r}">{"".join(cells)}</row>')
    target = "/xl/worksheets/sheet1.xml" if absolute else "worksheets/sheet1.xml"
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("xl/workbook.xml", f'<workbook xmlns="{MAIN_NS}" xmlns:r="{REL_NS}"><sheets>'
                                      f'<sheet name="{sheet}" sheetId="1" r:id="rId1"/></sheets></workbook>')
        z.writestr("xl/_rels/workbook.xml.rels",
                   '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                   f'<Relationship Id="rId1" Type="{REL_NS}/worksheet" Target="{target}"/></Relationships>')
        z.writestr("xl/worksheets/sheet1.xml",
                   f'<worksheet xmlns="{MAIN_NS}"><sheetData>{"".join(xml_rows)}</sheetData></worksheet>')
        if shared:
            z.writestr("xl/sharedStrings.xml", f'<sst xmlns="{MAIN_NS}">'
                       + "".join(f"<si><t>{s}</t></si>" for s in strings) + "</sst>")
    return buf.getvalue()


def frb_zip(rel: str, series: list[tuple[str, list[tuple[str, str, str]]]]) -> bytes:
    """聯準會理事會的發布檔：series＝[(SERIES_NAME, [(日期, 值, 狀態), …]), …]，照檔案裡的順序（可以重複）。"""
    body = []
    for name, obs in series:
        body.append(f'<kf:Series CURRENCY="NA" FREQ="9" SERIES_NAME="{name}" UNIT="Number" UNIT_MULT="1">'
                    "<frb:Annotations><common:Annotation><common:AnnotationType>Short Description</common:AnnotationType>"
                    "<common:AnnotationText>synthetic</common:AnnotationText></common:Annotation></frb:Annotations>"
                    + "".join(f'<frb:Obs OBS_STATUS="{s}" OBS_VALUE="{v}" TIME_PERIOD="{d}" />' for d, v, s in obs)
                    + "</kf:Series>")
    xml = ('<?xml version="1.0" encoding="UTF-8" standalone="no"?>'
           '<message:MessageGroup xmlns:message="http://www.SDMX.org/resources/SDMXML/schemas/v1_0/message" '
           'xmlns:common="http://www.SDMX.org/resources/SDMXML/schemas/v1_0/common" '
           'xmlns:frb="http://www.federalreserve.gov/structure/compact/common">'
           f"<message:Header><message:ID>{rel.upper()}</message:ID></message:Header>"
           f'<frb:DataSet id="{rel.upper()}" xmlns:kf="http://www.federalreserve.gov/structure/compact/{rel.upper()}">'
           + "".join(body) + "</frb:DataSet></message:MessageGroup>")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(f"{rel.upper()}_struct.xml", "<x/>")
        z.writestr(f"{rel.upper()}_data.xml", xml)
    return buf.getvalue()


EMV_HEADER = ["Year", "Month", "Overall EMV Tracker", "National Security Policy EMV Tracker ", "Trade Policy EMV Tracker",
              "Elections and Political Governance EMV Tracker"]   # 國家安全那一欄的名稱尾巴多一個空白（實際檔案就是這樣）
EMV_ROWS = [EMV_HEADER, [2018.0, 12.0, 20.0, 1.0, 2.0, 3.0], [2026.0, 10.0, 19.4, 0.5, 2.5, 1.5],
            [2026.0, 11.0, 21.6, 0.75, 3.25, None],
            ["Source: “Policy News and Stock Market Volatility” by Scott Baker, Nicholas Bloom, Steven J. Davis and Kyle Kost, 2019."]]
GLOBAL_ROWS = [["Year", "Month", "GEPU_current", "GEPU_ppp"], [2026.0, 10.0, 286.6, 295.1], [2026.0, 11.0, 308.1, 316.6],
               [None, None, None, None], ["Citation: Davis, Steven J., 2016."]]
DAILY_CSV = "day,month,year,daily_policy_index\n31,12,2018,99.5\n17,12,2026,628.91\n18,12,2026,372.91\n19,12,2026,856.72\n"
INFECT_CSV = "day,month,year,daily_infect_emv_index\n18,12,2026,28.19\n19,12,2026,40.12\n"
H10 = [("JRXWTFB_N.B", [("2026-12-09", "124.5577", "A"), ("2026-12-10", "-9999", "ND"), ("2026-12-11", "125.1602", "A")]),
       ("RXI_N.B.TA", [("2026-12-11", "33.0600", "A")])]
G17 = [("IP.B50001.S", [("2026-10-31", "102.4152", "A"), ("2026-11-30", "102.2902", "A")]),
       ("IP.B50001.N", [("2026-11-30", "101.3857", "A")]),
       ("IP.B50001.S", [("2026-11-30", "999", "A")])]          # 同一個序列在別的表裡又出現一次：取第一次
EFFR = {"refRates": [{"effectiveDate": "2026-12-17", "type": "EFFR", "percentRate": 3.52, "targetRateFrom": 3.5},
                     {"effectiveDate": "2026-12-16", "type": "EFFR", "percentRate": 3.51, "targetRateFrom": 3.5}]}


def bls_payload(sid: str, data: list[tuple[str, str, str]]) -> dict:
    return {"status": "REQUEST_SUCCEEDED", "responseTime": 1, "message": [],
            "Results": {"series": [{"seriesID": sid, "data": [
                {"year": y, "period": p, "periodName": "x", "value": v, "footnotes": [{}]} for y, p, v in data]}]}}


BLS = {"CUSR0000SA0": [("2026", "M11", "337.196"), ("2026", "M10", "336.9"), ("2025", "M11", "327.5"), ("2025", "M10", "-")],
       "LNS14000000": [("2026", "M11", "4.0"), ("2026", "M10", "4.1")],
       "CES0000000001": [("2026", "M11", "159209"), ("2026", "M10", "159100"), ("2026", "M13", "159000")]}
FINMIND = {
    ("USStockPrice", "^IXIC"): [{"date": "2026-12-17", "stock_id": "^IXIC", "Close": 20000.5, "Volume": 1},
                                {"date": "2026-12-18", "stock_id": "^IXIC", "Close": 20100.25, "Volume": 1}],
    ("USStockPrice", "^VIX"): [{"date": "2026-12-18", "stock_id": "^VIX", "Close": 20.5, "Volume": 0}],
    ("GovernmentBondsYield", "United States 10-Year"): [{"date": "2026-12-17", "name": "United States 10-Year", "value": 4.5},
                                                        {"date": "2026-12-18", "name": "United States 10-Year", "value": 4.4}],
    ("GovernmentBondsYield", "United States 2-Year"): [{"date": "2026-12-18", "name": "United States 2-Year", "value": 4.1}],
    ("CrudeOilPrices", "Brent"): [{"date": "2026-12-15", "name": "Brent", "price": 80.25}],
    ("TaiwanExchangeRate", "USD"): [{"date": "2026-12-17", "currency": "USD", "cash_buy": -99, "cash_sell": -99,
                                     "spot_buy": -99, "spot_sell": -99},
                                    {"date": "2026-12-18", "currency": "USD", "cash_buy": 31.6, "cash_sell": 32.4,
                                     "spot_buy": 31.95, "spot_sell": 32.05}],
}


class Resp:
    def __init__(self, payload=None, content: bytes = b""):
        self._payload, self.content = payload, content
        self.text = content.decode("utf-8", errors="replace")

    def json(self):
        return self._payload


class FakeWeb:
    """假的 HTTP 客戶端：照網址回各來源的合成資料。down：網址含這些字的請求一律失敗。"""

    def __init__(self, down: tuple[str, ...] = (), bls_status: str = "REQUEST_SUCCEEDED"):
        self.down, self.bls_status = down, bls_status
        self.calls: list[tuple[str, dict]] = []
        self.now = 0.0

    def set_min_interval(self, host, seconds):
        pass

    def clock(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds

    def urls(self, part: str) -> list[str]:
        return [u for u, _ in self.calls if part in u]

    def get(self, url, params=None, headers=None, **kw):
        self.calls.append((url, dict(params or {})))
        self.now += 1.0
        if any(d in url for d in self.down):
            raise HttpError(url, 404, "Not Found（測試用的假錯誤）")
        if "finmindtrade.com" in url:
            rows = FINMIND.get((params["dataset"], params.get("data_id", "")), [])
            return Resp({"msg": "success", "status": 200, "data": [r for r in rows if r["date"] >= params["start_date"]]})
        if "newyorkfed.org" in url:
            return Resp(EFFR)
        if "api.bls.gov" in url:
            sid = url.rsplit("/", 1)[-1]
            if self.bls_status != "REQUEST_SUCCEEDED":
                return Resp({"status": self.bls_status, "message": ["daily threshold reached"], "Results": {}})
            return Resp(bls_payload(sid, BLS[sid]))
        if url.endswith("All_Daily_Policy_Data.csv"):
            return Resp(content=DAILY_CSV.encode())
        if url.endswith("All_Infectious_EMV_Data.csv"):
            return Resp(content=INFECT_CSV.encode())
        if url.endswith("Global_Policy_Uncertainty_Data.xlsx"):
            return Resp(content=xlsx_bytes(GLOBAL_ROWS, shared=False, absolute=True))
        if url.endswith("EMV_Data.xlsx"):
            return Resp(content=xlsx_bytes(EMV_ROWS, sheet="EMV Index"))
        if url.endswith("FRB_h10_xml.zip"):
            return Resp(content=frb_zip("h10", H10))
        if url.endswith("FRB_g17_xml.zip"):
            return Resp(content=frb_zip("g17", G17))
        raise AssertionError(f"測試沒有準備這個網址：{url}")


def ctx_for(cfg, conn, web) -> Context:
    return Context(cfg=cfg, conn=conn, http=web, today=TODAY, log=lambda s: None)


def stored(conn, source: str, sid: str) -> list[tuple[str, float]]:
    return [(str(r["date"])[:10], float(r["value"])) for r in conn.execute(
        "SELECT date, value FROM series_obs WHERE source=? AND series_id=? ORDER BY date", (source, sid)).fetchall()]


# ---------- 各來源的解析 ----------

def test_xlsx_reader_handles_both_layouts():
    a = xlsx.read_sheet(xlsx_bytes(EMV_ROWS, sheet="EMV Index"))                      # 共用字串表、相對路徑
    assert a[0] == EMV_HEADER and a[1] == [2018.0, 12.0, 20.0, 1.0, 2.0, 3.0]
    assert a[3] == [2026.0, 11.0, 21.6, 0.75, 3.25] and a[4][0].startswith("Source:")  # 最後一格是空的：那一列就短一格
    b = xlsx.read_sheet(xlsx_bytes(GLOBAL_ROWS, shared=False, absolute=True), "Sheet1")  # 文字寫在儲存格裡、絕對路徑
    assert b[0] == ["Year", "Month", "GEPU_current", "GEPU_ppp"] and b[2] == [2026.0, 11.0, 308.1, 316.6] and b[3] == []
    assert xlsx.read_sheet(xlsx_bytes([[None, "x", None, 2.5]], shared=False)) == [[None, "x", None, 2.5]]  # 跳過的格子補 None
    assert xlsx.sheet_names(xlsx_bytes(EMV_ROWS, sheet="EMV Index")) == ["EMV Index"]
    with pytest.raises(ValueError, match="沒有工作表"):
        xlsx.read_sheet(xlsx_bytes(EMV_ROWS), "別張")
    with pytest.raises(ValueError, match="不是 xlsx"):
        xlsx.read_sheet(b"<html>Access Denied</html>")


def test_epu_parsers():
    rows = epu.parse_daily_csv(DAILY_CSV, "daily_policy_index")
    assert rows[0] == ("2018-12-31", 99.5) and rows[-1] == ("2026-12-19", 856.72) and len(rows) == 4
    # 日期不成立、數值不是數字的列略過；欄名不對或一列都沒有就當成格式變了
    odd = "day,month,year,daily_policy_index\n31,2,2026,1.0\n1,3,2026,abc\n2,3,2026,7.5\n\n"
    assert epu.parse_daily_csv(odd, "daily_policy_index") == [("2026-03-02", 7.5)]
    for bad in ("date,value\n2026-01-01,1\n", "day,month,year,daily_policy_index\n", "<html>Access Denied</html>"):
        with pytest.raises(ValueError):
            epu.parse_daily_csv(bad, "daily_policy_index")
    emv = xlsx.read_sheet(xlsx_bytes(EMV_ROWS, sheet="EMV Index"))
    assert epu.parse_monthly(emv, "Trade Policy EMV Tracker") == [("2018-12-01", 2.0), ("2026-10-01", 2.5), ("2026-11-01", 3.25)]
    assert epu.parse_monthly(emv, "National Security Policy EMV Tracker")[-1] == ("2026-11-01", 0.75)   # 欄名尾巴的空白不影響
    # 那個月缺值就沒有那一筆；檔尾的出處說明不是資料
    assert epu.parse_monthly(emv, "Elections and Political Governance EMV Tracker") == [("2018-12-01", 3.0), ("2026-10-01", 1.5)]
    glob = xlsx.read_sheet(xlsx_bytes(GLOBAL_ROWS, shared=False, absolute=True))
    assert epu.parse_monthly(glob, "GEPU_current") == [("2026-10-01", 286.6), ("2026-11-01", 308.1)]
    with pytest.raises(ValueError, match="找不到欄"):
        epu.parse_monthly(emv, "沒有這一欄")


def test_frb_release_parser():
    got = frb.parse_release(frb_zip("h10", H10), ["JRXWTFB_N.B"])
    assert got == {"JRXWTFB_N.B": [("2026-12-09", 124.5577), ("2026-12-11", 125.1602)]}        # ND（-9999）那天略過
    both = frb.parse_release(frb_zip("h10", H10), ["RXI_N.B.TA", "JRXWTFB_N.B"])
    assert both["RXI_N.B.TA"] == [("2026-12-11", 33.06)] and len(both) == 2
    g = frb.parse_release(frb_zip("g17", G17), ["IP.B50001.S"])
    assert g == {"IP.B50001.S": [("2026-10-31", 102.4152), ("2026-11-30", 102.2902)]}          # 重複出現的取第一次
    assert frb.month_start(g["IP.B50001.S"]) == [("2026-10-01", 102.4152), ("2026-11-01", 102.2902)]
    assert frb.parse_release(frb_zip("h10", H10), ["沒有這個序列"]) == {}
    with pytest.raises(ValueError, match="不是 zip"):
        frb.parse_release(b"<html>Access Denied</html>", ["JRXWTFB_N.B"])
    empty = io.BytesIO()
    with zipfile.ZipFile(empty, "w") as z:
        z.writestr("readme.txt", "x")
    with pytest.raises(ValueError, match="_data.xml"):
        frb.parse_release(empty.getvalue(), ["JRXWTFB_N.B"])


def test_nyfed_and_bls_parsers():
    assert nyfed.parse_rates(EFFR, "EFFR") == [("2026-12-16", 3.51), ("2026-12-17", 3.52)]       # 回應由新到舊，存的時候由舊到新
    mixed = {"refRates": [{"effectiveDate": "2026-12-17", "type": "OBFR", "percentRate": 4.1},
                          {"effectiveDate": "2026-12-17", "type": "EFFR", "percentRate": None},
                          {"effectiveDate": "不是日期", "type": "EFFR", "percentRate": 4.1}]}
    assert nyfed.parse_rates(mixed, "EFFR") == []
    with pytest.raises(ValueError, match="refRates"):
        nyfed.parse_rates({"error": "x"}, "EFFR")
    # 勞工統計局：沒公布的月份（值是 "-"）與年平均（M13）略過；日期記在當月 1 日
    cpi = bls.parse_series(bls_payload("CUSR0000SA0", BLS["CUSR0000SA0"]), "CUSR0000SA0")
    assert cpi == [("2025-11-01", 327.5), ("2026-10-01", 336.9), ("2026-11-01", 337.196)]
    jobs = bls.parse_series(bls_payload("CES0000000001", BLS["CES0000000001"]), "CES0000000001")
    assert jobs == [("2026-10-01", 159100.0), ("2026-11-01", 159209.0)]
    with pytest.raises(ValueError, match="REQUEST_NOT_PROCESSED"):
        bls.parse_series({"status": "REQUEST_NOT_PROCESSED", "message": ["daily threshold"], "Results": {}}, "CUSR0000SA0")
    with pytest.raises(ValueError, match="沒有序列"):
        bls.parse_series(bls_payload("LNS14000000", BLS["LNS14000000"]), "CUSR0000SA0")


def test_finmind_macro_parser():
    assert finmind.parse_macro("USStockPrice", FINMIND[("USStockPrice", "^IXIC")]) == [("2026-12-17", 20000.5), ("2026-12-18", 20100.25)]
    assert finmind.parse_macro("CrudeOilPrices", FINMIND[("CrudeOilPrices", "Brent")]) == [("2026-12-15", 80.25)]
    # 匯率：即期買入與賣出的中間價；沒有報價的日子（-99）略過
    fx = finmind.parse_macro("TaiwanExchangeRate", FINMIND[("TaiwanExchangeRate", "USD")])
    assert fx == [("2026-12-18", pytest.approx(32.0))]
    # 殖利率可以是負的；指數與價格 0 以下的不要
    assert finmind.parse_macro("GovernmentBondsYield", [{"date": "2020-03-09", "name": "x", "value": -0.05}]) == [("2020-03-09", -0.05)]
    assert finmind.parse_macro("USStockPrice", [{"date": "2026-12-18", "Close": 0}, {"date": "2026-12-17", "Close": None}]) == []
    with pytest.raises(ValueError, match="dataset"):
        finmind.parse_macro("TaiwanStockPrice", [])


# ---------- 設定 ----------

def test_shipped_macro_series(cfg):
    ids = [m.id for m in cfg.macro_series]
    assert ids == ["US10Y", "US2Y", "US10Y2Y", "EFFR", "VIX", "NASDAQ", "BRENT", "USD_BROAD", "USDTWD", "US_EPU", "US_CPI",
                   "US_UNRATE", "US_PAYROLLS", "US_INDPRO", "GLOBAL_EPU", "EMV_TRADE", "EMV_NATSEC", "EMV_ELECTIONS",
                   "EMV_INFECT"]
    by = {m.id: m for m in cfg.macro_series}
    assert {m.source for m in cfg.macro_series} == MACRO_SOURCES == {"finmind", "nyfed", "bls", "epu", "frb"}
    assert by["US10Y2Y"].minus == ("US10Y", "US2Y") and not by["US10Y2Y"].dataset
    assert (by["USD_BROAD"].source, by["USD_BROAD"].dataset, by["USD_BROAD"].key) == ("frb", "h10", "JRXWTFB_N.B")
    assert (by["VIX"].dataset, by["VIX"].key) == ("USStockPrice", "^VIX") and by["US_CPI"].key == "CUSR0000SA0"
    assert not any("fred" in w or "macro" in w for w in cfg.warnings) and "fred_series" not in cfg.settings
    # 每個用到這些來源的因子，都對得到一個要收的序列（FinMind 另有台股的序列，代號裡有冒號）
    wanted = {(m.source, m.id) for m in cfg.macro_series if not m.minus}
    for f in cfg.factors.values():
        if f.source in MACRO_SOURCES and ":" not in f.series:
            assert (f.source, f.series) in wanted, f.key
    assert "macro" in collect.SOURCES and "fred" not in collect.SOURCES and list(collect.SOURCES)[0] == "macro"


def test_macro_series_settings_are_checked(cfg):
    ok = "{id: A, source: finmind, dataset: USStockPrice, key: X, label: a, transform: pct, freq: daily}"
    for text, word in ((f"macro_series:\n  - {ok}\n  - {ok}\n", "重複"),
                       ("macro_series:\n  - {id: A, source: fred, label: a, transform: pct, freq: daily}\n", "source"),
                       ("macro_series:\n  - {id: A, label: a, transform: pct, freq: daily}\n", "source"),
                       ("macro_series:\n  - {id: A, source: epu, label: a, transform: level, freq: daily}\n", "transform"),
                       ("macro_series:\n  - {source: epu, label: a, transform: pct, freq: daily}\n", "id"),
                       (f"macro_series:\n  - {ok}\n  - {{id: B, source: finmind, minus: [A], label: b, transform: diff, freq: daily}}\n", "minus"),
                       (f"macro_series:\n  - {ok}\n  - {{id: B, source: finmind, minus: [A, C], label: b, transform: diff, freq: daily}}\n", "minus"),
                       (f"macro_series:\n  - {ok}\n  - {{id: C, source: epu, dataset: us_daily, label: c, transform: diff, freq: daily}}\n"
                        "  - {id: B, source: finmind, minus: [A, C], label: b, transform: diff, freq: daily}\n", "同一個來源"),
                       ("exposure:factors:\n  bad: {label: x, source: fred, series: DGS10, transform: diff, agg: last}\n", "source")):
        name, body = ("exposure", text.split(":", 1)[1]) if text.startswith("exposure:") else ("settings", text)
        (cfg.config_dir / "settings.local.yaml").unlink(missing_ok=True)
        with pytest.raises(ConfigError, match=word):
            with_local(cfg, name, body)
    (cfg.config_dir / "exposure.local.yaml").unlink(missing_ok=True)
    # 舊的 fred_series 還留在本機設定裡：不讀、講清楚，其他照常
    old = with_local(cfg, "settings", "fred_series:\n  - {id: DGS10, label: x, unit: '%', transform: diff, freq: daily}\n")
    assert any("fred_series" in w and "macro_series" in w for w in old.warnings) and len(old.macro_series) == 19


# ---------- 收集 ----------

def test_collect_macro_stores_every_series_under_its_source(conn, cfg):
    web = FakeWeb()
    n = macro.collect(ctx_for(cfg, conn, web))
    assert stored(conn, "finmind", "US10Y") == [("2026-12-17", 4.5), ("2026-12-18", 4.4)]
    assert stored(conn, "finmind", "NASDAQ")[-1] == ("2026-12-18", 20100.25) and stored(conn, "finmind", "VIX") == [("2026-12-18", 20.5)]
    assert stored(conn, "finmind", "BRENT") == [("2026-12-15", 80.25)]
    assert stored(conn, "finmind", "USDTWD") == [("2026-12-18", pytest.approx(32.0))]
    assert stored(conn, "nyfed", "EFFR") == [("2026-12-16", 3.51), ("2026-12-17", 3.52)]
    assert stored(conn, "bls", "US_CPI")[-1] == ("2026-11-01", 337.196) and stored(conn, "bls", "US_UNRATE")[-1] == ("2026-11-01", 4.0)
    assert stored(conn, "bls", "US_PAYROLLS") == [("2026-10-01", 159100.0), ("2026-11-01", 159209.0)]
    assert stored(conn, "epu", "US_EPU") == [("2026-12-17", 628.91), ("2026-12-18", 372.91), ("2026-12-19", 856.72)]  # 2019 以前的不存
    assert stored(conn, "epu", "EMV_INFECT")[-1] == ("2026-12-19", 40.12)
    assert stored(conn, "epu", "GLOBAL_EPU") == [("2026-10-01", 286.6), ("2026-11-01", 308.1)]
    assert stored(conn, "epu", "EMV_TRADE") == [("2026-10-01", 2.5), ("2026-11-01", 3.25)]
    assert stored(conn, "epu", "EMV_NATSEC")[-1] == ("2026-11-01", 0.75) and stored(conn, "epu", "EMV_ELECTIONS") == [("2026-10-01", 1.5)]
    assert stored(conn, "frb", "USD_BROAD") == [("2026-12-09", 124.5577), ("2026-12-11", 125.1602)]
    assert stored(conn, "frb", "US_INDPRO") == [("2026-10-01", 102.4152), ("2026-11-01", 102.2902)]   # 月資料記在當月 1 日
    # FinMind 8 筆、紐約聯準銀行 2、聯準會理事會 4、policyuncertainty.com 12、勞工統計局 7
    assert n == conn.execute("SELECT COUNT(*) FROM series_obs").fetchone()[0] == 33
    # 利差不向任何來源收、也不存：用的時候才拿兩個殖利率相減（兩邊都有值的日子）
    assert stored(conn, "finmind", "US10Y2Y") == []
    by = {m.id: m for m in cfg.macro_series}
    spread = signals.macro_series(conn, by["US10Y2Y"])
    assert [d.date().isoformat() for d in spread.index] == ["2026-12-18"] and spread.iloc[0] == pytest.approx(0.3)
    # 沒有任何請求送到 FRED；同一個檔案只下載一次（EMV_Data.xlsx 給三個序列用）
    assert not web.urls("stlouisfed") and len(web.urls("EMV_Data.xlsx")) == 1
    assert len(web.urls("FRB_h10_xml.zip")) == len(web.urls("FRB_g17_xml.zip")) == 1 and len(web.urls("api.bls.gov")) == 3
    # 第一次從 macro.start 收起；第二次從資料庫最後一筆往前兩週
    first = {p["data_id"]: p["start_date"] for u, p in web.calls if "finmindtrade" in u}
    assert set(first.values()) == {"2019-01-01"} and len(first) == 6
    ny = next(p for u, p in web.calls if "newyorkfed" in u)
    assert ny == {"startDate": "2019-01-01", "endDate": "2026-12-21"}
    again = FakeWeb()
    assert macro.collect(ctx_for(cfg, conn, again)) == 33                      # 重收一次：同樣的列蓋過去，不會變多
    assert conn.execute("SELECT COUNT(*) FROM series_obs").fetchone()[0] == 33
    second = {p["data_id"]: p["start_date"] for u, p in again.calls if "finmindtrade" in u}
    assert second["United States 10-Year"] == "2026-12-04" and second["Brent"] == "2026-12-01"
    assert next(p for u, p in again.calls if "newyorkfed" in u)["startDate"] == "2026-12-03"
    assert resume_from(conn, "finmind", "沒有這個序列", "2019-01-01") == "2019-01-01"


def test_one_source_down_does_not_stop_the_others(conn, cfg):
    # 聯準會理事會的檔案拿不到（它自己公告 2027-03-31 起停止提供這種打包檔）、勞工統計局當天額度用完
    web = FakeWeb(down=("federalreserve.gov",), bls_status="REQUEST_NOT_PROCESSED")
    with pytest.raises(PartialFailure) as e:
        macro.collect(ctx_for(cfg, conn, web))
    msg = str(e.value)
    for part in ("聯準會理事會 USD_BROAD", "聯準會理事會 US_INDPRO", "HTTP 404", "美國勞工統計局 US_CPI", "美國勞工統計局 US_UNRATE",
                 "美國勞工統計局 US_PAYROLLS", "REQUEST_NOT_PROCESSED"):
        assert part in msg
    assert "FinMind" not in msg and "policyuncertainty" not in msg and "紐約" not in msg
    assert e.value.rows == 33 - 4 - 7 == conn.execute("SELECT COUNT(*) FROM series_obs").fetchone()[0]
    assert stored(conn, "finmind", "VIX") and stored(conn, "epu", "US_EPU") and stored(conn, "nyfed", "EFFR")
    assert not stored(conn, "frb", "USD_BROAD") and not stored(conn, "bls", "US_CPI")
    # 經過 collect 指令：狀態是 partial，訊息記在 runs
    conn.execute("DELETE FROM series_obs")
    res = collect.run_collect(ctx_for(cfg, conn, FakeWeb(down=("policyuncertainty.com",))), only=["macro"])
    assert [(r["source"], r["status"], r["rows"]) for r in res] == [("macro", "partial", 33 - 12)]
    run = conn.execute("SELECT status, message FROM runs WHERE source='macro'").fetchone()
    assert run["status"] == "partial" and "policyuncertainty.com US_EPU" in run["message"] and "EMV_ELECTIONS" in run["message"]
    # 檔案不是預期的格式（例如被擋下來、回的是網頁）：那幾個序列報錯，不會存進奇怪的東西
    class Blocked(FakeWeb):
        def get(self, url, params=None, headers=None, **kw):
            if "policyuncertainty.com" in url or "federalreserve.gov" in url:
                self.calls.append((url, {}))
                return Resp(content=b"<html><title>Access Denied</title></html>")
            return super().get(url, params, headers, **kw)

    conn.execute("DELETE FROM series_obs")
    with pytest.raises(PartialFailure) as e:
        macro.collect(ctx_for(cfg, conn, Blocked()))
    assert "不是 zip" in str(e.value) and "不是 xlsx" in str(e.value) and "欄名不符" in str(e.value)
    assert not stored(conn, "epu", "US_EPU") and not stored(conn, "frb", "US_INDPRO") and stored(conn, "bls", "US_CPI")


# ---------- 事實與週報 ----------

def test_facts_name_the_real_source_and_fred_is_gone(conn, cfg):
    populate(conn, cfg)
    store.record_run(conn, "fred", "2026-12-19T01:00:00+00:00", "partial", 958, "DGS10: HTTP 403 Access Denied")
    fp = factpack.build(conn, cfg, AS_OF)
    macro_facts = {m["series"]: fp.fact(m["id"]).text for m in fp.sections["macro"]}
    assert list(macro_facts) == [m.id for m in cfg.macro_series]
    assert macro_facts["US10Y"].startswith("[FinMind US10Y] 美國10年期公債殖利率：")
    assert macro_facts["US10Y2Y"].startswith("[FinMind US10Y2Y] 美債10年減2年利差（兩個殖利率相減）：")
    assert macro_facts["EFFR"].startswith("[紐約聯準銀行 EFFR]") and macro_facts["US_PAYROLLS"].startswith("[美國勞工統計局 US_PAYROLLS]")
    assert macro_facts["USD_BROAD"].startswith("[聯準會理事會 USD_BROAD]") and macro_facts["EMV_TRADE"].startswith("[policyuncertainty.com EMV_TRADE]")
    assert {m["series"]: m["source"] for m in fp.sections["macro"]}["US_INDPRO"] == "frb"
    assert not any("FRED" in f.text for f in fp.facts)
    assert not [w for w in fp.warnings if w.endswith("沒有資料") and w.split(" ")[0] in MACRO_SOURCE_LABELS.values()]
    # 以前向 FRED 收集的紀錄還在 runs 裡，但不再列進資料狀態
    assert "fred" not in [s["source"] for s in fp.source_status] and "macro" in [s["source"] for s in fp.source_status]
    md = render(cfg, fp, None, None, None, dry_run=True)
    credits = md.split("## 資料來源與授權")[1]
    assert "FRED" not in md and "stlouisfed" not in md
    assert "The Effective Federal Funds Rate (EFFR) is subject to the Terms of Use posted at newyorkfed.org." in credits
    assert "does not sanction or endorse any particular republication, and has no liability for your use." in credits
    assert ("BLS.gov cannot vouch for the data or analyses derived from these data after the data have been retrieved "
            "from BLS.gov.") in credits and re.search(r"取得時間（UTC）：20\d\d-\d\d-\d\dT", credits)
    assert "Board of Governors of the Federal Reserve System：H.10" in credits and "Creative Commons Attribution 4.0" in credits
    assert "\"Measuring Economic Policy Uncertainty\"" in credits and "\"Policy News and Stock Market Volatility\"" in credits
    assert "FinMind（僅供研究參考；原始資料不得轉散布）" in credits
    # 設定裡沒有用到的來源就不列它的聲明
    few = with_local(cfg, "settings", "macro_series:\n  - {id: US_EPU, source: epu, dataset: us_daily, label: x, "
                                      "transform: diff, freq: daily}\n")
    short = render(few, factpack.build(conn, few, AS_OF), None, None, None, dry_run=True).split("## 資料來源與授權")[1]
    assert "PolicyUncertainty.com" in short and "newyorkfed.org" not in short and "BLS.gov" not in short
