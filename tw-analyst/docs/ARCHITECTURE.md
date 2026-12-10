# tw-analyst 架構

tw-analyst 把全球情勢（總經、地緣政治、新聞、預測市場）接到台股：每天收集公開資料，每週用程式篩選全市場，再請 Claude 依有編號的事實寫判斷，4 週後用實際報酬驗證。這份文件說明各部分怎麼接起來；怎麼安裝與使用見 [README](../README.md)。

依據：程式版本 `ad2dc24` 的原始碼（`src/twanalyst/`）、`config/settings.yaml` 與 `docker-compose.yml`。

## 1. 整體資料流

```mermaid
flowchart TD
    subgraph SRC["資料來源（twanalyst collect）"]
        TW["證交所、櫃買中心 OpenAPI<br/>全市場當日行情、估值、月營收、<br/>處置股、上櫃三大法人"]
        FM["FinMind<br/>歷史股價、除權息、<br/>大盤法人與融資"]
        MAC["FRED、GPR<br/>美國利率與總經、地緣政治風險"]
        NEWS["GDELT<br/>新聞主題的熱度、語氣、標題"]
        PM["Polymarket<br/>預測市場機率"]
    end
    DB[("資料庫<br/>SQLite 或 PostgreSQL")]
    TW --> DB
    FM --> DB
    MAC --> DB
    NEWS --> DB
    PM --> DB

    DB --> CALC["統計（不呼叫 AI）<br/>週變化、還原報酬、基準率、因子敏感度、<br/>市場關注度、持股市值"]
    CALC --> FP1["全球事實包<br/>有編號的中文事實"]
    FP1 --> AI1["Claude 第一次呼叫<br/>全球情勢、因子方向、產業傾向"]
    AI1 --> SCR["全市場篩選<br/>成交金額前 500 檔 → 候選 20 檔（預設）"]
    CALC --> SCR
    SCR --> FP2["逐檔事實<br/>候選、持股、固定追蹤標的"]
    FP2 --> AI2["Claude 第二次呼叫<br/>10 檔推薦由高到低、持股評估"]
    AI2 --> VAL["檢查 AI 輸出<br/>事實編號、機率、反證與失效條件"]
    VAL --> RPT["週報<br/>reports/日期.md 與 .html（含圖表）"]
    VAL --> JRN["判斷日誌<br/>每個機率判斷存進資料庫"]
    JRN -- "4 週後用還原報酬驗證，結果進下一份事實包" --> DB
```

三個重點：

- **AI 只看事實包，不直接看資料庫。** 程式先把數字算好、寫成有編號的中文事實（例如〔M3〕），AI 的每個說法都要引用編號，`validate` 會檢查編號存在。事實編號的前綴見 README「事實編號」。
- **AI 呼叫兩次，中間夾一次程式篩選。** 第一次只判斷全球情勢；程式依這個判斷替全市場每一檔算分數、挑出候選；第二次才逐檔評估。
- **PTT 預設關閉**（圖上沒畫）。`report --dry-run` 兩次 AI 都不呼叫，候選只用動能與營收排。

## 2. `twanalyst report` 的步驟

對應 `cli.py` 的 `cmd_report`。

```mermaid
flowchart TD
    S0["0. 驗證到期的判斷<br/>journal.score_pending"]
    S1["1. 準備篩選資料<br/>screen.prepare"]
    S2["2. 全球事實包<br/>factpack.build_global<br/>（含產業與題材的市場關注度）"]
    S3["3. AI 第一次呼叫（--dry-run 跳過）<br/>synthesize_global"]
    S4["4. 全市場篩選<br/>screen.run"]
    S5["5. 向 FinMind 補候選股的除權息<br/>補到了就用還原後的股價重篩，最多 2 次"]
    S6["6. 逐檔事實<br/>factpack.add_stocks"]
    S7["7. AI 第二次呼叫（--dry-run 跳過）<br/>synthesize_stocks"]
    S8["8. 檢查 AI 輸出<br/>validate"]
    S9["9. 寫 Markdown → 存進 reports 表 →<br/>記錄判斷（predictions 表）→ 寫 HTML"]
    S0 --> S1 --> S2 --> S3 --> S4 --> S5 --> S6 --> S7 --> S8 --> S9
```

- 第 3 步失敗：不做第 7 步，報告只有資料段落，候選由程式只用動能與營收排出。
- 第 7 步失敗：全球情勢的判斷留在報告裡，沒有逐檔評估，也不記錄判斷。
- 兩種失敗都會存下報告（檔名加 `-ai-failed`），結束碼是 2。
- `reports` 表每一筆都存整包事實（`factpack_json`）與 AI 輸出（`output_json`），所以 `twanalyst render --id N` 可以不呼叫 AI 重新產生網頁版。設定了持股之後，事實包裡會有持股的代號與股數。

## 3. 在哪裡執行

```mermaid
flowchart LR
    subgraph GH["GitHub"]
        CODE["fbiito2/test（公開）<br/>程式與設定範例"]
    end
    subgraph PC["自己的電腦"]
        CLI["twanalyst 指令<br/>手動或系統排程"]
        SQLITE[("data/twanalyst.db<br/>SQLite")]
        CLI --> SQLITE
    end
    subgraph NAS["一直開著的機器，例如 NAS（docker compose）"]
        APP["app 容器<br/>twanalyst schedule"]
        PG[("db 容器<br/>PostgreSQL 16")]
        APP --> PG
    end
    CODE --> CLI
    CODE --> APP
    SQLITE -- "twanalyst db-copy（搬家）" --> PG
```

- 兩種擇一即可：只在自己的電腦用 SQLite，或在 NAS 上用 PostgreSQL 常駐。
- `twanalyst schedule` 依 `config/settings.yaml` 的 `schedule` 執行（台北時間）：週一到週五 08:00、20:00 收證交所與櫃買；週六 09:00 `report --collect`（會呼叫 Claude）；週日 06:00 備份。
- 資料（`data/`）、報告（`reports/`）、個人設定（`config/*.local.yaml`）、`.env` 都不進 git。

## 4. 模組

| 層 | 模組 | 作用 |
|---|---|---|
| 入口 | `cli.py` | 指令：`collect`、`factpack`、`report`、`render`、`attention`、`score`、`status`、`db-copy`、`backup`、`schedule` |
| | `schedule.py` | 常駐排程：依台北時間定時跑收集、週報、備份 |
| | `collect.py` | 依序執行各來源；單一來源失敗不影響其他來源，結果記在 `runs` 表 |
| 收集 | `sources/twse.py`、`sources/tpex.py` | 證交所、櫃買中心 OpenAPI（當日快照） |
| | `sources/finmind.py` | 歷史股價、除權息／分割／減資參考價、大盤法人與融資 |
| | `sources/fred.py`、`sources/gpr.py` | 美國利率與總經序列、地緣政治風險指數 |
| | `sources/gdelt.py` | 新聞主題的熱度、語氣與代表性標題（主題定義在 `config/themes.yaml`） |
| | `sources/polymarket.py` | 預測市場的「是」機率 |
| | `sources/ptt.py` | 看板提及次數（預設關閉） |
| | `universe.py` | 全市場篩選名單（成交金額前 N 檔）與它們的歷史股價 |
| | `http.py`、`dates.py` | 共用 HTTP 客戶端（請求間隔、重試）；日期格式轉換 |
| 儲存 | `store.py`、`pg.py` | 資料表定義與讀寫；PostgreSQL 包成和 SQLite 相同的用法 |
| 統計 | `signals.py` | 把原始序列整理成「這週發生了什麼變化」 |
| | `prices.py` | 還原除權息後的日報酬、週資料與基準率 |
| | `sensitivity.py` | 用歷史週資料檢驗曝險假設（標的報酬對因子變化的迴歸） |
| | `screen.py` | 全市場篩選：把對全球情勢的判斷換成每一檔的分數，挑出候選 |
| | `attention.py` | 市場關注度：成交是否往某個產業或題材集中、從哪一天開始 |
| | `holdings.py` | 持股的市值、未實現損益、參考價位 |
| | `progress.py` | 資料累積進度與漏收的交易日 |
| AI | `factpack.py` | 事實包：把統計量寫成有編號的中文事實，並保留結構化資料給報告用 |
| | `synthesize.py` | 呼叫 Claude（結構化輸出），處理拒答、截斷與伺服器端備援 |
| | `validate.py` | 檢查 AI 輸出：編號存在、標的在清單內、機率合理、每檔有反證與失效條件 |
| 輸出 | `report.py` | 把事實包與 AI 輸出組成 Markdown 週報 |
| | `charts.py`、`webpage.py` | 圖表與單一檔案的 HTML 網頁版（不連外） |
| 驗證 | `journal.py` | 記錄每次的機率判斷，期滿後算 Brier 分數並與基準率比較 |
| 設定 | `config.py`、`context.py` | 讀 `config/*.yaml`（可用 `*.local.yaml` 覆蓋）；執行時的共用物件 |

## 5. 資料表

| 表 | 內容 | 誰寫入 |
|---|---|---|
| `series_obs` | 所有時間序列（來源、序列代號、日期、數值）：FRED、GPR、GDELT 熱度與語氣、Polymarket 機率、大盤成交、櫃買指數、三大法人、融資 | 各來源 |
| `universe_prices` | 全市場上市櫃公司每日收盤價、成交股數、成交金額 | 證交所／櫃買的當日行情；歷史由 `universe.py` 向 FinMind 補 |
| `universe` | 篩選名單：產業、平均成交金額、名次、是否為成員、歷史補到哪一天 | `universe.py` |
| `prices` | 追蹤標的（固定追蹤、持股、還沒驗證的判斷）的完整日價 | FinMind；證交所／櫃買的當日行情 |
| `price_events` | 除權息、分割、面額變更、減資的參考價 | FinMind；證交所／櫃買的除權息預告 |
| `revenue` | 月營收與年增率（也決定哪些代號算上市櫃公司） | 證交所、櫃買 |
| `valuation` | 本益比、殖利率、股價淨值比 | 證交所、櫃買 |
| `disposals` | 處置股票的起訖日 | 證交所、櫃買 |
| `listings` | 掛牌日期 | 證交所、櫃買 |
| `securities` | 代號、名稱、市場，以及上次查除權息的日期 | 當日行情、FinMind |
| `articles` | GDELT 的新聞標題（依主題） | GDELT |
| `pm_markets` | Polymarket 市場的問題、機率、成交量 | Polymarket |
| `runs` | 每次收集的來源、狀態、筆數、訊息 | `collect.py` |
| `reports` | 每份報告的事實包、AI 輸出、token 數、是否為試跑 | `cli.py` |
| `predictions` | 每個機率判斷與期滿後的結果（Brier 分數） | `journal.py` |

## 6. 設定檔

| 檔案 | 內容 |
|---|---|
| `config/settings.yaml` | 模型、資料庫連線、排程、FRED 序列、請求間隔、預測期間、全市場篩選（`universe`、`screen`）、市場關注度（`attention`） |
| `config/watchlist.yaml` | 固定追蹤的標的（預設只有 0050） |
| `config/exposure.yaml` | 傳導變數（因子）與曝險假設 |
| `config/themes.yaml` | GDELT 新聞主題與查詢語法 |
| `config/groups.yaml` | 題材股名單的欄位說明；自己的名單寫在 `groups.local.yaml` |
| `config/holdings.yaml` | 持股的欄位說明；實際持股寫在 `holdings.local.yaml` |

`*.local.yaml` 會覆蓋同名設定（字典逐鍵合併，清單整個取代），不進 git。

## 7. 新聞和「市場何時開始注意」怎麼接

目前有兩條線，接點是題材名單：

- **新聞面**：`themes.yaml` 定義主題與查詢語法，`sources/gdelt.py` 收熱度、語氣與標題，事實包裡是 N（熱度與語氣）和 H（標題）。
- **成交面**：`attention.py` 用 `universe_prices` 的成交金額，算每個官方產業、以及 `groups.local.yaml` 裡每個題材名單有幾檔異常活躍、整組從哪一天開始、最早是哪一檔，事實包裡是 A。
- **接點**：題材名單的 `theme` 欄位填 `themes.yaml` 的主題代號時，報告會把該主題的新聞熱度列在這組的關注度旁邊（`factpack.build_global`）。

還沒有的部分：

- 題材名單要使用者自己提供。程式不會從新聞裡找出新題材，也不會自己整理一個題材有哪些股票。
- 新聞的時間點和成交開始集中的日期，還沒有放在同一條時間軸上比較先後。
- 市場關注度只描述已經發生的成交集中，沒有對後續報酬做過驗證。

要加「從新聞找題材」時，新的收集器只要產生和 `groups.local.yaml` 相同形狀的名單（`key`、`label`、`stocks`、`note`、`theme`），後面的關注度計算、報告與圖表都不用改。
