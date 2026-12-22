# tw-analyst 架構

tw-analyst 用全球的各種因素——情勢、政治、氣候、輿論、流行、科學，財經只是其中一類——來判斷台股：每天收集公開資料，每週用程式篩選全市場，再請 Claude 依有編號的事實寫判斷，4 週後用實際報酬驗證。這份文件說明各部分怎麼接起來；怎麼安裝與使用見 [README](../README.md)。

依據：2026-12-13 加入官方政策聲明、全球事件與非財經新聞主題之後的原始碼（`src/twanalyst/`）、`config/settings.yaml` 與 `docker-compose.yml`。

## 1. 整體資料流

```mermaid
flowchart TD
    subgraph SRC["資料來源（twanalyst collect）"]
        TW["證交所、櫃買中心 OpenAPI<br/>全市場當日行情、估值、月營收、<br/>處置股、上櫃三大法人"]
        FM["FinMind<br/>歷史股價、除權息、<br/>大盤法人與融資"]
        MAC["FinMind、紐約聯準銀行、美國勞工統計局、<br/>policyuncertainty.com、聯準會理事會、<br/>GPR、國發會、NOAA<br/>美國利率與總經、地緣政治風險、<br/>政策不確定性與傳染病等新聞指數、<br/>國內景氣指標、聖嬰指數"]
        NEWS["GDELT<br/>20 個全球新聞主題的熱度、語氣、標題<br/>（財經 10 個；政治、戰爭、天災、疫情、<br/>輿論、流行、科學 10 個）"]
        OFF["聯準會、中央銀行<br/>FOMC 聲明、利率預測、<br/>理監事會議決議（原文）"]
        EVT["USGS、GDACS、WHO、arXiv<br/>地震、災害警報、疫情通報、<br/>論文篇數"]
        TWN["中央社 RSS、個股新聞（FinMind）、重大訊息、PTT<br/>台灣新聞標題、公司公告、<br/>股票板篇數（只存計數）"]
        PM["Polymarket<br/>預測市場機率<br/>（台灣的網路上被 DNS 封鎖，收不到）"]
    end
    DB[("資料庫<br/>SQLite 或 PostgreSQL")]
    TW --> DB
    FM --> DB
    MAC --> DB
    NEWS --> DB
    OFF --> DB
    EVT --> DB
    TWN --> DB
    PM --> DB

    DB --> CALC["統計（不呼叫 AI）<br/>週變化、還原報酬、基準率、因子敏感度、<br/>市場關注度、持股市值、新聞提到哪些股票"]
    CALC --> FP1["全球事實包<br/>有編號的中文事實"]
    FP1 --> AI1["Claude 第一次呼叫<br/>全球情勢、因子方向、產業傾向、<br/>新聞對個股是利多或利空"]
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
- **篩選的總分有五項**：總經契合（因子情境 × 歷史反應）、產業傾向、個股新聞（AI 依新聞與公告對個股的看法，必須引用那檔股票自己的事實）、12 週動能、營收成長，權重 0.32／0.16／0.2／0.16／0.16（起始值，還沒驗證）。`report --dry-run` 兩次 AI 都不呼叫，候選只用動能與營收排。
- **PTT 只存計數**：2026-12-11 起開啟，只讀看板索引頁，AI 只看得到「某檔股票被標題提到幾篇」，看不到標題。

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
- `twanalyst schedule` 依 `config/settings.yaml` 的 `schedule` 執行（台北時間）：週一到週五 08:00、20:00 收證交所與櫃買；每天偶數整點收中央社 RSS 與重大訊息；每天奇數整點收 GDELT（每次最多 20 分鐘，從最久沒更新的主題收起）；每天 07:30、19:30 收官方聲明與全球事件；每天 07:45、15:40 收個股新聞標題（下午那次補漏）；每天 08:30、20:30 收 PTT 計數；週六 09:00 `report --collect`（會呼叫 Claude，先收集全部來源）；週日 06:00 備份。同一時間到的工作一個接一個跑；每個工作最多跑 `job_timeout_minutes` 分鐘（預設 180），超過就中止，後面的工作不會被擋住。
- 資料（`data/`）、報告（`reports/`）、個人設定（`config/*.local.yaml`）、`.env` 都不進 git。

## 4. 模組

| 層 | 模組 | 作用 |
|---|---|---|
| 入口 | `cli.py` | 指令：`collect`、`factpack`、`report`、`render`、`attention`、`score`、`status`、`db-copy`、`backup`、`schedule` |
| | `schedule.py` | 常駐排程：依台北時間定時跑收集、週報、備份 |
| | `collect.py` | 依序執行各來源；單一來源失敗不影響其他來源，結果記在 `runs` 表 |
| 收集 | `sources/twse.py`、`sources/tpex.py` | 證交所、櫃買中心 OpenAPI（當日快照） |
| | `sources/finmind.py` | 歷史股價、除權息／分割／減資參考價、大盤法人與融資 |
| | `sources/macro.py`（向 `finmind.py`、`nyfed.py`、`bls.py`、`epu.py`、`frb.py` 收）、`sources/gpr.py` | 美國與全球的利率、指數、物價、就業、新聞指數（`settings.yaml` 的 `macro_series`；2026-12-21 起取代 FRED）、地緣政治風險指數 |
| | `sources/ndc.py`、`sources/noaa.py` | 國發會景氣指標及燈號（月）、NOAA 聖嬰指數 ONI（月） |
| | `sources/gdelt.py` | 新聞主題的熱度、語氣與代表性標題（主題定義在 `config/themes.yaml`）。大部分請求會被限流：每個「主題 × 新聞量／標題／語氣」是一個請求，從最久沒更新的收起，被擋的排到後面再試，到時間上限為止；成功之後也等一下再送，今天收到過的不每一輪重問（2026-12-21 起，成功的請求記在 `fetch_log` 表） |
| | `sources/cna.py`、`sources/mops.py` | 中央社 RSS 的標題與導言；上市櫃重大訊息（證交所、櫃買 OpenAPI，只給最近一個發言日） |
| | `sources/stocknews.py` | 每檔股票前一天的新聞標題（FinMind `TaiwanStockNews`，一個請求是一檔的一天，約 550 個；UTC 的一天過了 23.5 小時才收，最後十幾分鐘的不補；收過的記在 `fetch_log`，額度不夠時下次接著收，最近的一天、成交金額大的先；排程裡的週報開始前一小時到開始後三小時不收，收全部來源時留 100 個請求給候選股的除權息，也不等額度恢復） |
| | `sources/fed.py`、`sources/cbc.py` | 聯準會的 FOMC 聲明全文、經濟預測中位數、新聞稿標題；中央銀行的理監事會議決議全文、新聞稿標題 |
| | `sources/usgs.py`、`sources/gdacs.py`、`sources/who.py`、`sources/arxiv.py` | 地震（台灣周邊規模 5 以上、全球 6.5 以上）、橘色以上的災害警報、WHO 疫情通報的標題、五個科學分類的論文篇數 |
| | `sources/polymarket.py` | 預測市場的「是」機率（台灣的 DNS 把它的 API 導到封鎖頁；收不到時把原因寫進收集紀錄，不繞過） |
| | `sources/ptt.py` | 股票板每天的篇數、各股票被標題提到的篇數（只存計數） |
| | `universe.py` | 全市場篩選名單（成交金額前 N 檔）與它們的歷史股價 |
| | `http.py`、`dates.py` | 共用 HTTP 客戶端（請求間隔、重試）；日期格式轉換 |
| 儲存 | `store.py`、`pg.py` | 資料表定義與讀寫；PostgreSQL 包成和 SQLite 相同的用法 |
| 統計 | `signals.py` | 把原始序列整理成「這週發生了什麼變化」 |
| | `prices.py` | 還原除權息後的日報酬、週資料與基準率 |
| | `sensitivity.py` | 用歷史週資料檢驗曝險假設（標的報酬對因子變化的迴歸） |
| | `screen.py` | 全市場篩選：把對全球情勢的判斷換成每一檔的分數，挑出候選 |
| | `attention.py` | 市場關注度：成交是否往某個產業或題材集中、從哪一天開始 |
| | `stocknews.py` | 個股新聞標題的整理（讀的時候才做，規則改了不必重收）：濾掉論壇、個股頁面、排行、大盤整理與只報漲跌的；標題不是在講那家公司的不算（`news.StockMatcher.about`：拿掉名稱較長的別家公司與 `news.name_traps` 之後，它的簡稱還像獨立的一個詞，或標題有講到原因）；36 小時內同一件事合成一件並記有幾家報導；有講到原因或事件的排前面 |
| | `news.py` | 新聞輿論：標題比對股票名稱（兩個字的簡稱要像獨立的一個詞）、例行公告過濾、中央社／重大訊息（主旨＋「說明」欄摘錄）／PTT 的事實，以及每檔股票有哪些事實（AI 表態時必須引用） |
| | `world.py` | 官方政策聲明（M 事實）與全球事件（G 事實）：聯準會、中央銀行、地震、災害警報、疫情通報、論文篇數；來源從來沒收成功過就不產生事實、改寫進警示 |
| | `domains.py` | 七個面向（財經、政治、天災與氣候、疫情、輿論、流行、科學與技術）：把每筆全球事實歸到一類（`index`），以及 AI 對某一類的判讀有沒有出現在產業傾向與因子展望裡（`reached`） |
| | `holdings.py` | 持股的市值、未實現損益、參考價位 |
| | `progress.py` | 資料累積進度與漏收的交易日 |
| AI | `factpack.py` | 事實包：把統計量寫成有編號的中文事實，並保留結構化資料給報告用 |
| | `synthesize.py` | 呼叫 Claude（結構化輸出），處理拒答、截斷與伺服器端備援；每次呼叫有總時限（`ai_call_timeout_minutes`），失敗的呼叫也記下用量與費用 |
| | `validate.py` | 檢查 AI 輸出：編號存在、標的在清單內、機率合理、每檔有反證與失效條件；數字在引用的事實裡找不到時（不分正負號）列為警示，並指出其實在哪一筆事實 |
| 輸出 | `report.py` | 把事實包與 AI 輸出組成 Markdown 週報 |
| | `charts.py`、`webpage.py` | 圖表與單一檔案的 HTML 網頁版（不連外） |
| 驗證 | `journal.py` | 記錄每次的機率判斷，期滿後算 Brier 分數並與基準率比較 |
| | `weights.py` | 權重檢討：存每份正式週報的整份篩選分數，期滿後算每一項分數高的股票是不是真的比較好；期滿週數每累積 13 週，週報多一節「權重檢討」（只提示、不改權重） |
| 設定 | `config.py`、`context.py` | 讀 `config/*.yaml`（可用 `*.local.yaml` 覆蓋）；執行時的共用物件 |

## 5. 資料表

| 表 | 內容 | 誰寫入 |
|---|---|---|
| `series_obs` | 所有時間序列（來源、序列代號、日期、數值）：總經序列（來源是 finmind／nyfed／bls／epu／frb；`fred` 的列是 2026-12-21 以前收的，已經不讀）、GPR、國發會、NOAA、GDELT 熱度與語氣、PTT 篇數、Polymarket 機率、arXiv 論文篇數、大盤成交、櫃買指數、三大法人、融資 | 各來源 |
| `universe_prices` | 全市場上市櫃公司每日收盤價、成交股數、成交金額 | 證交所／櫃買的當日行情；歷史由 `universe.py` 向 FinMind 補 |
| `universe` | 篩選名單：產業、平均成交金額、名次、是否為成員、歷史補到哪一天 | `universe.py` |
| `prices` | 追蹤標的（固定追蹤、持股、還沒驗證的判斷）的完整日價 | FinMind；證交所／櫃買的當日行情 |
| `price_events` | 除權息、分割、面額變更、減資的參考價 | FinMind；證交所／櫃買的除權息預告 |
| `revenue` | 月營收與年增率（也決定哪些代號算上市櫃公司） | 證交所、櫃買 |
| `valuation` | 本益比、殖利率、股價淨值比 | 證交所、櫃買 |
| `disposals` | 處置股票的起訖日 | 證交所、櫃買 |
| `listings` | 掛牌日期 | 證交所、櫃買 |
| `securities` | 代號、名稱、市場，以及上次查除權息的日期 | 當日行情、FinMind |
| `articles` | 標題與短文，用 `theme` 欄分來源：GDELT（依主題）、中央社（`cna`，另存分類與導言）、聯準會（`fed`，聲明全文與預測中位數存在 `summary`）、中央銀行（`cbc`，決議全文）、地震（`usgs`）、災害警報（`gdacs`）、疫情通報（`who`） | GDELT、中央社、聯準會、中央銀行、USGS、GDACS、WHO |
| `announcements` | 上市櫃重大訊息（代號、發言日期與時間、主旨、說明） | 證交所、櫃買 |
| `stock_news` | 個股新聞標題（代號、UTC 發布時間、標題、媒體、連結），留 `stocknews.keep_days` 天；論壇貼文不存 | FinMind |
| `pm_markets` | Polymarket 市場的問題、機率、成交量 | Polymarket |
| `runs` | 每次收集的來源、狀態、筆數、訊息 | `collect.py` |
| `reports` | 每份報告的事實包、AI 輸出、token 數、是否為試跑 | `cli.py` |
| `predictions` | 每個機率判斷與期滿後的結果（Brier 分數） | `journal.py` |
| `screen_scores` | 每份正式週報的整份篩選：每檔的名次、五項分數、總分，期滿後補上之後的還原報酬 | `weights.py` |

## 6. 設定檔

| 檔案 | 內容 |
|---|---|
| `config/settings.yaml` | 模型、資料庫連線、排程、總經序列（`macro_series`）、請求間隔、預測期間、全市場篩選（`universe`、`screen`）、市場關注度（`attention`）、新聞輿論事實（`news`、`ptt`、`cna`、`gdelt`） |
| `config/watchlist.yaml` | 固定追蹤的標的（預設只有 0050） |
| `config/exposure.yaml` | 傳導變數（因子）與曝險假設 |
| `config/themes.yaml` | GDELT 新聞主題與查詢語法 |
| `config/groups.yaml` | 題材股名單的欄位說明；自己的名單寫在 `groups.local.yaml` |
| `config/holdings.yaml` | 持股的欄位說明；實際持股寫在 `holdings.local.yaml` |

`*.local.yaml` 會覆蓋同名設定（字典逐鍵合併，清單整個取代），不進 git。

## 7. 新聞和「市場何時開始注意」怎麼接

目前有三條線：

- **個股新聞（2026-12-11 加入，進篩選分數）**：`news.py` 用篩選名單、追蹤標的與持股的簡稱與代號，比對最近 7 天的中央社標題、重大訊息與 PTT 計數，寫成 N（中央社總覽）、H（標題）、B（非例行公告）、R（PTT 篇數）事實，並記下每檔股票有哪些事實。2026-12-22 起多了各家媒體的個股新聞標題（C 事實，`stocknews.py`）：第一次呼叫列最多 60 檔、每檔 3 件（`factpack.news_order` 決定先給誰：用上一份正式週報的判斷試算、名次在前的，再來是成交異常活躍的）；第二次呼叫把候選、持股、固定追蹤補到每檔 6 件，它們自己的重大訊息在第一次被名額擠掉的也補上（公司的澄清公告多半只有一則）。第一次呼叫時 AI 可以對這些股票表態（利多／利空 × 信心），每個表態都要引用那檔股票自己的事實，`screen.outlook_from` 只收有引用的，換成總分裡的「個股新聞」一項；`validate` 也會檢查。
- **新聞面（全球主題）**：`themes.yaml` 定義主題與查詢語法，`sources/gdelt.py` 收熱度、語氣與標題，事實包裡是 N（熱度與語氣）和 H（標題）。GDELT 會限流，所以另有一筆 N 事實「[GDELT] 收集狀況」列出哪些主題沒有資料或資料舊，週報也照樣列出：沒有資料不能被讀成沒有事。
- **不只財經（2026-12-13 加入）**：使用者要的是用全球的政治、氣候、輿論、流行、科學等各種因素判斷台股。接法有兩種：
  - 進「總經契合」的因子（`exposure.yaml`）：全球經濟政策不確定性、股市波動新聞指數的貿易政策／選舉與治理／傳染病四個（policyuncertainty.com）。月指數下個月才公布，用 `lag_days` 把日期往後移到實際知道的那一週。
  - 交給 AI 的事實：聯準會與中央銀行的聲明原文（M）、地震／災害警報／疫情通報／論文篇數（G）、GDELT 的 10 個非財經主題（N、H）、中央社用非財經關鍵詞選到的標題（H）。第一次呼叫的提示詞（`synthesize.GLOBAL_RULES` 第 13 條）要求 AI 把這幾類逐一看過，有明確傳導路徑的才寫進情境、傳導、因子展望與產業傾向——這三張表再進篩選分數。
  - 最弱的是「流行」：只有 GDELT 的一個主題。維基百科瀏覽量與 Google Trends 還沒有接（前者要在請求裡放聯絡方式，後者要申請）。
- **七類都要交代（各面向的判讀，2026-12-13 加入）**：多收資料之後，AI 還是可以只挑財經的寫，原本的輸出格式與檢查都發現不了。所以：
  1. `domains.index` 把每筆全球事實歸到一個面向，放在事實包的 `sections["domains"]`；第一次呼叫的輸入多一個 `domains`（每一類有哪些事實編號）。
  2. 第一次呼叫的輸出多一張必填的 `domain_reads`：七類各一筆（判讀是「有明確影響／沒有明確影響／沒有資料」、看到什麼、怎麼傳到台股、方向、信心、影響到的產業與因子、引用的事實），提示詞第 14 條。
  3. `validate`：少一類、有事實卻說沒有資料、沒有引用那一類的事實 → 錯誤；判讀有影響卻沒有出現在產業傾向或因子展望裡 → 警示（那一類沒有進篩選分數）。
  4. 週報多一段「各面向的判讀」，最後一欄由 `domains.reached` 比對出「進篩選分數的地方」；第二次呼叫也看得到這張表。
  這張表本身不直接算分數：分數還是來自因子展望、產業傾向與個股新聞三張表。它做的是讓每一類的推導看得到、漏掉的抓得到。
- **輸出格式定義有大小上限（2026-12-13 實測）**：API 把輸出格式（JSON Schema）編譯成文法，太大就整個請求拒絕（HTTP 400「The compiled grammar is too large」），那一步等於失敗。文件只說有上限、沒有給數字；當天用 `claude-fable-5-2` 送了 26 份定義實測，結果都符合「**欄位數＋陣列數 ≤ 63**」（和 enum 有幾個值無關）。加了 `domain_reads` 之後是 49＋19＝68，第一份用它跑的週報因此沒有產生出來。現在的做法（`synthesize.py`，說明在 `GLOBAL_LEVELS` 上面）：
  1. 內容只是一串名稱或條列的欄位（各面向判讀影響到的產業與因子、情境的觸發指標、傳導路徑的受影響產業、資料缺口）在定義裡寫成文字（用頓號隔開，或一項一行），收到後由 `normalize_output` 拆回清單——檢查、篩選、報告和資料庫裡存的形狀都和以前一樣。第一次呼叫現在是 49＋14＝63，剛好在上限；第二次呼叫 34＋13＝47。
  2. API 還是說太大時，`request_any` 自動改送下一級：更精簡的（事實編號也寫成文字，49＋7＝56，內容一樣完整）→ 最精簡的（沒有各面向判讀，至少週報出得來）。被拒絕的請求 0.3 秒就回來、不計費；改用了哪一級會寫在報告的警示裡。
  3. `tests/test_synthesize_validate.py` 會算定義的大小：之後加欄位超過 63，測試先擋下來。這個數字是量出來的，API 之後可能改。
- **成交面**：`attention.py` 用 `universe_prices` 的成交金額，算每個官方產業、以及 `groups.local.yaml` 裡每個題材名單有幾檔異常活躍、整組從哪一天開始、最早是哪一檔，事實包裡是 A。
- **接點**：題材名單的 `theme` 欄位填 `themes.yaml` 的主題代號時，報告會把該主題的新聞熱度列在這組的關注度旁邊（`factpack.build_global`）。
- **國內景氣與氣候**：國發會的景氣對策信號分數、領先指標、外銷訂單動向指數與 NOAA 的 ONI 是 `exposure.yaml` 的因子（月資料，每週沿用最近一次公布的值），和其他因子一樣進總經契合那一項；事實包裡是 M（最新數值）與 F（因子）。

還沒有的部分：

- 題材名單要使用者自己提供。程式不會從新聞裡找出新題材，也不會自己整理一個題材有哪些股票。
- 新聞的時間點和成交開始集中的日期，還沒有放在同一條時間軸上比較先後。
- 市場關注度只描述已經發生的成交集中，沒有對後續報酬做過驗證。

要加「從新聞找題材」時，新的收集器只要產生和 `groups.local.yaml` 相同形狀的名單（`key`、`label`、`stocks`、`note`、`theme`），後面的關注度計算、報告與圖表都不用改。
