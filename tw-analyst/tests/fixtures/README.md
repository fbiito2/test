# 測試資料來源與授權

本 repo 是公開的，所以只放「可以再散布」的真實資料片段；其餘一律是合成資料。

## 真實資料（精簡過的片段，數值未修改）

| 檔案 | 來源 | 授權／條款 |
|---|---|---|
| `twse_*.json` | 臺灣證券交易所 OpenAPI（openapi.twse.com.tw），2026-11～12 | 政府資料開放授權條款；資料來源：臺灣證券交易所 |
| `tpex_*.json` | 證券櫃檯買賣中心 OpenAPI（www.tpex.org.tw/openapi），2026-11～12 | 政府資料開放授權條款；資料來源：證券櫃檯買賣中心 |
| `fred_DGS10.csv` | FRED, Federal Reserve Bank of St. Louis（DGS10；原始來源：Board of Governors of the Federal Reserve System (US)） | FRED 標示為 Public Domain: Citation Requested（引用時註明出處） |
| `gpr_daily_sample.csv`、`gpr_monthly_sample.csv` | Caldara, Dario and Matteo Iacoviello (2022), "Measuring Geopolitical Risk," American Economic Review, April, 112(4), pp.1194-1225；matteoiacoviello.com | Creative Commons BY |
| `gdelt_timeline*.json` | The GDELT Project DOC 2.0 API（只有每日篇數與語氣數值） | 依 GDELT 開放資料條款，註明出處 |

## 合成資料（檔名含 `synthetic`，或在測試程式中直接建立）

- `polymarket_search_synthetic.json`：仿照 Polymarket Gamma API 回應結構的假資料。
- `ptt_index_synthetic.html`：仿照 PTT 看板索引頁 HTML 結構的假頁面，標題與作者都是虛構的。
- FinMind 回應、AI 輸出、價格序列：在 `tests/` 的測試程式中直接以程式產生。FinMind 的使用條款不允許轉散布原始資料，所以這裡不放任何 FinMind 真實資料。
