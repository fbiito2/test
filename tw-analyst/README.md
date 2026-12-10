# tw-analyst：全球情勢 × 台股 研究週報

把「全球在發生什麼」和「台股觀察標的」串起來的個人研究工具：

1. **收集**：總經與金融行情（FRED）、地緣政治風險（GPR 指數）、全球新聞熱度與語氣（GDELT，涵蓋 65 種語言的媒體）、預測市場機率（Polymarket）、台股行情與基本面（證交所／櫃買中心 OpenAPI，選用 FinMind）。
2. **整理成事實包**：每個統計量都是一筆有編號的中文事實（例如 `M3`、`N2`、`S5`），附上變化幅度、z 值、歷史百分位。
3. **AI 彙整**：每週呼叫一次 Claude，用固定的 JSON 結構輸出：全球情勢、本週變化、三個情境與機率、「全球 → 台股」傳導路徑、每檔標的 4 週上漲機率與正反證據。每個論點都必須引用事實編號。
4. **自動檢查**：引用的編號是否存在、情境機率加總、每檔是否都有反方證據與失效條件、數字是否出現在引用的事實中。
5. **驗證**：每個機率判斷都會記錄下來，4 週後用還原報酬自動驗證，計算 Brier 分數並與「基準率」比較。用一段時間後就知道這套東西到底有沒有用。

> 這是自用的研究工具，不是投資建議，也不下單。請勿收費分享報告內容（見文末「法規提醒」）。

## 快速開始

這是在你自己電腦上執行的命令列程式，不需要架網站。設定好排程後，它每個交易日收集資料，每週在 `reports/` 產生一份週報，同一份內容有兩個檔案：含圖表的網頁版（例如 `reports/2026-12-12.html`，用瀏覽器直接打開，不需要網路）和 Markdown（`reports/2026-12-12.md`，用 VS Code 的 Ctrl+Shift+V 預覽或任何 Markdown 檢視器打開）。想讓它在 NAS 上一直執行（PostgreSQL＋內建排程），見「[在 Synology NAS 上常駐執行](#在-synology-nas-上常駐執行)」。

**1. 取得程式碼**（目前在 `claude/awesome-noether-tf3x9u` 分支，還沒合併到 master）

```bash
git clone -b claude/awesome-noether-tf3x9u https://github.com/fbiito2/test.git
cd test/tw-analyst
```

**2. 安裝**（需要 Python 3.11 以上）

```powershell
# Windows（PowerShell）；找不到 python 時改用 py
python -m venv .venv
.venv\Scripts\python -m pip install -e ".[dev]"
```

```bash
# macOS／Linux
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"
```

**3. 設定 Claude（只要做一次）**

- 憑證（擇一）：`ant auth login`（安裝方式見下方「Claude API 憑證」），或在 [Console](https://platform.claude.com/settings/keys) 建立 API 金鑰後設定環境變數 `ANTHROPIC_API_KEY`。金鑰只在要跑 tw-analyst 的終端機視窗設定（PowerShell：`$env:ANTHROPIC_API_KEY = "<金鑰>"`，關掉視窗就失效）。不建議用 `setx` 設成永久變數：之後開的每個程式都會讀到它，也會蓋過 `ant auth login` 的登入。
- 建立 `config/settings.local.yaml`（不會進 git），寫入模型 ID 與單價：

  ```yaml
  model: "<模型 ID>"
  pricing_usd_per_mtok: {input: <輸入單價>, output: <輸出單價>}
  ```

**4. 個股歷史從哪來：二選一**

- **不用 FinMind**（只用證交所／櫃買中心 OpenAPI）：OpenAPI 每次只給當天的資料，歷史要靠每天收集慢慢累積，所以第 5 步要多一個「每個交易日收集」的排程。前幾週的報告裡，報酬、基準率與歷史檢驗會是空的，隨資料累積陸續出現（時間表見「[不用 FinMind：每天收集、慢慢累積](#不用-finmind每天收集慢慢累積)」）。
- **用 FinMind**：設定 token 後，第一次會從 2019 年起補齊歷史（額度用完時，下次執行會接著補）。Windows 用 `setx FINMIND_TOKEN "<token>"`；macOS／Linux 在 `~/.zshrc` 或 `~/.bashrc` 加上 `export FINMIND_TOKEN="<token>"`。

**5. 先手動跑一次，再設定排程**

```powershell
.venv\Scripts\twanalyst report --collect      # Windows
```

```bash
.venv/bin/twanalyst report --collect          # macOS／Linux
```

先收集資料、再呼叫 Claude，最後一行會印出報告檔案的路徑。想先不花 API 費用看看資料：先跑 `collect`、再跑 `report --dry-run`（前面一樣加 `.venv\Scripts\twanalyst` 或 `.venv/bin/twanalyst`），會產生只有資料、沒有 AI 段落的報告。

接著設定排程（指令見「[排程](#排程)」）：

- 每週一次 `report --collect`（例如週六早上）。
- 另外每個交易日跑兩次 `collect --only twse,tpex`（例如 08:00 與 20:00）。不用 FinMind 時一定要設，個股價格只能這樣累積。
- 隨時可以用 `twanalyst status` 看資料累積到哪裡、有沒有漏收的交易日。

**怎麼讀週報**：先看「一句話總結」與「本週主要變化」，再看三個情境的機率、「全球 → 台股 傳導路徑」，最後看每檔標的的上漲機率和基準率差多少、反方證據與失效條件。〔M3〕這類編號連到報告最後的事實原文，可以核對 AI 的每個說法。第一批判斷 4 週後期滿，之後「過往判斷驗證」會累積 AI 的機率準不準（還沒有基準率時和 0.5 比較，有了之後和基準率比較）。

## 為什麼國際情勢要接到台股

台股（尤其權值股）跟全球的連動很直接：美股科技股、美債殖利率、美元與新台幣、油價、地緣風險、外資流向，以及 AI 與半導體需求。本工具在 `config/exposure.yaml` 寫下每檔標的對這些「傳導變數」的**曝險假設**（例如「那斯達克上漲 → 台積電上漲」），再用歷史週資料（最多約 3 年）檢驗每個假設，結果放進事實包。AI 必須說明全球變化經由哪個變數影響哪檔標的；與歷史資料相反的假設不能當主要論點。

## 資料來源

| 來源 | 內容 | 需要什麼 | 條款重點 |
|---|---|---|---|
| [FRED](https://fred.stlouisfed.org/) | 美債 10 年／2 年殖利率與利差、聯邦基金利率、VIX、那斯達克、布蘭特油價、美元指數、新台幣匯率、美國經濟政策不確定性、CPI、失業率、非農就業、工業生產 | 不需金鑰 | 註明出處；部分序列有著作權，分享前請看各序列的說明 |
| [GPR 指數](https://www.matteoiacoviello.com/gpr.htm) | 全球地緣政治風險日指數、月指數，台灣／中國／美國國別指數 | 不需金鑰 | Creative Commons BY，需引用論文（見文末） |
| [GDELT DOC 2.0](https://blog.gdeltproject.org/gdelt-doc-2-0-api-debuts/) | 各新聞主題的每日篇數、占比、語氣與代表性標題 | 不需金鑰 | 每 5 秒最多 1 次請求（本工具用 6 秒） |
| [Polymarket](https://docs.polymarket.com/) | 與台灣、利率、關稅、衰退、半導體相關的預測市場機率 | 不需金鑰 | 只讀取公開市場資料 |
| [證交所 OpenAPI](https://openapi.twse.com.tw/) | 上市個股收盤（當日快照）、加權指數與成交金額、本益比／殖利率／淨值比、月營收、除權息預告 | 不需金鑰 | 政府資料開放授權條款，需註明出處 |
| [櫃買中心 OpenAPI](https://www.tpex.org.tw/openapi/) | 上櫃收盤（含次日參考價）、櫃買指數、上櫃三大法人、月營收、本益比、除權息參考價 | 不需金鑰 | 政府資料開放授權條款，需註明出處 |
| [FinMind](https://finmindtrade.com/)（選用） | 完整歷史日價、除權息／分割／面額變更／減資參考價、含息報酬指數、上市三大法人、融資餘額 | 自己的 token | 僅供研究參考，**不得轉散布原始資料** |
| PTT（選用，預設關閉） | Stock 板每日發文數、各標的標題被提及次數 | 無 | 見下方說明 |

幾個刻意的設計：

- **證交所、櫃買中心只用 OpenAPI。** 兩個網站的使用條款都禁止以爬蟲等自動化方式下載網站資料，政府資料開放平台上的資料除外。請不要加上抓取一般網頁的程式。
- **FinMind 是選用的。** 證交所與櫃買中心的 OpenAPI 只提供「當日快照」，沒有歷史資料；沒有 FinMind 時，歷史要靠每天執行 `collect` 慢慢累積，曝險假設的歷史檢驗與基準率要累積約一年的週資料才會出現（見「[不用 FinMind](#不用-finmind每天收集慢慢累積)」）。另外，證交所 OpenAPI 沒有附日期的三大法人總表，所以本工具的上市三大法人買賣超與融資餘額只來自 FinMind。到 FinMind 官網註冊即可取得 token。
- **PTT 預設關閉。** PTT 的 [robots.txt](https://www.ptt.cc/robots.txt) 有內容使用聲明（Content-Signal，例如 `ai-train=no`），並封鎖多個 AI 爬蟲。若你閱讀後決定啟用（`settings.local.yaml` 設 `ptt: {enabled: true}`），本工具只讀看板索引頁、只儲存每日計數，不保存也不把標題或內文交給 AI。
- **全球社群媒體（X、Reddit 等）目前沒有納入**（需要另外申請各平台的 API 並遵守其條款）。全球「風向」目前由 GDELT 的新聞報導量與語氣，以及 Polymarket 的市場機率代表。

## 安裝

需要 Python 3.11 以上。

```bash
cd tw-analyst
python -m venv .venv
source .venv/bin/activate          # Windows：.venv\Scripts\activate
pip install -e ".[dev]"
```

要用 PostgreSQL 時改成 `pip install -e ".[dev,postgres]"`（見「[資料庫](#資料庫sqlite-或-postgresql)」）。

## 設定

設定檔在 `config/`：

| 檔案 | 內容 |
|---|---|
| `settings.yaml` | 模型、資料庫連線、常駐排程、FRED 序列、各來源的請求間隔、預測期間（4 週）、中性區間等 |
| `watchlist.yaml` | 觀察標的（代號一定要加引號，例如 `"0050"`，否則 YAML 會把它讀成數字） |
| `themes.yaml` | GDELT 新聞主題與查詢語法 |
| `exposure.yaml` | 傳導變數（因子）與每檔標的的曝險假設 |

**自己的設定請寫在 `*.local.yaml`**（例如 `config/watchlist.local.yaml`）。它會覆蓋同名設定：字典逐鍵合併，清單整個取代。`*.local.yaml` 已列在 `.gitignore`。這個 repo 是公開的，你的持股或觀察清單不要寫進會被 commit 的檔案。

### Claude API 憑證

建議用瀏覽器登入（Claude Console 帳號，與 claude.ai 帳號是分開的；不需要建立 API 金鑰，用量計入你選的 Console 組織）：

```bash
ant auth login       # 或設定環境變數 ANTHROPIC_API_KEY
ant auth status      # 確認登入狀態
```

安裝 `ant`：macOS 用 `brew install anthropics/tap/ant`；有 Go 的話 `go install github.com/anthropics/anthropic-cli/v2/cmd/ant@latest`；Linux／WSL 請照 [官方 CLI 快速入門](https://platform.claude.com/docs/en/cli-sdks-libraries/cli/quickstart)；Windows 官方文件沒有原生安裝方式，可用 WSL、`go install`，或從 [GitHub Releases](https://github.com/anthropics/anthropic-cli/releases) 下載 Windows 版 zip。也可以改用 API 金鑰（在 [Console](https://platform.claude.com/settings/keys) 建立）並設定 `ANTHROPIC_API_KEY`。

**限制花費（建議）**：在 [Console](https://platform.claude.com) 為本工具另建一個工作區（workspace），設定每月花費上限，金鑰從這個工作區建立（放在 NAS 上的金鑰尤其建議這樣做）。達到上限時 API 會拒絕請求，週報會存成 `-ai-failed` 並寫明原因。整個組織的上限在 [Spend limits](https://platform.claude.com/spending/spend-limits) 設定。

> 如果你在同一台電腦也用 Claude Code：當 Claude Code 提示它自己的登入即將到期或已失效時，請先在 Claude Code 執行 `/login`，否則它可能改用 `ant auth login` 的登入，費用會計入 Console 組織。

### 模型與價格

模型 ID 不寫在 repo 裡。擇一設定：

```bash
export TWANALYST_MODEL="<模型 ID>"        # 優先
```

或在 `config/settings.local.yaml`：

```yaml
model: "<模型 ID>"
effort: high                 # low | medium | high | xhigh | max
pricing_usd_per_mtok: {input: <輸入單價>, output: <輸出單價>}   # 每百萬 tokens 美元；不填就只顯示 token 數
```

可用的模型 ID 與價格請看 Anthropic 文件的模型清單與價目表。`use_server_fallback: true`（預設）會在請求中加上 `fallbacks: "default"`：如果請求被模型的安全分類器拒絕，伺服器會依拒絕類別改用 Anthropic 建議的備援模型重跑，而不是直接回傳拒答。發生時報告開頭會註明實際使用的模型（備援模型的單價可能不同）。

### FinMind（選用）

```bash
export FINMIND_TOKEN="<你的 token>"
```

第一次會從 `finmind.backfill_start`（預設 2019-01-01）補齊歷史，之後只抓新資料。超過額度（HTTP 402）時本次收集會停止，下次再補；4xx 錯誤不會重試。FinMind 每週日 00:00–03:00 維護，排程請避開。

## 使用

```bash
twanalyst collect                    # 收集全部來源（第一次較久；GDELT 每 6 秒才能請求一次）
twanalyst collect --only fred,gpr    # 只收集部分來源：fred,gpr,polymarket,twse,tpex,finmind,ptt,gdelt
twanalyst status                     # 各來源狀態、資料累積進度與漏收的交易日、判斷驗證進度
twanalyst factpack --out fp.json     # 輸出 AI 會拿到的事實包
twanalyst report --dry-run           # 不呼叫 AI，只產生資料段落
twanalyst report                     # 呼叫 Claude 產生週報：reports/<日期>.md 與含圖表的 reports/<日期>.html
twanalyst report --collect           # 先收集再產生報告
twanalyst render                     # 不呼叫 AI：用資料庫裡存的最近一份週報重新產生網頁版（--id N 指定哪一份）
twanalyst score                      # 只做到期判斷的驗證
twanalyst db-copy --from 舊.db       # 把另一個資料庫（SQLite 檔或 postgresql:// 網址）匯入目前的資料庫
twanalyst backup                     # 備份成 data/backups/ 裡的 SQLite 檔
twanalyst schedule                   # 常駐執行：依 settings 的 schedule 定時收集、產生週報、備份
```

`report` 每次都會先驗證已到期的判斷。AI 步驟失敗（例如沒有憑證、網路錯誤、模型拒答）時，仍會存下只有資料段落的報告（檔名 `-ai-failed`，開頭寫著失敗原因），並回傳結束碼 2。

### 排程

週報建議每週跑一次，例如週六早上（台股與美股都已收盤）。另外每個交易日收集兩次證交所與櫃買中心的資料：不用 FinMind 時，個股價格只能這樣累積；用 FinMind 時，上櫃三大法人仍只來自櫃買中心的單日快照，一樣要每天收集才會連續（原因與時間見下一節）。重複收集同一天只會覆蓋，不會重複。

**Windows**（PowerShell；`$dir` 改成你的 `tw-analyst` 路徑）：

```powershell
$dir = "C:\path\to\test\tw-analyst"
$exe = "$dir\.venv\Scripts\twanalyst.exe"
$set = New-ScheduledTaskSettingsSet -StartWhenAvailable   # 排定時間過了（例如當時沒開機）仍可啟動

# 每個交易日 08:00、20:00 收集證交所與櫃買中心
$days = "Monday","Tuesday","Wednesday","Thursday","Friday"
$collect = New-ScheduledTaskAction -Execute $exe -Argument "collect --only twse,tpex" -WorkingDirectory $dir
$twice = @(
  $(New-ScheduledTaskTrigger -Weekly -WeeksInterval 1 -DaysOfWeek $days -At 8am),
  $(New-ScheduledTaskTrigger -Weekly -WeeksInterval 1 -DaysOfWeek $days -At 8pm)
)
Register-ScheduledTask -TaskName "twanalyst-collect" -Action $collect -Trigger $twice -Settings $set

# 每週六 09:00 收集全部來源並產生週報
$report = New-ScheduledTaskAction -Execute $exe -Argument "report --collect" -WorkingDirectory $dir
$weekly = New-ScheduledTaskTrigger -Weekly -WeeksInterval 1 -DaysOfWeek Saturday -At 9am
Register-ScheduledTask -TaskName "twanalyst-report" -Action $report -Trigger $weekly -Settings $set
```

排程執行時的輸出不會存下來。要確認有跑，可以先手動觸發一次 `Start-ScheduledTask -TaskName "twanalyst-collect"`，再執行 `twanalyst status` 看「各來源最近一次收集」的時間有沒有更新。週報需要 Claude 憑證：排程中讀不到憑證時，報告會存成 `-ai-failed` 並寫明原因。

**macOS／Linux**（`crontab -e`；`mkdir -p reports` 是因為 `reports/` 不存在時，`>>` 寫不進記錄檔，整行指令都不會執行）：

```cron
0 8,20 * * 1-5  cd /path/to/tw-analyst && mkdir -p reports && .venv/bin/twanalyst collect --only twse,tpex >> reports/collect.log 2>&1
0 9 * * 6       cd /path/to/tw-analyst && mkdir -p reports && .venv/bin/twanalyst report --collect >> reports/cron.log 2>&1
```

電腦沒開機的時間，排程不會執行。用系統排程時，也可以每週加一次 `twanalyst backup`（見「[資料庫](#資料庫sqlite-或-postgresql)」）。

**一直開著的機器（例如 NAS）**：不必設定系統排程，執行 `twanalyst schedule` 即可。它依 `config/settings.yaml` 的 `schedule` 自己定時執行（預設就是上面的收集與週報，另外每週日 06:00 備份），錯過的時間在 1 小時內會補跑。NAS 的做法見「[在 Synology NAS 上常駐執行](#在-synology-nas-上常駐執行)」。

## 資料庫：SQLite 或 PostgreSQL

預設用 SQLite：資料存在 `data/twanalyst.db`，不必另外安裝。要把資料放在另一台機器上（例如 NAS），或讓多台電腦共用同一份資料，改用 PostgreSQL：

1. 安裝驅動：`pip install -e ".[postgres]"`（Windows：`.venv\Scripts\python -m pip install -e ".[postgres]"`）。
2. 設定連線位置（擇一；環境變數優先）：環境變數 `TWANALYST_DATABASE_URL`，或 `config/settings.local.yaml` 的 `database_url`。格式是 `postgresql://帳號@主機:埠/資料庫`，例如 `postgresql://twanalyst@192.168.1.20:5433/twanalyst`。
3. 密碼不要寫進網址或設定檔：用環境變數 `PGPASSWORD`，或 PostgreSQL 的密碼檔（macOS／Linux 是 `~/.pgpass`，權限設成 600；Windows 是 `%APPDATA%\postgresql\pgpass.conf`；每行 `主機:埠:資料庫:帳號:密碼`）。
4. `twanalyst status` 第一行會顯示目前用的資料庫（不含密碼）。資料表在第一次連線時自動建立。

用本 repo 的 `docker-compose.yml`（見下一節）會自動建好資料庫。要在現有的 PostgreSQL 上自己建立，用管理者帳號執行：

```sql
CREATE ROLE twanalyst LOGIN PASSWORD '自己設的密碼';
CREATE DATABASE twanalyst OWNER twanalyst TEMPLATE template0 ENCODING 'UTF8' LC_COLLATE 'C' LC_CTYPE 'C';
```

`LC_COLLATE 'C'` 讓文字依位元組排序，和 SQLite 相同。2026-12-09 用同一份真實資料測試：兩種資料庫產生的事實包與週報相同（只差產生時間）。

**搬家與備份**

```bash
twanalyst db-copy --from data/twanalyst.db   # 把 SQLite 檔的資料匯入目前設定的資料庫（目的必須是空的）
twanalyst db-copy --to 匯出.db                # 把目前的資料庫整個複製成一個 SQLite 檔
twanalyst backup                              # 備份成 data/backups/twanalyst-<日期時間>.db，保留最新 8 個（--keep 可調）
```

`--from`、`--to` 都可以是 SQLite 檔案路徑或 `postgresql://` 網址，沒寫的一邊就是目前設定的資料庫。備份檔是單一的 SQLite 檔，要還原時用 `db-copy --from <備份檔>` 匯入一個空的資料庫。

> 不要把 SQLite 檔放在 NAS 的共用資料夾、再從筆電透過網路開啟：本工具用 SQLite 的 WAL 模式，它要求所有連線都在同一台機器上，不能在網路檔案系統上運作。要共用就用 PostgreSQL。

## 在 Synology NAS 上常駐執行

用本 repo 的 `Dockerfile` 與 `docker-compose.yml`，在 NAS 上跑兩個容器：

- `db`：PostgreSQL 16，資料存在 Docker volume `pgdata`。
- `app`：`twanalyst schedule`，依 `config/settings.yaml` 的 `schedule` 定時執行（台北時間，不受 NAS 時區影響）：週一到週五 08:00、20:00 收集證交所與櫃買中心（容器啟動時也先收一次）、週六 09:00 `report --collect`、週日 06:00 `backup`。每個工作是獨立的子程序，某次失敗只會記在記錄裡，排程照常繼續；錯過的時間在 1 小時內會補跑。

需要 DSM 7.2 以上與 Container Manager（不是每個機型都支援，請查 Synology 的適用機型清單）。2026-12-09 在 x86-64 的 Docker（Engine 29、Compose v5）實測過：建置、資料庫初始化、排程、等待資料庫啟動、匯入、備份、停止容器。**沒有測過的部分**：Container Manager 的操作畫面（以下步驟的介面用語以你的 DSM 為準），以及 ARM 處理器的機型（所需的 Python 套件都有 ARM64 版本）。

**1. 把程式放到 NAS**：例如共用資料夾 `docker` 底下的 `tw-analyst`（`/volume1/docker/tw-analyst`），從筆電把 `tw-analyst` 資料夾複製過去（`.venv` 不必複製）。裡面要有 `data`、`reports` 兩個資料夾，沒有就建立空的。

**2. 建立 `.env`**：把 `.env.example` 複製成同一個資料夾裡的 `.env`，填入：

- `TWANALYST_DB_PASSWORD`：自己設一組長密碼（只在第一次建立資料庫時使用）。
- `ANTHROPIC_API_KEY`：容器裡沒辦法用 `ant auth login` 的瀏覽器登入，要用 API 金鑰；建議為 NAS 另建工作區與金鑰並設定花費上限（見「[Claude API 憑證](#claude-api-憑證)」）。
- `TWANALYST_MODEL`：模型 ID（也可以寫在 `config/settings.local.yaml`）。

**3. 建立專案並啟動**：在 Container Manager 的「專案」新增專案，路徑選這個資料夾，使用資料夾裡的 `docker-compose.yml`（畫面若要求上傳，就上傳這個檔案），建置後啟動。第一次建置會下載基底映像檔與 Python 套件，需要一點時間。

也可以 SSH 登入 NAS（需先在 DSM 控制台開啟 SSH）後執行：

```bash
cd /volume1/docker/tw-analyst
sudo docker compose up -d --build     # 如果系統說沒有 compose 這個指令，改用 sudo docker-compose up -d --build
```

**4. 確認有在跑**：`app` 容器的記錄應該會出現：

```
[排程] 資料庫：PostgreSQL twanalyst@db:5432/twanalyst
[排程] collect：mon、tue、wed、thu、fri 08:00、20:00 → twanalyst collect --only twse,tpex
[排程] report：sat 09:00 → twanalyst report --collect
[排程] backup：sun 06:00 → twanalyst backup
（接著是第一次收集的輸出）
[排程] 下一次：2026-12-10 08:00（台北時間）collect
```

要手動執行指令時，SSH 登入後在專案資料夾執行，例如 `sudo docker compose exec app twanalyst status`、`sudo docker compose exec app twanalyst report --dry-run`。週報寫在 NAS 的 `reports/` 資料夾，從筆電用網路芳鄰打開來讀。

**從筆電搬資料過來**（筆電已經收集過資料才需要）：用下面的步驟取代上面的第 3 步。匯入的目的資料庫必須是空的，而 `app` 一啟動就會開始收集，所以要先匯入、再啟動 `app`。

1. 停掉筆電上的排程，把筆電的 `data/twanalyst.db` 複製到 NAS 專案的 `data/` 資料夾。
2. SSH 登入 NAS，在專案資料夾執行：

   ```bash
   sudo docker compose up -d db                                            # 只啟動資料庫
   sudo docker compose run --rm app db-copy --from /app/data/twanalyst.db  # 匯入
   sudo docker compose up -d --build                                       # 啟動排程
   ```

如果 `app` 已經啟動過，資料庫不是空的，匯入會被拒絕。若 NAS 上還沒有要保留的資料，可以先執行 `sudo docker compose down -v`（**會刪除容器與資料庫裡的全部資料**），再從第 2 步開始。

**之後的維護**

- 改設定：直接改 NAS 上的 `config/*.local.yaml`。收集與週報每次執行都會重新讀設定；`schedule` 只在啟動時讀，改了要重新啟動 `app` 容器。
- 更新程式：替換資料夾裡的程式後重新建置（Container Manager 專案的建置，或 `sudo docker compose up -d --build`）。
- 改 `.env`（例如換 Claude 金鑰或 FinMind token）：執行 `sudo docker compose up -d`，它會用新的值重建容器。容器的環境變數在建立容器時就固定了，`docker restart` 或 `docker compose restart` 都讀不到新值。
- 備份：每週日的 `backup` 寫到 NAS 的 `data/backups/`（保留最新 8 個）。請把這個資料夾納入 NAS 的備份工作（例如 Hyper Backup），或定期複製到別台機器。資料庫本身在 Docker volume 裡，`docker compose down -v` 會把它刪掉。
- 改資料庫密碼：`sudo docker compose exec db psql -U twanalyst -c "ALTER ROLE twanalyst PASSWORD '新密碼'"`，再改 `.env` 的 `TWANALYST_DB_PASSWORD` 並執行 `sudo docker compose up -d`。`.env` 的密碼只在第一次建立資料庫時使用，之後只改 `.env` 不會改到資料庫。
- 從筆電直接連 NAS 的資料庫：把 `docker-compose.yml` 裡 `ports` 兩行的 `#` 拿掉後執行 `sudo docker compose up -d`；筆電安裝 `.[postgres]`，設定 `TWANALYST_DATABASE_URL=postgresql://twanalyst@<NAS 的 IP>:5433/twanalyst` 與 `PGPASSWORD`。

**排解問題**

| 記錄裡看到 | 原因與處理 |
|---|---|
| `db`：`Database is uninitialized and superuser password is not specified.` | 沒讀到 `.env`，或 `TWANALYST_DB_PASSWORD` 是空的。確認 `.env` 和 `docker-compose.yml` 在同一個資料夾 |
| `app`：一直出現「等待資料庫」 | `db` 沒有正常啟動，看 `db` 的記錄。等了 3 分鐘仍連不上時 `app` 會結束，由 Docker 重新啟動 |
| `app`：`設定錯誤：settings 的 schedule …` | `schedule` 寫錯（例如時間沒加引號），改好後重新啟動 `app` |
| 週報檔名有 `-ai-failed` | 檔案開頭寫著原因，例如沒設定模型或金鑰、達到花費上限 |
| 筆電上不能刪改 `reports/` 裡的檔案 | 容器預設以 root 寫檔。照 `docker-compose.yml` 裡 `user:` 那行的說明改成 NAS 帳號 |


## 不用 FinMind：每天收集、慢慢累積

### 為什麼要每天收集

證交所與櫃買中心 OpenAPI 每次回傳的範圍（2026-12-09 實際查詢的結果）：

| 每次只有一個交易日：漏收的那天補不回來 | 每次是當月每個交易日：同一個月內補得回來 | 其他 |
|---|---|---|
| 證交所個股收盤、本益比／殖利率／淨值比；櫃買個股收盤（含次日參考價）、本益比、上櫃三大法人；櫃買除權息參考價（查到的是下一個交易日的清單） | 證交所加權指數與成交金額（FMTQIK）、櫃買指數 | 月營收（最新一個月）、證交所除權息預告（含最近已過與即將到來的日期） |

漏收某天時，個股報酬會從前一筆收盤直接算到下一筆（合併成一段），所以長期報酬仍然連續；但那天的資料本身沒有了，期間若有除權息，還原也可能不準確。`twanalyst status` 與週報的警示會列出漏收的交易日（用加權指數、櫃買指數的日期當交易日曆比對；個股暫停交易的日子也會列出來）。

**為什麼一天兩次：** 官方的更新時間尚未確認。2026-12-09 實測：台北時間 17:21、18:14、18:29、20:19 查詢時，證交所仍是前一個交易日（12/08）的資料，回應標頭的 `Last-Modified` 是 12/09 清晨 05:20 左右；櫃買中心 17:21 已經是當天的資料。一個交易日的資料，最早也要到下一個交易日收盤後才會被新的一天取代，所以早上 08:00 那次會收到前一個交易日的資料（只要它在當天早上 8 點前已經更新）。晚上 20:00 那次是備援：早上剛好遇到網站暫時錯誤（例如櫃買中心曾短暫回 HTTP 525），或資料比平常晚更新時，由它補上。

### 資料累積的時間表

依程式中的門檻，從開始每天收集算起（每週都要有資料；週報從第一週就可以開始跑）：

| 大約多久 | 報告裡多了什麼 |
|---|---|
| 1 週 | 1 週還原報酬 |
| 4 週 | 4 週還原報酬；第一批判斷期滿，「過往判斷驗證」開始有 Brier 分數 |
| 12 週 | 12 週還原報酬 |
| 約半年（120 個交易日） | 距高點的跌幅（未滿一年時只涵蓋已收集的期間，報告會註明） |
| 53 週 | 曝險假設的歷史檢驗結果（每個假設需要 52 週的週報酬；之前都是「資料不足」） |
| 56 週 | 基準率（需要 52 個 4 週視窗）；之後的新判斷改和基準率比較 |
| 不會出現 | 上市三大法人（外資買賣超）與融資餘額只有 FinMind 有；用到它們的曝險假設會一直是「資料不足」 |

`twanalyst status` 會列出每檔標的目前的天數、週數、漏收天數，以及離歷史檢驗與基準率還要幾週。

### 在基準率出現之前

- AI 被要求：基準率還算不出來時以 0.5 為錨點；歷史檢驗是「資料不足」的曝險假設只能當作未經驗證的假設，不能寫成已被資料支持。
- 判斷驗證時，沒有基準率的判斷是和固定的 0.5 比較。0.5 是很寬鬆的比較對象：勝過它不代表勝過真正的基準率。週報的「過往判斷驗證」會列出有幾筆是和 0.5 比較的。
- 每週一份報告、每份看 4 週，期間彼此重疊，各標的也一起漲跌，所以獨立樣本比筆數少得多。前幾個月的分數波動會很大，請看長期累積的結果，不要只看幾週。

## 怎麼讀報告

### 網頁版與圖表

`report` 會在 Markdown 旁邊多存一個同名的 `.html`：一個檔案，樣式、圖表和互動都在裡面，不連外，可以直接用瀏覽器打開或傳到手機上看。內容和 Markdown 相同，另外在對應的段落放了六張圖；每張圖下面仍保留原本的表格，圖只是把表格裡的數字畫出來，沒有多出任何結論。

| 圖 | 在哪個段落 | 怎麼看 |
|---|---|---|
| 三種情境的機率 | 情境 | 一條長條分成悲觀、基本、樂觀三段，寬度就是機率 |
| AI 機率與基準率 | 標的判斷 | 每檔一列：實心點是 AI 給的 4 週上漲機率，空心圈是基準率，中間的灰色區塊是中性區間；依 AI 機率由高到低排列 |
| 敏感度矩陣 | 曝險假設與歷史檢驗 | 標的 × 因子。格子裡是「1σ影響」；顯著（\|t\| ≥ 2）的才有底色，顏色越深影響越大（分界 1%、2%）；粗框是與設定的假設相反；空白是沒有設這個假設 |
| 3 年百分位 | 總經與風險指標 | 每個指標目前的水準在過去 3 年裡排在哪裡，越右越高；兩端的陰影是最高與最低的 10% |
| 大盤與外資 | 台股大盤 | 上格是加權報酬指數（沒有 FinMind 時是加權指數），下格是每天的上市外資買賣超，共用同一條時間軸 |
| 12 週走勢 | 觀察標的資料 | 每檔一小格，起點都是 100、縱軸刻度相同，可以直接比較漲跌幅度；終點的數字就是表格的 12 週還原報酬 |

顏色全頁同一套：**紅＝正值、上漲、買超、偏多、位於高檔；藍＝負值、下跌、賣超、偏空、位於低檔；灰＝中性**（紅與藍在常見的色覺辨認障礙下仍分得出來）。滑鼠移到圖上或在手機上點一下，會顯示那一點的數字。頁面會跟著系統的深色模式切換。

畫走勢圖用的每日序列跟著事實包存進資料庫，但**不會交給 AI**（不增加 token）。所以之後可以用 `twanalyst render` 重新產生網頁版而不必再呼叫 AI：例如這個功能加入之前產生的週報、`reports/` 裡的檔案不見了、或更新程式後想套用新的版面。`render` 只會補上不存在的 `.md`，已經存在的不會改動。

網頁版需要 `markdown-it-py` 這個套件（已列在相依套件裡）。更新程式後如果 `report` 提示「沒有產生網頁版：缺少套件」，在專案目錄重新執行一次 `pip install -e .`（Windows：`.venv\Scripts\python -m pip install -e .`；NAS：`sudo docker compose up -d --build`）；Markdown 週報與判斷紀錄不受影響，裝好後執行 `twanalyst render` 就能補出網頁版。

### 事實編號

| 前綴 | 內容 | 前綴 | 內容 |
|---|---|---|---|
| M | 總經與地緣風險指標（FRED、GPR） | S | 個別標的：還原報酬、估值、月營收 |
| N | 全球新聞主題熱度與語氣（GDELT） | D | 產業月營收 |
| H | 新聞標題（只代表媒體報導了什麼） | X | 曝險假設與歷史檢驗 |
| P | 預測市場機率（Polymarket） | E | 即將除權息 |
| T | 台股大盤、法人、融資 | J | 過往判斷的驗證紀錄 |
| R | PTT 討論熱度（預設關閉） | | |

報告中的〔M3〕會連到報告最後附錄中的事實原文。

### 機率與驗證

- `prob_up_4w`：從該標的最後收盤日起算，**4 週後還原報酬（含除權息）大於 0** 的機率。
- **基準率**：同一檔標的最近最多 156 週（約 3 年）中，每個週五起算 4 週後上漲的比例；不足 52 個視窗就不計算（只靠每天收集時，約需 56 週的資料）。AI 被要求在沒有強證據時貼近基準率；還沒有基準率時以 0.5 為錨點，驗證時也和 0.5 比較。
- 標籤：機率 ≥ 0.55 為「偏多」、≤ 0.45 為「偏空」，其餘為「中性」（不列入命中率）。區間可在 `neutral_band` 調整。
- **Brier 分數** = (機率 − 結果)²，結果上漲為 1、否則為 0；越低越好。
- **技能分數** = 1 − Brier ÷ 基準率 Brier。大於 0 代表比「每次都報基準率」好；累積到數十筆以上才有參考價值。

### 曝險假設與歷史檢驗

每個假設用最近最多 156 週的**同週**資料做單變數迴歸（標的週報酬 ~ 因子週變化），報告 β、t 值、相關係數，並判斷「支持／方向一致但不顯著／與假設相反／相反但不顯著」；不足 52 週時結果是「資料不足」。

β 的單位跟著因子走（例如外資買賣超是「每億元」、VIX 是「每點」），所以不同因子的 β 不能比大小，很小的 β 會用有效位數顯示（例如 `+2.02e-05`）。報告另列「1σ影響」＝β × 因子週變化的標準差，也就是因子變動一個標準差時，同週報酬平均差多少，可以跨因子比較。因子的原始序列可以用 `exposure.yaml` 的 `scale` 先換單位（外資買賣超用 `1.0e-8` 把元換成億元）。因子的 `short` 是網頁版敏感度矩陣欄位用的短名稱（選填，沒填就用 `label`）。

事實裡的「最近一週因子值」是週五為界的最後一週。那週的資料不完整時，會寫「資料只到 YYYY-MM-DD」；如果今天還在那週裡，還會加「這週還沒過完」。這時的數值不能直接跟整週的標準差比，例如週加總的外資買賣超只加了已收到的那幾天。另一種情況是那週已經過了，但來源只更新到週中，例如 FRED 的布蘭特油價會晚幾天。

要注意：

- 這是「過去一起動」的程度，**不是預測**：本週的因子變化不代表下週的報酬。
- 週資料以週五為界。台股週五收盤時美股還沒開盤，所以美股週五的變動會反映在台股的下一週；同週對齊會低估這類連動。
- 相關不等於因果；因子之間也彼此相關（例如那斯達克與 VIX）。

### AI 輸出檢查

- **錯誤**（報告開頭以 ⚠️ 標示）：引用不存在的事實編號、情境不是剛好 base／bull／bear、機率不在 0–1、情境機率加總不是 1、標的不在清單或重複、缺少證據／反方證據／失效條件。機率無效、不在清單或重複的標的不會被記錄為判斷。
- **警示**：機率低於 0.2 或高於 0.8、論點中的數字在引用的事實裡找不到（可能是推算的，請人工確認）、有標的沒有判斷。

## 費用

每份報告呼叫一次 Claude。實際的輸入、輸出 token 數會印在終端機並寫在報告開頭；設定了 `pricing_usd_per_mtok` 才會顯示估計費用。觀察標的越多、新聞主題越多，事實包越大，費用越高。可以先用 `twanalyst factpack --out fp.json` 看事實包大小。要限制每月花費，見「[Claude API 憑證](#claude-api-憑證)」。

## 限制

- AI 只看得到事實包：個別公司的財報細節、法說會、產業新聞，除非出現在 GDELT 標題裡，否則它不會知道。
- GDELT 每次只取最近 3 個月的時間序列（資料庫會逐週累積），而且偶爾整天缺資料（視為缺值，不當作 0）。
- GDELT 對過於頻繁的請求會回 HTTP 429。連續 2 個主題被限流時，本次收集會略過其餘主題並列出名單（`gdelt.stop_after_throttled_themes`）；因為每次都取最近 3 個月，下次收集會補上。2026-12-10 在 Claude Code 雲端環境實測：距離上一個請求超過 60 秒的單一請求也被回 429，所以被限流不一定是本工具請求太快。
- GDELT DOC API 是全文搜尋（含機器翻譯），沒有只比對標題的語法：只在內文提到主題的文章也會算進熱度。`themes.yaml` 的 `title_terms` 可以讓報告列出的代表性標題只留標題有提到主題的文章（不影響熱度計數）；要排除只是順帶提到的文章，可在查詢裡用 `repeat3:"word"`（單字至少出現 3 次）。
- 只有 OpenAPI 快照時，配股或現金增資等「權」的事件無法精確還原（會在報告中註明）；有 FinMind 就沒有這個問題。
- 預設的觀察清單、主題與曝險假設只是範例，請依自己的標的調整 `*.local.yaml`。
- 機率判斷有沒有用，要看累積的 Brier 與技能分數，不要只看單週報告。

## 法規提醒

依《證券投資信託及顧問法》第 4 條，直接或間接自委任人或第三人取得報酬，對有價證券提供分析意見或推介建議，屬於證券投資顧問業務；第 107 條對未經主管機關許可而經營者訂有刑責。本工具設計給你自己使用；請不要收費提供報告、訊號或代操服務。

## 開發

```bash
pytest -q
```

用 PostgreSQL 跑整套測試（**這個資料庫的內容會被清空**，請用專門的測試資料庫）：

```bash
TWANALYST_TEST_DATABASE_URL=postgresql://帳號@127.0.0.1:5432/twanalyst_test PGPASSWORD=<密碼> pytest -q
```

測試全部離線執行：使用 `tests/fixtures/` 的真實開放資料片段（證交所、櫃買中心、FRED、GPR、GDELT 數值）與合成資料，FinMind 與 PTT 只用合成資料。來源與授權見 [`tests/fixtures/README.md`](tests/fixtures/README.md)。

```
src/twanalyst/
  sources/      各資料來源（fred, gpr, gdelt, polymarket, twse, tpex, finmind, ptt）
  store.py      資料表；SQLite（預設，data/twanalyst.db，不進 git）或 PostgreSQL
  pg.py         PostgreSQL 連線（和 sqlite3 相同的用法）
  prices.py     還原報酬、週資料、基準率
  signals.py    各種統計量
  sensitivity.py 曝險假設的歷史檢驗
  factpack.py   事實包
  synthesize.py 呼叫 Claude（結構化 JSON 輸出）
  validate.py   AI 輸出檢查
  report.py     Markdown 週報
  charts.py     網頁版的六張圖表（HTML＋SVG，不用外部圖表函式庫）
  webpage.py    Markdown → 單一 HTML 檔（樣式、提示框的少量 JavaScript 都內嵌）
  journal.py    判斷紀錄與驗證
  cli.py        命令列
  schedule.py   常駐排程（twanalyst schedule）
Dockerfile、docker-compose.yml、.env.example   NAS／Docker 部署
```

## 資料來源與授權

- 臺灣證券交易所 OpenAPI、證券櫃檯買賣中心 OpenAPI：依政府資料開放授權條款使用；資料來源：臺灣證券交易所、證券櫃檯買賣中心。
- FRED, Federal Reserve Bank of St. Louis。
- Caldara, Dario and Matteo Iacoviello (2022), "Measuring Geopolitical Risk," American Economic Review, April, 112(4), pp.1194-1225。資料取自 matteoiacoviello.com（Creative Commons BY）。
- The GDELT Project（DOC 2.0 API）。
- Polymarket（Gamma API）。
- FinMind（選用；僅供研究參考，原始資料不得轉散布）。
