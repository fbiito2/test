# tw-analyst：全球情勢 × 台股 研究週報

把「全球在發生什麼」接到「台股這週該看哪幾檔、我手上的持股怎麼辦」的個人研究工具。每週一份報告，流程是：

1. **收集**：美國與全球的總經與金融行情（FinMind、紐約聯準銀行、美國勞工統計局、policyuncertainty.com、聯準會理事會）、國內景氣指標（國發會）、聖嬰指數（NOAA）、地緣政治風險（GPR 指數）、全球新聞熱度與語氣（GDELT，涵蓋 65 種語言的媒體）、台灣新聞標題與導言（中央社 RSS）、各家媒體提到每檔股票的新聞標題（FinMind）、上市櫃公司重大訊息、PTT 股票板的討論篇數（只存計數）、預測市場機率（Polymarket）、台股全市場每日行情與基本面（證交所／櫃買中心 OpenAPI）、歷史股價（FinMind，不需要 token）。
2. **整理成事實包**：每個統計量都是一筆有編號的中文事實（例如 `M3`、`N2`、`S5`），附上變化幅度、z 值、歷史百分位。
3. **AI 判斷全球情勢**（第一次呼叫 Claude）：全球情勢、本週變化、三個情境與機率、「全球 → 台股」傳導路徑，以及三張給程式用的表：每個傳導變數未來 4 週的方向與信心、看好與看壞的產業、新聞與重大訊息對個股是利多還是利空。
4. **程式篩選全市場**：上市櫃公司（2026-12-10 有成交資料的是 1,957 家）依成交金額取前 500 檔，把上一步的判斷代入每檔股票過去對各傳導變數的反應，加上產業傾向、個股新聞、近 12 週動能、月營收成長，算出總分，取前 20 檔當候選。
5. **AI 逐檔評估**（第二次呼叫 Claude）：從候選裡**推薦 10 檔，由高到低排序**；另外評估**你的每一檔持股**（加碼／續抱／減碼／出場，以及從程式算好的價位裡選出的參考價位）和固定追蹤的標的。每檔都要給 4 週上漲機率、正反證據與失效條件，每個論點都必須引用事實編號。
6. **自動檢查**：引用的編號是否存在、機率是否合理、推薦是否剛好來自候選、持股的動作與價位是否是程式給的選項、數字是否出現在引用的事實中。
7. **驗證**：每個機率判斷都會記錄下來，4 週後用還原報酬自動驗證，計算 Brier 分數並與「基準率」比較。「推薦的」和「進了候選但沒推薦的」分開統計，用一段時間後就知道這套東西到底有沒有用。

候選、推薦與參與篩選的檔數（20、10、500）都可以在 `config/settings.yaml` 調整。

每份報告另外有一段「**市場關注度**」：用每天的成交金額算出資金是不是開始往某個產業、或你列的某個題材（例如一篇報導整理的概念股）集中，以及**從哪一天開始**。這一段由程式計算、不靠 AI，`--dry-run` 也有；算出來的結果會當成事實交給 AI，讓它知道哪些產業市場已經反應過了。見「[市場關注度](#市場關注度產業與題材)」。

架構圖（整體資料流、週報的步驟、在哪裡執行）與模組、資料表的對照見 [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)。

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

**4. 寫下你的持股（選填）**

建立 `config/holdings.local.yaml`（不會進 git；這個 repo 是公開的，持股不要寫進會被 commit 的檔案）：

```yaml
holdings:
  - {code: "2330", shares: 1000, cost: 950.0, bought: "2025-03-14"}   # bought（買進日期）選填
  - {code: "0056", shares: 5000, cost: 36.2}
```

`code` 一定要加引號；`shares` 是股數（1 張＝1000 股）；`cost` 是每股買進均價（選填：不知道就先不寫，報告照樣列出市值、占比、參考價位與 AI 的評估，只是沒有損益）。下一步的收集會補它們的歷史股價；之後再加進新的持股時，要再跑一次 `collect`。細節見「[我的持股](#我的持股)」。

**5. 第一次收集：補歷史股價（要花一點時間）**

```powershell
.venv\Scripts\twanalyst collect --wait        # Windows
```

```bash
.venv/bin/twanalyst collect --wait            # macOS／Linux
```

證交所／櫃買中心 OpenAPI 每次只給當天的資料，歷史股價由 FinMind 補，**不需要註冊或 token**。第一次要補兩種：

- 固定追蹤的標的與你的持股：從 2019 年起的股價與除權息。
- 全市場篩選名單：成交金額前 500 檔各約 3 年的股價，每檔 1 個請求，所以第一次要 500 個請求。

FinMind 文件寫的上限是每小時 300 次請求（沒有 token）或 600 次（註冊後帶 token）；本工具自己數請求數，各留 20 次（280／560）。到了上限，沒加 `--wait` 時它會停下來、下次 `collect` 接著補；加了 `--wait` 就等額度恢復後自己補完（沒有 token 時至少要跨兩個小時的額度；實測的情形見「[FinMind](#finmind不需要-token)」）。個股新聞標題不在這裡等：它只用剩下的額度，沒收到的以後每次收集再補（要一次補齊的做法見「[排程](#排程)」）。

補完之後，每天的全市場收盤價由證交所／櫃買中心的當日快照接續（一個請求就是全市場）；只有新進榜的股票、或某檔的資料落後市場超過 10 天時，才會再逐檔向 FinMind 補。完全不用 FinMind 也可以執行，但就沒有全市場篩選與推薦，見「[不用 FinMind](#不用-finmind每天收集慢慢累積)」。

**6. 產生第一份週報，再設定排程**

```powershell
.venv\Scripts\twanalyst report                # Windows
```

```bash
.venv/bin/twanalyst report                    # macOS／Linux
```

它會呼叫 Claude 兩次（先判斷全球情勢，篩選後再逐檔評估），最後一行印出報告檔案的路徑。想先不花 API 費用看看資料：改跑 `report --dry-run`，會產生沒有 AI 段落的報告；這時列出的「本週候選」是程式只用動能與營收排出來的（沒有 AI 的全球判斷），不是推薦。

接著設定排程（指令見「[排程](#排程)」）：

- 每週一次 `report --collect`（例如週六早上）。
- 另外每個交易日跑兩次 `collect --only twse,tpex`（例如 08:00 與 20:00）：全市場當天的收盤價與成交金額、估值、處置股名單、上櫃三大法人都只有當日快照，要每天收才會連續。
- 隨時可以用 `twanalyst status` 看資料累積到哪裡、全市場的歷史補了幾檔、有沒有漏收的交易日。

**怎麼讀週報**：最上面是「一句話總結」、「本期推薦」（10 檔，由高到低；標題寫明判斷期間：從最後收盤日起算 4 週，不是只看這一週）和「我的持股」（市值、損益、AI 的評估與參考價位）。接著是 AI 對全球情勢的判斷（主要變化、三個情境、傳導路徑、因子展望與產業傾向），再來是每一檔的「逐檔說明」（上漲機率和基準率差多少、正反證據、失效條件）與「篩選過程」（候選是怎麼算出來的）。〔M3〕這類編號連到報告最後的事實原文，可以核對 AI 的每個說法。第一批判斷 4 週後期滿，之後「過往判斷驗證」會累積 AI 的機率準不準、推薦的有沒有比沒推薦的好（還沒有基準率時和 0.5 比較，有了之後和基準率比較）。

## 全球情勢怎麼接到個股

台股（尤其權值股）跟全球的連動很直接：美股科技股、美債殖利率、美元與新台幣、油價、地緣風險、外資流向，以及 AI 與半導體需求。本工具把這些「傳導變數」（因子）定義在 `config/exposure.yaml` 的 `factors`（預設 14 個；2026-12-11 加了國發會的景氣對策信號綜合分數、領先指標、外銷訂單動向指數與 NOAA 的聖嬰指數 ONI 四個月資料。月資料在每週沿用最近一次公布的值，所以只有公布的那一週有變化），用兩種方式接到個股：

- **全市場篩選**：每檔股票的週報酬對全部因子的週變化做多元迴歸（同一週、最近最多 156 週），得到它過去對每個因子的反應。AI 判斷每個因子未來 4 週的方向與信心之後，程式把這個情境代入，算出「情境成真時這檔股票同週報酬平均差多少」，這是總分裡權重最大的一項（總經契合）。細節見「[全市場篩選](#全市場篩選)」。
- **曝險假設**：對固定追蹤的標的與持股，可以在 `exposure.yaml` 的 `hypotheses` 寫下你自己的假設（例如「那斯達克上漲 → 0050 上漲」），程式用歷史週資料逐一檢驗，結果放進事實包。與歷史資料相反的假設，AI 不能當主要論點。不在固定追蹤清單、也不是持股的代號，寫了假設也會被略過。

## 全市場篩選

每次產生報告時，程式依 AI 對全球情勢的判斷把全市場排一次名次，挑出候選交給 AI 逐檔評估。

**漏斗**

1. 有成交資料的上市櫃公司（不含 ETF、權證；公司名單來自月營收申報）。
2. 依最近 20 個交易日的平均成交金額取前 500 檔（`universe.size`）。已經補過歷史的股票，名次掉到 750 名以內仍留在名單，避免在門檻附近進進出出。
3. 歷史股價已經補齊、至少有 52 週股價（`screen.min_weeks`）、最後一筆收盤價沒有落後市場超過 7 天的，才參與計分。
4. 依總分取前 20 檔當候選（`screen.candidates`）。同一個產業最多 5 檔（`screen.max_per_industry`）；處置股、已經在持股或固定追蹤清單裡的不列候選（後兩種本來就會被評估）。
5. AI 從候選裡推薦 10 檔（`screen.picks`），其餘的候選各給一句沒有選的理由。

**總分的五個項目**（權重在 `screen.weights`，預設 0.32／0.16／0.2／0.16／0.16）

2026-12-11 加入「個股新聞」：它佔 0.2，其他四項照原本的比例（0.4：0.2：0.2：0.2）縮成 0.8。所以 AI 沒有對任何個股表態時，排名和加入之前完全一樣。這些權重是起始值，還沒有驗證過。

| 項目 | 怎麼算 |
|---|---|
| 總經契合（macro） | 每檔股票的週報酬對全部因子的週變化做多元迴歸（同一週、最近最多 156 週，因子先標準化）。AI 對每個因子給方向（未來 4 週的平均水準高於過去平均、低於過去平均、看不出方向）與信心（0 到 1），程式把「方向 × 信心」當成情境（單位是一個標準差）代入，得到「情境成真時這檔股票同週報酬平均差多少」。估計不準的往 0 收縮：預估值 × t²／(1＋t²) |
| 產業傾向（industry） | AI 看好（＋）或看壞（−）的產業 × 信心，範圍 −1 到 +1。篩選名單裡至少有 3 檔的產業，AI 才能表態；提示詞要求最多列 6 個 |
| 個股新聞（news） | AI 看過最近 7 天提到這檔股票的事實（中央社標題、各家媒體的個股新聞標題、非例行的重大訊息、PTT 股票板標題提到的篇數）之後，判斷利多（＋1）或利空（−1）× 信心，再乘 3（`screen.news_scale`，和 z 分數的上限相同），範圍 −3 到 +3。AI 只能對事實包列出的股票表態，而且必須引用那檔股票自己的事實，否則不算；AI 沒提到的股票是 0 |
| 12 週動能（momentum） | 近 12 週還原報酬 |
| 營收成長（revenue） | 月營收年增率與累計年增率的平均（各自截到 −50%～+100%）；月營收太舊（約 110 天以上沒更新）的不用 |

總經契合、動能、營收三項在通過門檻的股票之間標準化成 z 分數（先把極端值截到第 1～99 百分位，再限制在 ±3）。某一檔缺某一項資料時，那一項當 0（也就是平均）。某一項對所有股票都算不出來時（產業傾向與個股新聞：AI 都沒有表態時），那一項整個不計，其餘權重等比例放大。

**沒有 AI 判斷時**（`report --dry-run`，或第一次呼叫失敗）：沒有總經契合、產業傾向與個股新聞，只剩動能與營收兩項。報告把名單標成「本週候選（程式篩選，未經 AI 評估）」，它不是推薦。

**權重檢討**（2026-12-11 加入）：權重不會自己調整，但會自己提醒要不要檢討。

- 每份正式週報把整份篩選（每檔的五項分數與總分）存進資料庫的 `screen_scores` 表；報告本身只列前 30 名。`--dry-run` 不存。
- 期滿（`horizon_weeks`，預設 4 週）後，每份週報、`twanalyst score` 與 `twanalyst weights` 會先算出每檔從篩選當時到期滿日的還原報酬。名單以外的公司只留最近 60 天的每日行情，所以週報停太久（超過約 8 週）時，掉出名單的股票會算不到。
- 每一項的成績：分數最高的五分之一，之後的報酬比最低的五分之一平均高多少（產業傾向與個股新聞是 AI 看好的減看壞的），以及分數和報酬的排名相關。每週的期間互相重疊，可信度（t 值）照「週數 × 7 ÷ 期間天數」段不重疊的期間打折。
- 結論：t ≥ 2「有效」；t ≤ −2「反向，建議檢討」；累積 52 週以上而 |t| < 1「一年看不出效果，建議檢討」；其他「還看不出來」；週數不到門檻是「樣本還不夠」。
- 期滿的週數滿 `weight_review.min_weeks`（預設 13）之後，每累積 `weight_review.every_weeks`（預設 13）週，週報在「過往判斷驗證」後面多一節「權重檢討」；平常只在「過往判斷驗證」裡用一行說累積到哪裡。隨時可以用 `twanalyst weights` 看目前的結果。要改權重，改 `screen.weights`。
- 和回測不同：每一週的分數都是當週用當週的資料算的，沒有「用到當時還不知道的資料」的問題，AI 判斷的三項也包含在內；代價是要往後累積，沒存到的週事後補不回來。2026-12-12 的週報是第一份。

**要知道的限制**

- 迴歸量的是過去「同一週一起變動」的程度，沒有驗證過能預測未來；動能與營收成長也只是常見的選股條件。有沒有用，要看每週累積的驗證結果：推薦的、進了候選但沒推薦的、固定追蹤的（預設是代表大盤的 0050），三者相比。
- 只有成交金額前 500 檔參與，成交清淡的股票不會被選到。
- **各家媒體的個股新聞（2026-12-22 加入）**：在那之前，台灣的媒體只直接收中央社，一份週報 20 檔候選只有 1 檔有任何個股新聞，推薦的 10 檔全都沒有——AI 看得到營收成長，看不到為什麼成長。現在每天向 FinMind 收篩選名單每一檔前一天的新聞標題（只有標題、媒體、連結，沒有內文），濾掉論壇貼文、個股頁面、買賣超與漲跌排行、大盤整理、只報漲跌沒說原因的，同一件事的報導合成一件。第一次呼叫 AI 的名額有限（`stocknews.first_max_stocks` 檔）：先給用上一份週報的判斷試算、名次在前的，再給成交異常活躍的；候選、持股與固定追蹤的標的在第二次呼叫補齊，週報的「逐檔說明」與「沒推薦的候選最近的新聞」列出標題與連結。標題寫的「法人預估」是券商的看法；公司用重大訊息澄清過的，提示詞要求以公告為準。這些新聞有沒有預測力，和其他項目一樣還沒有驗證。
- 個股新聞的其他來源（中央社 RSS、重大訊息、PTT）都只能從開始收集的那天往後累積：資料庫從 2026-12-11 開始收。重大訊息的開放資料只給最近一個發言日；中央社每個分類只列最新 20 則（所以每 2 小時收一次）。中央社與 PTT 的標題只比對公司簡稱與代號（簡稱是一般用語的，例如「統一」「世界」，要寫出 `news.ambiguous_names` 列的名稱才算），標題沒寫到公司的新聞不會算到個股。2026-12-22 起，兩個字的簡稱要像獨立的一個詞才算（之前「新產線」會算成新產、「韓亞航空」會算成亞航，查 11 天的標題約一成配錯），規則擋不掉的例外寫在 `news.name_traps`；名稱帶註記的（「國巨*」「世芯-KY」）也比對去掉註記的寫法（只剩三個英文字母的除外，例如「GIS-KY」）；媒體常用另一種寫法的（日月光、台達）也寫在 `news.ambiguous_names`。
- 篩選用的歷史股價是未還原的收盤價：分割與面額變更有還原（FinMind 各一個請求就是全市場），配息、配股與減資沒有（FinMind 免費版要逐檔查）。開始每天收集之後的除權息，證交所與櫃買的表是全市場的，會跟著還原；但證交所的配股、現增只有預告、沒有參考價，還原不了。候選股在交給 AI 評估前才另外向 FinMind 補齊除權息與減資資料。
- 沒還原到的配股、減資，會在恢復買賣那天留下一筆不是行情的大跌或大漲。上市櫃公司每個交易日的漲跌幅限制是 ±10%，所以非除權息日的漲跌超過這個幅度時，程式把那天的報酬當成缺值（當天不計漲跌），不讓它變成假的動能。這條規則從上市／上櫃後第 6 個交易日起才套用：之前的興櫃期間與掛牌前 5 個交易日沒有漲跌幅限制，大漲大跌是真的，照算。掛牌日期來自證交所與櫃買的公司基本資料表。在 2026-12-10 的資料上實測（500 檔、約 3 年日線）：被當成缺值的有 70 天、分布在 58 檔；另有 241 天超過 ±10% 但落在興櫃期間或掛牌前 5 日，保留。
- 這條規則抓不到的：現金除息（跌幅在漲跌停以內）；緊接在休市日之後的配股、減資（兩筆之間有全市場都沒有行情的平日時，程式分不出是休市還是那天漏收，所以按天數放寬容許幅度，寧可留下也不誤刪真實漲跌）；上櫃轉上市的股票在轉上市之前那一段（官方表只有目前市場的掛牌日期）。
- 非除權息日單日漲跌超過 ±50% 一律當成資料問題，那天的報酬以缺值處理；週報酬超過 ±30% 的截到 ±30% 再做迴歸。
- AI 對因子的信心給得太高時，排名會集中在對單一因子敏感的股票（提示詞要求它沒有把握就選「看不出方向」或給低信心）。

## 我的持股

把持股寫在 `config/holdings.local.yaml`（欄位說明與範例在 `config/holdings.yaml`），每份報告的「我的持股」就會列出：

- **部位**：股數、每股成本、現價、市值、未實現損益與報酬率、占全部持股市值的比例，以及合計。成本（`cost`）是選填的：沒填的那一檔只列股數、現價、市值與占比；全部都沒填時，成本與損益的欄位整個不列。
- **AI 的評估**：每檔一個動作（加碼、續抱、減碼、出場四選一）、4 週上漲機率、理由（要引用事實編號），以及對整體持股的 2 到 4 句總結。
- **參考價位**：AI 替每檔各選一個「若要加碼可以參考的價位」和「若要減碼或停損可以參考的價位」。

**價位全部是程式算的，AI 只能選、不能自己訂。** 程式由歷史收盤價（已還原除權息，可以直接和現價比）算出下面這些價位，AI 只能填代號；填了這一檔沒有的代號會被標成錯誤。提示詞也禁止它寫出任何價位數字，或建議買賣的股數、金額、槓桿。

| 代號 | 內容 | 需要的資料 |
|---|---|---|
| `ma20`、`ma60` | 20 日、60 日均線 | 20、60 個交易日 |
| `low_12w`、`high_12w` | 近 12 週最低、最高收盤 | 約 12 週 |
| `low_52w`、`high_52w` | 近 52 週最低、最高收盤 | 約 52 週 |
| `range_low`、`range_high` | 未來 4 週常見區間的下緣、上緣：過去每週起算的 4 週報酬，中間 80% 落在的範圍，換算成以現價為準的價位 | 至少 52 個 4 週視窗 |
| `cost` | 你的成本 | 有填 `cost` 的持股才有 |

資料不夠長的價位不會出現。報告裡每檔持股下面有一張表，列出全部價位、離現價多遠，以及 AI 選了哪兩個。

要注意：

- 損益只算價差：（現價 − 成本）× 股數。沒有算手續費、證交稅，也沒有算持有期間領到的股利。合計的成本與損益只算有填成本的那幾檔，報告會寫明算了幾檔。
- 同一檔分批買進可以寫成多筆，程式會合併（股數相加、成本取加權平均、買進日期取最早的）。其中只要有一筆沒填成本，加權平均算不出來，整檔當作沒填。
- 沒填成本的持股，AI 只依 4 週展望與占比評估；提示詞要求它不要推測你的成本或損益。
- 持股不必在成交金額前 500 檔裡，ETF 也可以。不在篩選名單裡的持股沒有篩選名次，但一樣會算因子敏感度、基準率與參考價位。
- 加進新的持股後要先跑一次 `twanalyst collect`，補它的歷史股價與除權息。還沒有價格資料的持股，報告會註明，而且不計入合計。
- 持股會出現在三個地方：本機資料庫（每份報告存下的事實包）、報告檔（`reports/`），以及送給 Claude API 的內容。`data/`、`reports/`、`*.local.yaml` 都不會進 git。
- 這是研究參考，不是買賣建議。

## 市場關注度（產業與題材）

看到一篇「某某概念股」的報導時，想知道的通常是兩件事：市場是不是已經在注意這個產業或題材了？是從什麼時候開始的？這一段用成交金額回答這兩個問題。它量的是**已經發生的事**，不預測哪個產業接下來會被注意。

**怎麼量**（只用篩選名單成員每天的成交金額）

1. 每檔股票每天的「成交占比」＝它的成交金額 ÷ 篩選名單全部成員當天的成交金額。用占比而不是金額，大盤整體放量或縮量時才不會讓所有股票一起變熱或變冷。
2. 占比取 5 日平均（`attention.smooth_days`），再看今天的平均排在這檔股票**自己**過去 252 個交易日（`window_days`）的第幾百分位。排到前 10%（`hot_percentile`）就算「異常活躍」。和自己比，所以大型股和小型股用同一把尺。成交金額歷史不到 120 個交易日（`min_days`）的股票不判斷。
3. 一個產業或題材裡，異常活躍的檔數比例明顯高於全部成員的比例，才算「市場正在注意它」。「明顯」用單尾二項檢定（p < 0.05），目的只是排除檔數太少時的巧合；可以判斷的股票不到 3 檔的產業或題材不給狀態。
4. 另外列出這組股票合計占全部成員成交金額多少、4 週前是多少，以及這個占比排在這組自己過去一年的第幾百分位。占比的百分位很高、異常活躍的檔數卻不多，代表資金集中在少數幾檔，不是整組一起動。

**狀態**

| 狀態 | 條件 |
|---|---|
| 高度關注 | 異常活躍的比例明顯高於全部成員，而且過半 |
| 升溫中 | 明顯偏高，而且比 4 週前（20 個交易日前）多 |
| 偏高 | 明顯偏高，但沒有比 4 週前多 |
| 降溫中 | 4 週前明顯偏高，現在不是 |
| 平常 | 其餘 |

**從哪一天開始**：報告會列兩個日期。「整組從何時」是整組這一段明顯偏高的起點；「最早的一檔」是目前異常活躍的成員裡最早開始的那一檔和它的起始日，通常比整組早，可以看出是誰先動的。中間短暫回落不算中斷（個股：百分位還在前 20%；整組：p < 0.2），最多往回找 120 個交易日，再早就標「或更早」。

**追蹤自己的題材**：官方的產業別程式會逐一計算，不必設定。新聞裡的題材（概念股）沒有官方分類，把名單寫在 `config/groups.local.yaml`（欄位說明在 `config/groups.yaml`）：

```yaml
groups:
  - key: example
    label: "範例題材"
    stocks: ["2330", "2454", "3034"]          # 代號要加引號
    note: "某某媒體 2026-01-05 的報導列出的名單"   # 選填：名單的出處
    theme: ai_semis                           # 選填：themes.yaml 裡對應的新聞主題，報告會把它的新聞熱度列在旁邊
```

報告會替每個題材列一張逐檔的表（哪幾檔異常活躍、各自從哪一天開始、近 5 日成交金額是近 60 日平均的幾倍、近 4 週與 12 週漲跌、是不是處置股）。不在篩選名單（成交金額前 500 檔）裡或歷史不夠長的代號會被略過，並在報告裡註明。

不想等週報時，`twanalyst attention` 直接在終端機印出同樣的內容（約幾秒，不呼叫 AI、不寫資料庫）。

**AI 怎麼用這些資料**：產業與題材的狀態會當成事實（編號 `A` 開頭）送進兩次呼叫。提示詞要求 AI 把它當成「資金已經在哪裡」的描述：不能因為成交放大就看好或看壞，表態產業傾向時要說明市場是不是已經反應過了，也不能寫出預測的日期。「因子展望與產業傾向」的表多一欄「市場關注度」，那一欄是程式算的，不是 AI 的判斷。

**要知道的限制**

- 這是已經發生的成交情形，不是預測，也**沒有驗證過**它和之後的報酬有沒有關係。它能告訴你一篇報導出來時市場是不是早就動了，不能告訴你現在追會不會太晚。
- 成交放大可能是買盤，也可能是賣壓，要和漲跌一起看（報告把近 4 週漲跌的中位數列在旁邊，圖上用顏色標方向）。
- 5 日平均會晚幾天才反應；調小 `smooth_days` 反應比較快，但雜訊也比較多。
- 只涵蓋成交金額前 500 檔。冷門股剛開始有人注意的階段，要等它擠進名單、而且累積 120 個交易日的成交金額之後才看得到。
- 同一個產業的股票本來就會一起動，二項檢定把每檔當成各自獨立，p 值只是門檻，不要當成精確的機率。
- 題材名單是你自己列的（或抄自某篇報導）：名單收了哪些股票，直接決定結果。程式不會自己從新聞裡找出新的題材。
- 某一天有成交資料的成員明顯比平常少（多半是有一個市場還沒收集到）時，那一天不計，報告會列出警示。

## 資料來源

| 來源 | 內容 | 需要什麼 | 條款重點 |
|---|---|---|---|
| 總經序列（`settings.yaml` 的 `macro_series`，`collect --only macro`） | 美國與全球的利率、指數、物價、就業、新聞指數共 19 個序列，每個序列向它自己的來源收（下面五列）。**2026-12-21 起不再用 [FRED](https://fred.stlouisfed.org/)**：它的網站從 2026 年 12 月中起拒絕腳本下載（HTTP 403），[使用條款](https://fred.stlouisfed.org/legal/)也寫明不可用腳本擷取資料、未經書面同意不可把內容存進資料庫，官方 API 另外禁止儲存與用在 AI 相關的開發（2026-12-20 查證）。原本經 FRED 取的密西根大學消費者信心沒有接回來（它自己的檔案抓得到，但使用條款沒有寫清楚個人能不能用） | — | 見下面五列 |
| [FinMind](https://finmindtrade.com/)（總經的部分） | 那斯達克綜合指數、VIX、美國 10 年與 2 年期公債殖利率（利差用兩者相減）、布蘭特油價（通常晚幾個交易日）、美元兌新台幣（即期買入與賣出的中間價） | 2026-12-21 帶 token 實測可用；沒帶 token 沒有試過 | 僅供研究參考，**不得轉散布原始資料** |
| [紐約聯邦準備銀行 Markets Data](https://markets.newyorkfed.org/) | 聯邦資金有效利率（EFFR；每個營業日公布前一個營業日的） | 不需金鑰 | [使用條款](https://www.newyorkfed.org/privacy/termsofuse)明寫可以用自動化的方式取用；用到利率資料時要附上它指定的聲明（週報的「資料來源與授權」有） |
| [美國勞工統計局 Public Data API](https://www.bls.gov/developers/)（v1） | 美國 CPI（季調）、失業率、非農就業人數；每次給最近 3 年 | 不需金鑰；每天 25 次查詢（一次收集用 3 次） | 要註明取得資料的日期，並寫明「BLS.gov cannot vouch for the data or analyses derived from these data after the data have been retrieved from BLS.gov.」（週報有） |
| [policyuncertainty.com](https://www.policyuncertainty.com/) | 美國經濟政策不確定性（日）、全球經濟政策不確定性（月）、股市波動新聞指數的貿易政策／國家安全政策／選舉與政治治理（月）與傳染病（日） | 不需金鑰 | Creative Commons Attribution 4.0；要標示作者、論文與網站（見文末） |
| [聯準會理事會的統計發布](https://www.federalreserve.gov/releases/) | 美元廣義貿易加權指數（H.10；日資料，每週一公布到上週五）、工業生產指數（G.17；月） | 不需金鑰 | 公有領域，註明出處。取的是每個發布的打包檔；**檔案裡的公告寫這種打包檔 2027-03-31 停止提供**（見「[限制](#限制)」） |
| [GPR 指數](https://www.matteoiacoviello.com/gpr.htm) | 全球地緣政治風險日指數、月指數，台灣／中國／美國國別指數 | 不需金鑰 | Creative Commons BY，需引用論文（見文末） |
| [國發會景氣指標及燈號](https://data.gov.tw/dataset/6099) | 景氣對策信號綜合分數、領先與同時指標（不含趨勢）、外銷訂單動向指數等（月資料，1982 年起；每次先向政府資料開放平台查最新的下載網址） | 不需金鑰 | 政府資料開放平台的資料集，授權依資料集頁面標示；報告註明出處 |
| [NOAA ONI](https://www.cpc.ncep.noaa.gov/data/indices/oni.ascii.txt) | 聖嬰指數（Niño 3.4 海域海溫距平的三個月移動平均，1950 年起） | 不需金鑰 | 註明出處（NOAA 氣候預測中心） |
| [GDELT DOC 2.0](https://blog.gdeltproject.org/gdelt-doc-2-0-api-debuts/) | 20 個新聞主題（財經 10 個；政治、戰爭、制裁、天災、氣候與電力、疫情、抗議、消費與流行、科學 10 個）的每日篇數、占比、語氣與代表性標題 | 不需金鑰（這個 API 沒有金鑰或 token） | 每 5 秒最多 1 次請求（本工具用 6 秒）。大部分請求會被回 429：每 2 小時收一次、每次最多 20 分鐘、從最久沒更新的收起（見「[限制](#限制)」） |
| [中央社 RSS](https://www.cna.com.tw/about/rss.aspx) | 產經、科技、國際、兩岸、政治、生活醫藥六個分類的即時新聞標題、導言與連結 | 不需金鑰 | 個人、非營利、非商業用途；註明「中央通訊社」；RSS 只提供標題、導言與連結，全文要另外授權（本工具不抓內文） |
| 重大訊息（[證交所](https://openapi.twse.com.tw/)／[櫃買中心](https://www.tpex.org.tw/openapi/) OpenAPI） | 上市櫃公司的每日重大訊息（只給最近一個發言日，沒有歷史）；主旨之外也摘錄「說明」欄（例如被澄清的報導內容、受裁罰的原因） | 不需金鑰 | 政府資料開放授權條款，需註明出處 |
| [聯準會新聞稿](https://www.federalreserve.gov/feeds/press_monetary.xml) | FOMC 會後聲明全文（最新與上一次）、經濟預測（SEP）的中位數、其他貨幣政策新聞稿的標題 | 不需金鑰 | 公有領域，註明出處是 Federal Reserve Board |
| [中央銀行新聞稿](https://www.cbc.gov.tw/tw/rss-302-1.xml) | 理監事聯席會議決議全文、其他新聞稿的標題 | 不需金鑰 | 政府資料開放授權條款－第 1 版，註明出處 |
| [USGS 地震目錄](https://earthquake.usgs.gov/fdsnws/event/1/) | 最近 30 天台灣周邊規模 5 以上、全球規模 6.5 以上的地震 | 不需金鑰 | 公有領域，註明出處 |
| [GDACS](https://www.gdacs.org/) | 全球災害警報（地震、熱帶氣旋、洪水、火山、乾旱、野火）裡橘色與紅色的 | 不需金鑰 | © European Union，CC BY 4.0；GDACS 註明資訊僅供參考 |
| [WHO 疫情通報](https://www.who.int/emergencies/disease-outbreak-news) | Disease Outbreak News 的標題與日期（不存內文） | 不需金鑰 | CC BY-NC-SA 3.0 IGO：非商業、註明出處 |
| [arXiv API](https://info.arxiv.org/help/api/index.html) | 人工智慧、機器人、量子物理、超導、電漿與核融合五個分類 7 天裡的新論文篇數（只取篇數） | 不需金鑰 | 中繼資料 CC0；每 3 秒最多 1 次請求 |
| [Polymarket](https://docs.polymarket.com/) | 與台灣、利率、關稅、衰退、半導體相關的預測市場機率 | 不需金鑰 | 只讀取公開市場資料。**在台灣的網路上收不到**：DNS 把它的 API 導到封鎖頁（2026-12-13 查到），本工具不繞過（見「[限制](#限制)」） |
| [證交所 OpenAPI](https://openapi.twse.com.tw/) | 全部上市股票當日的收盤價與成交金額（當日快照）、加權指數與成交金額、本益比／殖利率／淨值比、月營收、除權息預告、處置股票、公司基本資料（只取上市日期） | 不需金鑰 | 政府資料開放授權條款，需註明出處 |
| [櫃買中心 OpenAPI](https://www.tpex.org.tw/openapi/) | 全部上櫃股票當日的收盤價（含次日參考價）與成交金額、櫃買指數、上櫃三大法人、月營收、本益比、除權息參考價、處置股票、公司基本資料（只取上櫃日期） | 不需金鑰 | 政府資料開放授權條款，需註明出處 |
| [FinMind](https://finmindtrade.com/) | 歷史日價（固定追蹤與持股從 2019 年起；全市場篩選名單約 3 年）、除權息／分割／面額變更／減資參考價、含息報酬指數、上市三大法人、融資餘額、期貨三大法人部位與小台每日未平倉（2019 年起；算散戶多空比與外資期貨部位）；2026-12-21 起也向它取幾個美國與國際的序列（見上面「FinMind（總經的部分）」） | 不需 token（帶 token 每小時上限較高） | 僅供研究參考，**不得轉散布原始資料** |
| [FinMind](https://finmind.github.io/tutor/TaiwanMarket/Others/)（個股新聞） | 篩選名單、固定追蹤與持股每一檔（不含 ETF）每天的新聞標題、媒體、連結與時間；沒有內文。論壇貼文不存 | 2026-12-22 帶 token 與沒帶 token 都實測可用；一個請求是一檔的一天 | 個人、非商業用途可以，**不得轉散布原始資料**；新聞的著作權屬於各家媒體。FinMind 的文件沒有寫這些新聞是從哪裡收集來的 |
| PTT 股票板（2026-12-11 起開啟） | Stock 板每日發文數、各股票被標題提到的篇數、「[標的]」文看多與看空的篇數 | 無 | 見下方說明 |

幾個刻意的設計：

- **證交所、櫃買中心只用 OpenAPI。** 兩個網站的使用條款都禁止以爬蟲等自動化方式下載網站資料，政府資料開放平台上的資料除外。請不要加上抓取一般網頁的程式。
- **歷史股價來自 FinMind，全市場篩選少不了它。** 證交所與櫃買中心的 OpenAPI 只提供「當日快照」，沒有歷史資料。全市場篩選需要每檔至少 52 週的股價，所以篩選名單的歷史一定要向 FinMind 補（不需要 token）；FinMind「一次抓全市場某一天」與還原股價是付費等級才有，所以只能逐檔補，也因此只補成交金額前 500 檔。另外，證交所 OpenAPI 沒有附日期的三大法人總表，所以本工具的上市三大法人買賣超與融資餘額只來自 FinMind。完全不用 FinMind 時的做法與限制見「[不用 FinMind](#不用-finmind每天收集慢慢累積)」。
- **PTT 只存計數。** PTT 的 [robots.txt](https://www.ptt.cc/robots.txt) 有內容使用聲明（2026-12-11 讀過：`search=yes, ai-train=no, use=reference`），並封鎖多個 AI 爬蟲。2026-12-11 使用者讀過後決定開啟（`settings.yaml` 的 `ptt.enabled`）。本工具只讀看板索引頁（不讀文章內文，每頁至少隔 3 秒）、只儲存計數，不保存也不把標題或內文交給 AI：AI 只看得到「某檔股票被標題提到幾篇」。要關掉就在 `settings.local.yaml` 設 `ptt: {enabled: false}`。
- **中央社只用 RSS。** 只存 RSS 本來就提供的標題、導言、連結與時間，不抓文章內文；報告列出標題時註明「中央通訊社」。中央社的 robots.txt 寫 `ai-input=yes, ai-train=no`（可以交給 AI 分析，不可以拿來訓練模型）。
- **全球社群媒體（X、Reddit 等）目前沒有納入**。兩個網站的 robots.txt 都不允許程式讀取網頁（自動化瀏覽器也一樣），只能走官方 API（2026-12-11 查的條件）：
  - X：按量計費、沒有月費也沒有最低消費，先儲值；讀一則貼文 0.005 美元（[價目頁](https://docs.x.com/x-api/getting-started/pricing)，每月最多讀 300 萬則）。[開發者協議](https://docs.x.com/developer-terms/agreement)（2026-04-27 版）規定分析 X 的內容要經 X 明確核准；[開發者政策](https://docs.x.com/developer-terms/policy)規定用途改了要先取得核准，貼文在 X 上被刪除或修改時，存下來的內容也要盡快、最遲 24 小時內刪除或修改。
  - Reddit：2025-11 起依 Responsible Builder Policy，用 API 讀任何資料前都要先申請、取得明確核准。Reddit 的說明頁不讓程式讀取，這幾點是從搜尋引擎收錄的頁面摘要得知，全文沒有讀到。

  全球「風向」目前由 GDELT 的新聞報導量與語氣代表（Polymarket 的市場機率在台灣的網路上收不到）；台灣的散戶討論由 PTT 股票板的篇數代表。
- **不只財經（2026-12-13）。** 這個工具要用全球的政治、氣候、輿論、流行、科學等各種因素來判斷台股，財經只是其中一類。各類目前的來源：
  - 政治與政策：聯準會與中央銀行的官方聲明原文、政策不確定性與地緣政治風險的指數（policyuncertainty.com、GPR）、GDELT 的政治／戰爭／制裁主題。
  - 天災與氣候：USGS 地震、GDACS 災害警報、聖嬰指數、GDELT 的天災與氣候電力主題、中央社生活醫藥分類。
  - 疫情：WHO 疫情通報、傳染病的股市波動新聞指數（policyuncertainty.com）、GDELT 的疫情主題。
  - 輿論：GDELT 各主題的新聞量與語氣、抗議與罷工主題、PTT 篇數。
  - 流行：只有 GDELT 的「消費與流行」主題（查詢詞很粗）。**這一類最弱**：維基百科瀏覽量要在請求裡放聯絡方式、Google Trends API 要申請，都還沒有接。
  - 科學：GDELT 的「科學與技術突破」主題、arXiv 五個分類的論文篇數。
  其中進篩選分數的方式有兩種：全球政策不確定性、貿易政策、選舉與治理、傳染病四個新聞指數是因子（和利率、匯率一樣，用每檔股票過去的反應算「總經契合」）；其餘是事實，AI 看了之後反映在因子展望、產業傾向與個股新聞輿論三張表裡，再進分數。這些來源有沒有預測力都還沒有驗證。
- **七類都要交代（2026-12-13）。** 光是多收資料，AI 還是可以只挑財經的寫。所以每一筆全球事實都歸到一個面向（主題、總經序列、因子在設定檔用 `domain` 標；中央社標題依關鍵詞，見 `news.cna_term_domains`；其他來源固定，見 `src/twanalyst/domains.py`），第一次呼叫時把「每一類有哪些事實」一起給 AI，要它寫「各面向的判讀」：七類各一筆、只能引用那一類的事實、看過之後沒有明確影響就照實寫。檢查程式會擋掉少寫、有事實卻說沒有資料、引用別類事實這幾種情形；判讀說有影響、卻沒有反映在產業傾向或因子展望裡的（也就是沒有進篩選分數），週報那張表與警示都會標出來。逐檔的事實（重大訊息、PTT 逐檔篇數）不屬於任何一類，那是個股新聞輿論用的。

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
| `settings.yaml` | 模型、資料庫連線、常駐排程、總經序列（`macro_series`：每個序列向誰收）、各來源的請求間隔、預測期間（4 週）、中性區間、全市場篩選（`universe`、`screen`）、市場關注度（`attention`）等 |
| `holdings.yaml` | 你的持股。這個檔只有欄位說明與範例，內容是空的；實際持股寫在 `holdings.local.yaml` |
| `watchlist.yaml` | 固定追蹤清單：不管有沒有被篩選出來，每份報告都會評估的標的。預設只有 0050（「相對大盤」的比較用它）。每週的推薦來自全市場篩選、持股寫在 `holdings.local.yaml`，都不必列在這裡 |
| `themes.yaml` | GDELT 新聞主題與查詢語法 |
| `groups.yaml` | 題材股名單（市場關注度用）。這個檔只有欄位說明與範例；自己的名單寫在 `groups.local.yaml` |
| `exposure.yaml` | 傳導變數（因子），以及固定追蹤標的與持股的曝險假設 |

代號一定要加引號（例如 `"0050"`），否則 YAML 會把它讀成數字。

**自己的設定請寫在 `*.local.yaml`**（例如 `config/holdings.local.yaml`、`config/watchlist.local.yaml`）。它會覆蓋同名設定：字典逐鍵合併，清單整個取代。`*.local.yaml` 已列在 `.gitignore`。這個 repo 是公開的，你的持股或追蹤清單不要寫進會被 commit 的檔案。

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

`effort` 調到 `xhigh`、`max` 時，思考的 tokens 也算在 `max_tokens` 裡、以輸出單價計費，`max_tokens` 要跟著調高（上限依模型而定，例如 128000）。被截斷、拒答或輸出不是 JSON 的呼叫照樣計費：報告開頭的失敗原因後面會寫出那一步用掉多少，tokens 與費用也加進資料庫的總數。`ai_call_timeout_minutes`（預設 60）是每次呼叫 Claude 最多等幾分鐘，超過就中斷、這份存成 AI 失敗（已經產生的部分可能照樣計費，實際金額看 Claude Console 的 Usage 頁）。

### FinMind（不需要 token）

本工具用到的 FinMind 資料集不帶 token 也拿得到（2026-12-10 實測）。帶 token 只是把每小時的請求上限從 300 提高到 600（FinMind 文件的數字）：

```bash
export FINMIND_TOKEN="<你的 token>"     # 選填；到 FinMind 官網註冊並驗證信箱後取得
```

- **補什麼**：固定追蹤的標的、持股、還沒到期驗證的判斷（例如推薦過的標的），從 `finmind.backfill_start`（預設 2019-01-01）補股價與除權息，之後只抓新資料。全市場篩選名單（`universe.size`，預設 500 檔）補 `universe.history_weeks`（預設 170 週）的股價，每檔 1 個請求，成交金額大的先補。
- **上限**：本工具自己數這一個小時送了幾次請求，預設上限 280（沒有 token）或 560（有 token），可用 `finmind.requests_per_hour` 調整。到了上限，`collect` 會停止 FinMind 的部分、記下還有幾檔沒補，下次接著補；`collect --wait` 則等到可以繼續為止。
- **伺服器回 HTTP 402（額度用完）**：沒加 `--wait` 時本次停止，下次再補；加了 `--wait` 時每 10 分鐘重試一次，最多 6 次。其他 4xx 錯誤不會重試（短時間大量 4xx 會被封鎖 IP）。
- **請求數是每個程序各自數的**：同一個小時內如果還有別的 `twanalyst` 程序也在送 FinMind 請求（另一次 `collect`、產生報告時查除權息），合計可能超過伺服器的上限，伺服器就會回 402。
- **實測（2026-12-10，Claude Code 雲端環境，沒有 token）**：`collect --only universe --wait` 補完 500 檔花了 1 小時 14 分。途中本工具自己數到 280 次，等了 45 分鐘；伺服器另外回了兩次 402（第一次是送出 200 多次請求之後），各等 10 分鐘後繼續。伺服器為什麼在 280 次之前就回 402，原因沒有確認。
- **產生報告時也會連 FinMind**：候選股是剛篩出來的，還沒有除權息資料，`report` 會當場查（每檔 2 個請求，6 天內查過的不重查；預設 20 檔候選是 40 個請求），之後算報酬與基準率才會還原配息。補到資料後會用還原後的股價重篩一次，名次表和逐檔資料才是同一份數字；重篩後才進榜的候選再補查（最多重篩 2 次，所以偶爾會多幾個請求）。查不成不影響報告，只會在報告的警示裡列出哪幾檔沒有還原配息。不想讓 `report` 連 FinMind：`settings.local.yaml` 設 `screen: {fetch_events: false}`。
- FinMind 每週日 00:00–03:00 維護，排程請避開。

## 使用

```bash
twanalyst collect                    # 收集全部來源（GDELT 最多試 20 分鐘，收不完的下次接著收；FinMind 到每小時上限就停，下次接著補）
twanalyst collect --wait             # 同上，但 FinMind 額度用完時等到可以繼續（第一次補全市場歷史股價用）
twanalyst collect --only macro,gpr   # 只收集部分來源：macro,gpr,polymarket,ndc,noaa,fed,cbc,usgs,gdacs,who,arxiv,twse,tpex,mops,finmind,universe,stocknews,cna,ptt,gdelt
twanalyst collect --only universe    # 只更新全市場篩選名單並補它的歷史股價（要先收過 twse、tpex）
twanalyst status                     # 各來源狀態、持股檔數、全市場歷史補了幾檔、資料累積進度與漏收的交易日、判斷驗證進度
twanalyst factpack --out fp.json     # 輸出事實包：全球事實＋固定追蹤標的與持股的逐檔事實（不做全市場篩選，所以沒有候選）
twanalyst report --dry-run           # 不呼叫 AI：資料段落，加上程式只用動能與營收排出來的候選
twanalyst report                     # 呼叫 Claude 兩次產生週報：reports/<日期>.md 與含圖表的 reports/<日期>.html
twanalyst report --collect           # 先收集再產生報告
twanalyst render                     # 不呼叫 AI：用資料庫裡存的最近一份週報重新產生網頁版（--id N 指定哪一份）
twanalyst attention                  # 不呼叫 AI：印出成交異常活躍的產業與題材、各自從哪一天開始
twanalyst score                      # 只做到期判斷的驗證（也會算到期的篩選分數報酬）
twanalyst weights                    # 不呼叫 AI：權重檢討，篩選的每一項分數期滿後有沒有用（不管有沒有到出報告的門檻）
twanalyst db-copy --from 舊.db       # 把另一個資料庫（SQLite 檔或 postgresql:// 網址）匯入目前的資料庫
twanalyst backup                     # 備份成 data/backups/ 裡的 SQLite 檔
twanalyst schedule                   # 常駐執行：依 settings 的 schedule 定時收集、產生週報、備份
```

`report` 每次都會先驗證已到期的判斷。AI 步驟失敗（例如沒有憑證、網路錯誤、模型拒答）時仍會存下報告（檔名 `-ai-failed`，開頭寫著失敗原因），並回傳結束碼 2：

- 第一次呼叫（全球情勢）失敗：不會做第二次呼叫。報告只有資料段落，候選改由程式只用動能與營收排出，並標明未經 AI 評估。
- 第二次呼叫（逐檔評估）失敗：全球情勢的判斷會保留在報告裡，候選仍是依它篩出來的，但沒有逐檔評估，也不記錄任何判斷。
- 第一次呼叫失敗的那一份不存整份篩選的分數（它沒有 AI 判斷的三項；同一週有好幾份時權重檢討用最後一份，存了會蓋掉同一週正常的那一份）。
- API 說輸出格式定義太大（HTTP 400「The compiled grammar is too large」）時，程式會自動改送比較精簡的定義再試，不算失敗；被拒絕的請求不計費。改用了哪一份會寫在報告的警示裡。原因與實測到的上限見「[限制](#限制)」。

### 排程

週報建議每週跑一次，例如週六早上（台股與美股都已收盤）。另外每個交易日收集兩次證交所與櫃買中心的資料：全市場當天的收盤價與成交金額（篩選名單的股價靠它每天接續，成交金額用來排名）、本益比等估值、處置股名單、上櫃三大法人，都只有當日快照，要每天收集才會連續（為什麼一天兩次，見「[為什麼要每天收集](#為什麼要每天收集)」）。重複收集同一天只會覆蓋，不會重複。

個股新聞標題（`stocknews`，2026-12-22 加入）每天 07:45 收一次前一天的：FinMind 的時間是 UTC，前一天要到台北 08:00 才過完，07:45 就當成齊了，收完之後到 08:00 之間發布的不補。一天約 550 個請求，接近每小時 600 次的額度，所以要和週六 09:00 的週報隔一小時以上（週報開始前一小時到開始後三小時，它會自己停）。15:40 再排一次補漏，平常沒有東西要收就直接結束。跟著 `report --collect` 或不帶 `--only` 的 `collect` 一起跑時，它只用剩下的額度（留 100 個請求給候選股的除權息）、也不會等額度恢復；要一次補齊最近七天，另外跑 `twanalyst collect --only stocknews --wait`（約 3,800 個請求，帶 token 約七小時）。

新聞輿論的來源要收得更勤：中央社 RSS 每個分類只列最新 20 則（2026-12-11 實測，國際新聞 20 則只涵蓋約 4.7 小時），重大訊息的開放資料只給最近一個發言日（櫃買常落後一兩天才換日），所以這兩個每 2 小時收一次；PTT 每天 08:30、20:30 各收一次（每次往回讀 36 小時）。

GDELT 也是每 2 小時收一次（2026-12-13 起；之前跟著每個交易日的兩次收集，結果 10 個主題裡 7 個從來沒收到）：它大部分的請求會被限流，一次只收得到一部分，所以每次從最久沒更新的收起、最多試 20 分鐘，當天收過的不重收（2026-12-21 起：成功之後也等 6 秒再送下一個；收到了但 GDELT 還沒給前一天資料的，當天其他的都收完、隔 6 小時以上才回頭重問，見「[限制](#限制)」）。官方聲明與全球事件（聯準會、中央銀行、地震、災害警報、疫情通報、論文篇數）每天收兩次。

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

# 每天 00:00 起每 2 小時收集中央社 RSS 與重大訊息
$news = New-ScheduledTaskAction -Execute $exe -Argument "collect --only cna,mops" -WorkingDirectory $dir
$every2h = 0..11 | ForEach-Object { New-ScheduledTaskTrigger -Daily -At ([datetime]::Today.AddHours(2 * $_)) }
Register-ScheduledTask -TaskName "twanalyst-news" -Action $news -Trigger $every2h -Settings $set

# 每天 08:30、20:30 收集 PTT 的計數
$ptt = New-ScheduledTaskAction -Execute $exe -Argument "collect --only ptt" -WorkingDirectory $dir
$pttAt = @($(New-ScheduledTaskTrigger -Daily -At 8:30am), $(New-ScheduledTaskTrigger -Daily -At 8:30pm))
Register-ScheduledTask -TaskName "twanalyst-ptt" -Action $ptt -Trigger $pttAt -Settings $set

# 每天 01:00 起每 2 小時收集 GDELT（每次最多 20 分鐘，從最久沒更新的主題收起）
$gdelt = New-ScheduledTaskAction -Execute $exe -Argument "collect --only gdelt" -WorkingDirectory $dir
$odd = 0..11 | ForEach-Object { New-ScheduledTaskTrigger -Daily -At ([datetime]::Today.AddHours(2 * $_ + 1)) }
Register-ScheduledTask -TaskName "twanalyst-gdelt" -Action $gdelt -Trigger $odd -Settings $set

# 每天 07:30、19:30 收集官方聲明與全球事件（聯準會、中央銀行、地震、災害警報、疫情通報、論文篇數）
$world = New-ScheduledTaskAction -Execute $exe -Argument "collect --only fed,cbc,usgs,gdacs,who,arxiv" -WorkingDirectory $dir
$worldAt = @($(New-ScheduledTaskTrigger -Daily -At 7:30am), $(New-ScheduledTaskTrigger -Daily -At 7:30pm))
Register-ScheduledTask -TaskName "twanalyst-world" -Action $world -Trigger $worldAt -Settings $set

# 每天 07:45 收集前一天的個股新聞標題（FinMind），15:40 補漏。不加 $set：錯過就不補跑，以免開機時和錯過的週報同時搶 FinMind 的額度
# （下午那次和週報自己都會補收）
$stocknews = New-ScheduledTaskAction -Execute $exe -Argument "collect --only stocknews" -WorkingDirectory $dir
$stocknewsAt = @($(New-ScheduledTaskTrigger -Daily -At 7:45am), $(New-ScheduledTaskTrigger -Daily -At 3:40pm))
Register-ScheduledTask -TaskName "twanalyst-stocknews" -Action $stocknews -Trigger $stocknewsAt

# 每週六 09:00 收集全部來源並產生週報
$report = New-ScheduledTaskAction -Execute $exe -Argument "report --collect" -WorkingDirectory $dir
$weekly = New-ScheduledTaskTrigger -Weekly -WeeksInterval 1 -DaysOfWeek Saturday -At 9am
Register-ScheduledTask -TaskName "twanalyst-report" -Action $report -Trigger $weekly -Settings $set
```

排程執行時的輸出不會存下來。要確認有跑，可以先手動觸發一次 `Start-ScheduledTask -TaskName "twanalyst-collect"`，再執行 `twanalyst status` 看「各來源最近一次收集」的時間有沒有更新。週報需要 Claude 憑證：排程中讀不到憑證時，報告會存成 `-ai-failed` 並寫明原因。

**macOS／Linux**（`crontab -e`；`mkdir -p reports` 是因為 `reports/` 不存在時，`>>` 寫不進記錄檔，整行指令都不會執行）：

```cron
0 8,20 * * 1-5  cd /path/to/tw-analyst && mkdir -p reports && .venv/bin/twanalyst collect --only twse,tpex >> reports/collect.log 2>&1
0 */2 * * *     cd /path/to/tw-analyst && mkdir -p reports && .venv/bin/twanalyst collect --only cna,mops >> reports/news.log 2>&1
0 1-23/2 * * *  cd /path/to/tw-analyst && mkdir -p reports && .venv/bin/twanalyst collect --only gdelt >> reports/gdelt.log 2>&1
30 7,19 * * *   cd /path/to/tw-analyst && mkdir -p reports && .venv/bin/twanalyst collect --only fed,cbc,usgs,gdacs,who,arxiv >> reports/world.log 2>&1
30 8,20 * * *   cd /path/to/tw-analyst && mkdir -p reports && .venv/bin/twanalyst collect --only ptt >> reports/ptt.log 2>&1
45 7 * * *      cd /path/to/tw-analyst && mkdir -p reports && .venv/bin/twanalyst collect --only stocknews >> reports/stocknews.log 2>&1
40 15 * * *     cd /path/to/tw-analyst && mkdir -p reports && .venv/bin/twanalyst collect --only stocknews >> reports/stocknews.log 2>&1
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
- `app`：`twanalyst schedule`，依 `config/settings.yaml` 的 `schedule` 定時執行（台北時間，不受 NAS 時區影響）：週一到週五 08:00、20:00 收集證交所與櫃買中心，每天偶數整點收集中央社 RSS 與重大訊息，每天奇數整點收集 GDELT（每次最多 20 分鐘），每天 07:30、19:30 收集官方聲明與全球事件（這四項容器啟動時也先收一次），每天 07:45、15:40 收集個股新聞標題，每天 08:30、20:30 收集 PTT 的計數，週六 09:00 `report --collect`，週日 06:00 `backup`。同一時間到的工作依設定的順序一個接一個跑。每個工作是獨立的子程序，某次失敗只會記在記錄裡，排程照常繼續；錯過的時間在 1 小時內會補跑。每個工作最多跑 `job_timeout_minutes` 分鐘（預設 180），超過就中止（代碼 124），後面的工作才不會一直被擋住。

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
[排程] news：mon、tue、wed、thu、fri、sat、sun 00:00、02:00、04:00、06:00、08:00、10:00、12:00、14:00、16:00、18:00、20:00、22:00 → twanalyst collect --only cna,mops
[排程] world：mon、tue、wed、thu、fri、sat、sun 07:30、19:30 → twanalyst collect --only fed,cbc,usgs,gdacs,who,arxiv
[排程] ptt：mon、tue、wed、thu、fri、sat、sun 08:30、20:30 → twanalyst collect --only ptt
[排程] report：sat 09:00 → twanalyst report --collect
[排程] gdelt：mon、tue、wed、thu、fri、sat、sun 01:00、03:00、05:00、07:00、09:00、11:00、13:00、15:00、17:00、19:00、21:00、23:00 → twanalyst collect --only gdelt
[排程] backup：sun 06:00 → twanalyst backup
[排程] 每個工作最多跑 180 分鐘
[排程] 2026-12-13 14:21:08 開始 collect：twanalyst collect --only twse,tpex
[排程] 2026-12-13 14:21:23 collect 結束（代碼 0）
（接著是啟動時的另外三次收集：news、world、gdelt，各自印出每個來源的結果）
[排程] 2026-12-13 14:22:36 gdelt 結束（代碼 0）
[排程] 下一次：2026-12-13 15:00（台北時間）gdelt
```

（2026-12-13 在 Synology NAS 上的實際記錄。GDELT 當次沒收完時會以代碼 1 結束、記錄寫「有錯誤，見上方輸出」——這是常態，它每次只收得到一部分，排程照常繼續，下一次接著收。）

要手動執行指令時，SSH 登入後在專案資料夾執行，例如 `sudo docker compose exec app twanalyst status`、`sudo docker compose exec app twanalyst report --dry-run`。週報寫在 NAS 的 `reports/` 資料夾，從筆電用網路芳鄰打開來讀。

**5. 補齊全市場的歷史股價（建議）**：新的資料庫要先補成交金額前 500 檔的歷史股價，全市場篩選才完整。SSH 登入後執行一次：

```bash
sudo docker compose exec app twanalyst collect --wait
```

沒做這一步也會慢慢補齊：每週六的 `report --collect` 會補到 FinMind 每小時上限為止（沒有 token 時約 280 個請求），剩下的下週再補；還沒補完的那幾週，篩選只涵蓋已補好的股票，報告的「篩選過程」會寫明還有幾檔沒補。從筆電搬來的資料庫如果已經補過，就不必再補。

持股寫在 NAS 上的 `config/holdings.local.yaml`（`config/` 是掛進容器的資料夾，改了下次產生報告就生效）。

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

預設會用 FinMind（不需要 token）。完全不想連 FinMind 時要做三件事，代價是**沒有全市場篩選，也就沒有推薦名單**（2026-12-21 起，那斯達克、VIX、美國公債殖利率、布蘭特油價、美元兌新台幣這幾個總經序列也是向 FinMind 取的：不連 FinMind 的話，要另外在 `settings.local.yaml` 的 `macro_series` 把它們拿掉，相關的因子也會因為沒有資料被剔除）：

- **關掉全市場篩選**：`settings.local.yaml` 設 `universe: {enabled: false}`。篩選名單的歷史股價只能向 FinMind 補，沒有它就篩不出候選。關掉之後，報告只評估固定追蹤清單與你的持股，「本期推薦」會寫明沒有開啟全市場篩選。
- **收集時略過 FinMind**：`settings.local.yaml` 設 `stocknews: {enabled: false}`（個股新聞也是向 FinMind 收的），再用 `twanalyst collect --skip finmind,universe`；`report --collect` 也接受同樣的 `--skip`。用 `twanalyst schedule` 的話，在 `settings.local.yaml` 把 `schedule` 整份抄過去，拿掉 `stocknews` 那一項，並把 `report` 那一項的 `args` 改成 `[report, --collect, --skip, "finmind,universe"]`（清單會整個取代，所以要留的工作都要寫）。
- **每個交易日收集**證交所與櫃買中心的快照（見「[排程](#排程)」）：固定追蹤的標的與持股，歷史只能這樣一天一天累積。前幾週的報告裡，報酬、基準率、參考價位與歷史檢驗會是空的，隨資料累積陸續出現（時間表見下）。

下面兩小節說明快照為什麼漏了補不回來、以及資料要累積多久。「為什麼要每天收集」對有用 FinMind 的人也適用：全市場每天的行情同樣來自這些快照。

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
| 4 週 | 4 週還原報酬；持股的 20 日均線（20 個交易日）；第一批判斷期滿，「過往判斷驗證」開始有 Brier 分數 |
| 12 週 | 12 週還原報酬；持股的 60 日均線（60 個交易日）與近 12 週最高、最低收盤 |
| 約半年（120 個交易日） | 距高點的跌幅（未滿一年時只涵蓋已收集的期間，報告會註明） |
| 52 週 | 持股的近 52 週最高、最低收盤 |
| 53 週 | 曝險假設的歷史檢驗結果（每個假設需要 52 週的週報酬；之前都是「資料不足」） |
| 56 週 | 基準率（需要 52 個 4 週視窗）；之後的新判斷改和基準率比較。持股的「未來 4 週常見區間」也是這時才有 |
| 不會出現 | 全市場篩選與推薦名單（篩選名單的歷史股價只向 FinMind 補）。上市三大法人（外資買賣超）與融資餘額只有 FinMind 有；用到它們的曝險假設會一直是「資料不足」 |

`twanalyst status` 會列出固定追蹤清單裡每檔標的目前的天數、週數、漏收天數，以及離歷史檢驗與基準率還要幾週。

### 在基準率出現之前

- AI 被要求：基準率還算不出來時以 0.5 為錨點；歷史檢驗是「資料不足」的曝險假設只能當作未經驗證的假設，不能寫成已被資料支持。
- 判斷驗證時，沒有基準率的判斷是和固定的 0.5 比較。0.5 是很寬鬆的比較對象：勝過它不代表勝過真正的基準率。週報的「過往判斷驗證」會列出有幾筆是和 0.5 比較的。
- 每週一份報告、每份看 4 週，期間彼此重疊，各標的也一起漲跌，所以獨立樣本比筆數少得多。前幾個月的分數波動會很大，請看長期累積的結果，不要只看幾週。

## 怎麼讀報告

### 報告的版面

由上到下：

| 段落 | 內容 |
|---|---|
| 一句話總結 | AI 對本週最重要的變化與對台股意義的一句話 |
| 本期推薦 | 標題寫明判斷期間，例如「本期推薦：2026-12-11 收盤起 4 週，到 2027-01-08」：每檔的機率都是從最後收盤日起算 4 週，不是只看這一週；下一期會再出一份名單，兩期的期間會重疊（2026-12-13 之前標題叫「本週推薦」）。10 檔，由高到低。每檔有 4 週上漲機率、基準率、標籤（偏多／中性／偏空）、篩選名次、收盤、近 4 週與 12 週報酬、核心看法。沒有任何一檔的機率達到偏多門檻時會特別註明：這時排名只代表候選之間的相對順序，不代表 AI 認為現在適合買進 |
| 我的持股 | 部位與損益、AI 的動作與機率、兩個參考價位，以及每檔的價位表（見「[我的持股](#我的持股)」） |
| 市場關注度 | 哪些產業、題材的成交異常活躍、各自從哪一天開始，以及你列的題材裡每一檔的情形（見「[市場關注度](#市場關注度產業與題材)」）。程式算的，`--dry-run` 也有 |
| 全球情勢、本週主要變化、情境、全球 → 台股 傳導路徑 | AI 第一步的判斷 |
| 各面向的判讀（2026-12-13 起） | 財經、政治、天災與氣候、疫情、輿論、流行、科學與技術七類各一列：AI 看到什麼、怎麼傳到台股（或為什麼沒有明確影響）、方向與信心。每一列只能引用那一類的事實。最後一欄「進篩選分數的地方」是程式比對的：這一類列的產業與因子有沒有出現在產業傾向與因子展望裡 |
| 因子展望與產業傾向 | AI 對每個因子的方向與信心、看好與看壞的產業。這兩張表決定了候選名單。產業那張表多一欄程式算的「市場關注度」 |
| 逐檔說明 | 推薦（依名次）、持股、固定追蹤的標的各一段：機率與基準率、核心看法、支持的證據、反方證據、失效條件、接下來觀察什麼。推薦的股票另外列出程式算的參考價位（不是 AI 的建議） |
| 沒有推薦的候選 | 進了候選但 AI 沒選的，各有機率與一句沒選的理由 |
| 篩選過程 | 漏斗各層的檔數、權重、代入的情境，分數最高的 30 檔與各自的結果（推薦、候選但沒推薦、同產業名額已滿、處置股、已在持股或固定追蹤） |
| AI 對篩選與歷史檢驗的說明、AI 指出的資料缺口 | AI 自己寫的：篩選分數與其他資料不一致的地方、它需要但事實包裡沒有的資訊 |
| 資料段落 | 曝險假設與歷史檢驗、總經與風險指標、全球新聞主題、預測市場、台股大盤、逐檔資料、產業月營收、即將除權息。這些不依賴 AI，`--dry-run` 也有 |
| 過往判斷驗證 | 已到期判斷的 Brier 分數，以及依身分分開的比較表 |
| 資料狀態與警示、附錄：事實清單 | 各來源的收集狀態、資料問題，以及每個編號的事實原文 |

### 網頁版與圖表

`report` 會在 Markdown 旁邊多存一個同名的 `.html`：一個檔案，樣式、圖表和互動都在裡面，不連外，可以直接用瀏覽器打開或傳到手機上看。內容和 Markdown 相同，另外在對應的段落放了十四張圖（頁首有一排捷徑可以直接跳過去）；每張圖下面仍保留原本的表格，圖只是把表格裡的數字畫出來，沒有多出任何結論。沒有資料的圖不會出現，例如沒有設定持股時沒有「持股位置」。

| 圖 | 在哪個段落 | 怎麼看 |
|---|---|---|
| 推薦的機率 | 本期推薦 | 每檔一列，依推薦順序：實心點是 AI 給的 4 週上漲機率，空心圈是基準率，中間的灰色區塊是中性區間 |
| 持股位置 | 我的持股 | 每檔一列，橫軸是那一檔自己的價格（左低右高；各列刻度不同，不能互相比較）。實心點是現價（紅＝獲利、藍＝虧損），空心圈是你的成本，陰影是近 52 週（資料不足時 12 週）的收盤價範圍，▲ 是 AI 選的加碼參考價位，▼ 是減碼／停損參考價位；右邊是未實現損益與 AI 的動作 |
| 市場關注度 | 市場關注度 | 每個產業或題材一列，橫軸是「異常活躍的檔數比例」（0% 到 100%）。實心點是現在，空心圈是 4 週前，直線是全部成員的比例；點的顏色是這組股票近 4 週漲跌中位數的方向（紅＝正、藍＝負），不是好壞。列出明顯偏高的產業與你列的題材，不到 8 列時補上比例最高的幾個產業當對照 |
| 關注度走勢 | 市場關注度 | 明顯偏高的產業與題材每個一小格：最近 60 個交易日異常活躍的比例（黑線）和全部成員（灰線），縱軸都是 0% 到 100%。直線標出整組開始明顯偏高的那天。沒有任何產業或題材明顯偏高時，這張圖不會出現 |
| 三種情境的機率 | 情境 | 一條長條分成悲觀、基本、樂觀三段，寬度就是機率 |
| 因子展望 | 因子展望、產業傾向與新聞輿論 | 每個因子一列，長條從中線往右是「未來幾週高於過去平均」（紅）、往左是「低於」（藍），長度是 AI 給的信心（0 到 1）；看不出方向的是中線上的灰點。顏色只表示方向，不是利多或利空 |
| 產業傾向 | 同上 | 每個產業一列，往右是看好（紅）、往左是看壞（藍），長度是信心；右邊的標籤是市場已經明顯注意的產業（例如「高度關注」） |
| 個股新聞輿論 | 同上 | 每檔一列，往右是新聞輿論有利（紅）、往左是不利（藍），長度是信心 |
| AI 機率與基準率 | 逐檔說明 | 持股與固定追蹤的標的，畫法和「推薦的機率」相同，依 AI 機率由高到低排列 |
| 篩選分數 | 篩選過程 | 候選 × 各項分數，依總分由高到低。格子裡是那一項的分數（全市場內的 z 分數；產業傾向是 −1 到 +1），紅＝高於全市場平均、藍＝低於，顏色越深離平均越遠（分界 0.5、1、2），接近平均的沒有底色；最右邊是總分與推薦名次 |
| 敏感度矩陣 | 曝險假設與歷史檢驗 | 標的 × 因子。格子裡是「1σ影響」；顯著（\|t\| ≥ 2）的才有底色，顏色越深影響越大（分界 1%、2%）；粗框是與設定的假設相反；空白是沒有設這個假設 |
| 3 年百分位 | 總經與風險指標 | 每個指標目前的水準在過去 3 年裡排在哪裡，越右越高；兩端的陰影是最高與最低的 10% |
| 大盤與外資 | 台股大盤 | 上格是加權報酬指數（沒有 FinMind 時是加權指數），下格是每天的上市外資買賣超，共用同一條時間軸 |
| 12 週走勢 | 逐檔資料 | 推薦、持股與固定追蹤的標的每檔一小格，起點都是 100、縱軸刻度相同，可以直接比較漲跌幅度；終點的數字就是表格的 12 週還原報酬 |

顏色全頁同一套：**紅＝正值、上漲、買超、偏多、位於高檔；藍＝負值、下跌、賣超、偏空、位於低檔；灰＝中性**（紅與藍在常見的色覺辨認障礙下仍分得出來）。滑鼠移到圖上或在手機上點一下，會顯示那一點的數字。頁面一律是白底，不跟著系統的深色模式切換（要深色時在 `<html>` 加 `data-theme="dark"`）。

畫走勢圖用的每日序列跟著事實包存進資料庫，但**不會交給 AI**（不增加 token）。所以之後可以用 `twanalyst render` 重新產生網頁版而不必再呼叫 AI：例如這個功能加入之前產生的週報、`reports/` 裡的檔案不見了、或更新程式後想套用新的版面。`render` 只會補上不存在的 `.md`，已經存在的不會改動。

網頁版需要 `markdown-it-py` 這個套件（已列在相依套件裡）。更新程式後如果 `report` 提示「沒有產生網頁版：缺少套件」，在專案目錄重新執行一次 `pip install -e .`（Windows：`.venv\Scripts\python -m pip install -e .`；NAS：`sudo docker compose up -d --build`）；Markdown 週報與判斷紀錄不受影響，裝好後執行 `twanalyst render` 就能補出網頁版。

### 事實編號

| 前綴 | 內容 | 前綴 | 內容 |
|---|---|---|---|
| M | 總經與地緣風險指標（`macro_series` 的各來源、GPR）、國內景氣指標（國發會）、聖嬰指數（NOAA）、官方政策聲明原文（聯準會、中央銀行） | S | 個別標的：還原報酬、估值、月營收 |
| G | 全球事件：地震（USGS）、災害警報（GDACS）、疫情通報（WHO）、論文篇數（arXiv） |  |  |
| N | 全球新聞主題熱度與語氣（GDELT）與它的收集狀況（哪些主題沒有資料）、中央社標題的總覽 | K | 個別標的：篩選名次與各項分數、因子敏感度、是否為處置股 |
| H | 新聞標題：GDELT 與中央社（只代表媒體報導了什麼） | Q | 持股：股數、成本、市值、損益、占比，以及持股合計 |
| P | 預測市場機率（Polymarket） | L | 持股的參考價位（AI 只能從這裡選） |
| T | 台股大盤、法人、融資；期貨上的散戶多空比與外資淨部位（只當背景） | X | 曝險假設與歷史檢驗 |
| F | 因子：過去平均與標準差、最近一週與近 4 週的數值 | E | 即將除權息 |
| I | 產業概況：篩選名單內的檔數、近 4 週與 12 週平均報酬、營收年增 | J | 過往判斷的驗證紀錄 |
| D | 產業月營收 | R | PTT 股票板：每天的篇數、標題提到各股票的篇數（只有計數，不含標題） |
| A | 市場關注度：各產業與題材有幾檔成交異常活躍、從哪一天開始；個別標的的成交占比百分位 | B | 重大訊息：篩選名單、追蹤標的與持股的非例行公告主旨與「說明」欄的摘錄（同一天同主旨合併；法說會、自結損益與營收等例行公告只計數） |
| C | 個股新聞標題（FinMind 彙整的各家媒體）：第一筆是總覽，其餘一檔一筆、同一件事合成一件（只代表媒體報導了什麼） | | |

報告中的〔M3〕會連到報告最後附錄中的事實原文。

兩次呼叫 AI 看到的事實不一樣：第一次是全球與大盤的事實（M、N、H、P、T、F、G、I、D、J，以及產業與題材的 A），加上判斷個股新聞輿論用的（B、C、R）；第二次是第一次的結論、它引用過的全球事實、大盤（T）、過往紀錄（J）與產業、題材的關注度（A），加上篩選之後才有的逐檔事實（S、K、Q、L、X、E、R、個別標的的 A、第一次沒列到的 B 與 C，以及逐檔資料列為相關的全球事實，例如所屬產業的 D）。

### 機率與驗證

- `prob_up_4w`：從該標的最後收盤日起算，**4 週後還原報酬（含除權息）大於 0** 的機率。
- **基準率**：同一檔標的最近最多 156 週（約 3 年）中，每個週五起算 4 週後上漲的比例；不足 52 個視窗就不計算（只靠每天收集時，約需 56 週的資料）。AI 被要求在沒有強證據時貼近基準率；還沒有基準率時以 0.5 為錨點，驗證時也和 0.5 比較。
- 標籤：機率 ≥ 0.55 為「偏多」、≤ 0.45 為「偏空」，其餘為「中性」（不列入命中率）。區間可在 `neutral_band` 調整。
- **Brier 分數** = (機率 − 結果)²，結果上漲為 1、否則為 0；越低越好。
- **技能分數** = 1 − Brier ÷ 基準率 Brier。大於 0 代表比「每次都報基準率」好；累積到數十筆以上才有參考價值。
- **每筆判斷都有身分**：推薦、候選但沒推薦、持股、固定追蹤（同一檔既是持股又在固定追蹤清單時記為持股）。整體的 Brier 與技能分數只算有逐檔評估的三種；「候選但沒推薦」另外統計，不混進整體分數。
- **推薦有沒有用**：「過往判斷驗證」有一張依身分分開的表（筆數、平均機率、實際上漲比例、平均 4 週報酬、Brier、基準 Brier）。「推薦」和「候選但沒推薦」相比，才看得出 AI 的挑選有沒有用；和固定追蹤的 0050 相比，才看得出整套篩選有沒有用。這張表要等第一批推薦期滿（4 週後）才會出現。

### 曝險假設與歷史檢驗

這一節只涵蓋固定追蹤清單與持股裡、在 `exposure.yaml` 寫了假設的標的。全市場篩選用的因子敏感度是另一種算法（全部因子一起做多元迴歸，見「[全市場篩選](#全市場篩選)」），寫在每檔的 K 事實裡。

每個假設用最近最多 156 週的**同週**資料做單變數迴歸（標的週報酬 ~ 因子週變化），報告 β、t 值、相關係數，並判斷「支持／方向一致但不顯著／與假設相反／相反但不顯著」；不足 52 週時結果是「資料不足」。

β 的單位跟著因子走（例如外資買賣超是「每億元」、VIX 是「每點」），所以不同因子的 β 不能比大小，很小的 β 會用有效位數顯示（例如 `+2.02e-05`）。報告另列「1σ影響」＝β × 因子週變化的標準差，也就是因子變動一個標準差時，同週報酬平均差多少，可以跨因子比較。因子的原始序列可以用 `exposure.yaml` 的 `scale` 先換單位（外資買賣超用 `1.0e-8` 把元換成億元）。因子的 `short` 是網頁版敏感度矩陣欄位用的短名稱（選填，沒填就用 `label`）。

事實裡的「最近一週因子值」是週五為界的最後一週。那週的資料不完整時，會寫「資料只到 YYYY-MM-DD」；如果今天還在那週裡，還會加「這週還沒過完」。這時的數值不能直接跟整週的標準差比，例如週加總的外資買賣超只加了已收到的那幾天。另一種情況是那週已經過了，但來源只更新到週中，例如布蘭特油價會晚幾天。

要注意：

- 這是「過去一起動」的程度，**不是預測**：本週的因子變化不代表下週的報酬。
- 週資料以週五為界。台股週五收盤時美股還沒開盤，所以美股週五的變動會反映在台股的下一週；同週對齊會低估這類連動。
- 相關不等於因果；因子之間也彼此相關（例如那斯達克與 VIX）。

### AI 輸出檢查

**錯誤**（報告開頭以 ⚠️ 標示）：

- 共同：引用不存在的事實編號、該引用卻沒有引用任何編號。
- 全球情勢：情境不是剛好 base／bull／bear、情境機率不在 0–1 或加總不是 1；因子展望寫了清單以外的因子、重複、方向或信心無效；產業傾向寫了清單以外的產業、重複、看法或信心無效。
- 各面向的判讀：七類少了任何一類、重複；那一類有事實卻寫「沒有資料」，或沒有事實卻寫了判讀；沒有引用任何列給那一類的事實；沒有寫看到什麼、沒有寫怎麼傳到台股（沒有明確影響時要寫為什麼沒有）；列了清單以外的產業或因子。
- 推薦：推薦了不是這次候選的股票、重複、檔數不是要求的檔數；「沒有推薦的候選」裡有不是候選的、同時出現在推薦名單的、重複的，或機率無效。
- 逐檔評估：標的不在這次評估的清單或重複、機率不在 0–1、缺少證據／反方證據／失效條件。
- 持股：不在持股清單或重複、動作不是加碼／續抱／減碼／出場之一、價位代號不是程式提供給這一檔的、沒有說明理由。

機率無效、不在清單或重複的標的不會被記錄為判斷；其他錯誤（例如引用了不存在的編號）只在報告開頭標示，機率照樣記錄。

**警示**：機率低於 0.2 或高於 0.8、論點中的數字在引用的事實裡找不到（可能是推算的，請人工確認）、有標的或持股沒有判斷、AI 沒有對某些因子表態、產業傾向超過 6 個、有候選既沒推薦也沒說明理由、沒被推薦的候選裡有機率比推薦的還高的；某一類的判讀是「有明確影響」，但它列的產業與因子沒有出現在產業傾向或因子展望裡（＝那一類的判讀沒有進篩選分數）；某一類的判讀另外引用了別類的事實。

## 費用

每份報告呼叫兩次 Claude（全球情勢、逐檔評估）。兩次合計的輸入、輸出 token 數會印在終端機並寫在報告開頭；設定了 `pricing_usd_per_mtok` 才會顯示估計費用。第一次呼叫的大小跟新聞主題與指標的數量走；第二次跟要評估的檔數走：候選（`screen.candidates`，預設 20）＋持股＋固定追蹤，其中推薦的、持股與固定追蹤的要寫完整評估。市場關注度會多送一些事實：2026-12-10 的資料上是 26 筆、約 3,100 字（全部事實約 33,000 字），其中 6 筆產業與題材的事實兩次呼叫都會送；不想送可以把 `attention.enabled` 設成 `false`（報告就沒有這一段）。2026-12-11 加入的新聞輿論、國內景氣與氣候事實（中央社標題、重大訊息、PTT 篇數、國發會、NOAA），在 2026-12-11 下午的資料上是 86 筆、約 6,200 字；第一次呼叫送出的文字（含新聞提到的股票清單）從第 16 份報告的約 20,700 字變成約 33,900 字（新聞多寡每次不同），以第 16 份報告的「每個輸入 token 約 1.14 字」估算，多約 11,500 個輸入 token；AI 對個股表態（當時最多 15 檔，2026-12-22 起 25 檔）也會多一些輸出。實際數字以之後報告開頭印的 token 數為準。2026-12-13 加入官方聲明、全球事件、GDELT 的 10 個非財經主題、重大訊息的「說明」欄與「各面向的判讀」之後，用當天的資料重組（20 個 GDELT 主題都收齊之後）：第一次呼叫送出的文字從第 19 份報告的 42,482 字（245 筆事實）變成 98,824 字（450 筆；其中面向清單約 2,900 字），以第 19 份報告的「每個輸入 token 約 1.15 字」估算，多約 49,000 個輸入 token（輸入每百萬 token 8 美元時，每份多約 0.39 美元）；AI 多寫七筆判讀、第二次呼叫也多讀這張表，估計再多 0.05～0.1 美元。合計每份估計多 0.45～0.5 美元，沒有實跑過。2026-12-22 加入個股新聞標題（C 事實）之後，用當天收到的四天份標題重組：第一次多約 11,600 字、第二次多約 4,800 字，合計約 14,000 個輸入 token、每份約 0.11 美元（算的，沒有實跑過）；要省的話調小 `stocknews.first_max_stocks`（預設 60 檔）、`first_per_stock`（3 件）與 `per_stock`（6 件）。字數最多的兩類是新聞標題與重大訊息（各約 1.7～2 萬字）；要省的話調小 `gdelt.headlines_per_theme`（每個主題列幾則標題，預設 8）、`news.announce_body_chars`（「說明」欄摘幾個字，預設 200，0＝不摘）或 `news.cna_max_theme_headlines`（預設 80）。想省費用還可以調小 `screen.candidates` 與 `screen.picks`、縮短固定追蹤清單，或調低 `effort`。`report --dry-run` 不呼叫 AI，不花 API 費用。要限制每月花費，見「[Claude API 憑證](#claude-api-憑證)」。

## 限制

- 全市場篩選的分數來自過去同一週一起變動的關係，加上動能與營收成長這類常見的選股條件，沒有驗證過能預測未來；推薦的 10 檔是候選之間的相對排序，整體看法偏空時也會選滿（機率會照實偏低，報告會註明沒有一檔達到偏多門檻）。細節與其他限制見「[全市場篩選](#全市場篩選)」。
- 持股的參考價位只由歷史收盤價算出（均線、區間高低點、過去 4 週報酬的常見範圍、你的成本），不含任何對未來的判斷；損益沒有算手續費、證交稅與股利。
- 市場關注度量的是已經發生的成交集中，不是預測，也沒有驗證過它和之後的報酬有沒有關係；題材要你自己列名單，程式不會從新聞裡找出新的題材。其他限制見「[市場關注度](#市場關注度產業與題材)」。
- AI 只看得到事實包：個別公司的財報細節、法說會、產業新聞，除非出現在 GDELT、中央社或各家媒體的標題、或重大訊息的主旨裡，否則它不會知道（新聞內文一律不抓）。對候選股它看得到的是報酬、估值、月營收、篩選分數、因子敏感度、即將除權息、是否為處置股，以及提到它的新聞標題、重大訊息主旨與 PTT 篇數。
- GDELT 每次只取最近 3 個月的時間序列（資料庫會逐週累積），而且偶爾整天缺資料（視為缺值，不當作 0）。
- **GDELT 大部分的請求會被回 HTTP 429**（這個 API 沒有金鑰或 token，沒有辦法用身分換比較高的額度）。2026-12-13 在家裡的網路實測 5 輪、每輪 20 分鐘：試了 46～51 次，各收到 7～11 個（約每 5 個請求過 1 個）；隔 6、30、60 秒再試都一樣會被擋，隔了十幾個小時的第一個請求也被擋，看不出和間隔有關。所以收集的做法是：每個「主題 × 新聞量／標題／語氣」是一個請求，每次從最久沒更新的收起；每個請求只試一次，被擋的排到最後面、等 15 秒再送下一個，一直試到 `gdelt.max_minutes`（20 分鐘）或連續 `gdelt.stop_after_failures`（12）次被擋；當天收過的不重收，語氣 3 天收一次。排程每 2 小時收一次。**2026-12-21 加了兩條**（根據 12-13～12-21 的紀錄：2,751 次請求過 514 個，每天都是 16～20%）：(1) 成功之後緊接著送的那個請求幾乎都被擋——同一輪裡相鄰兩個成功的標題請求 89 對，緊接著就過的只有 2 對；最小間隔是從上一個請求送出起算，一個請求就要十秒上下，成功後下一個等於馬上送出——所以成功之後也從收到回應起等 `gdelt.success_wait_seconds`（6 秒）再送；要等多久才夠沒有量過（只知道馬上送不行、隔約 25 秒可以）。(2) GDELT 有時一整天都不給前一天的新聞量（12-18、12-19），原本規定「有昨天的才算收到」，結果 20 個新聞量每一輪都排最前面重問，兩天 174 個成功的請求裡 118 個是白問的，標題與語氣被擠到當天最後幾輪；現在今天收到過的就先不再問，今天該收的都收完了、而且隔 `gdelt.recheck_hours`（6 小時）以上才回頭重問。每個成功的請求在資料庫的 `fetch_log` 表記一列（什麼時候、那一輪的第幾次請求），用來看這兩條有沒有用。**2026-12-13 之前**的做法是每次從第一個主題收起、連續 2 個主題被限流就停，結果 10 個主題裡只有前 3 個收到過資料，另外 7 個從來沒有——2026-12-12 以前的週報幾乎沒有全球新聞。現在事實包有一筆「[GDELT] 收集狀況」，週報的「全球新聞主題」底下也會列出哪些主題沒有資料或資料舊。
- GDELT 的 TLS 交握每次要 9.5～9.7 秒（2026-12-11 在 NAS 與筆電實測，TCP 連線只要 0.2 秒），原本所有來源共用的 10 秒連線逾時幾乎每次都逾時，所以 GDELT 用自己的逾時（`gdelt.connect_timeout` 30 秒、`read_timeout` 120 秒）。
- **Polymarket 在台灣的網路上收不到。** 2026-12-13 查到：DNS 會把 `gamma-api.polymarket.com` 導到封鎖頁（對方拿出來的憑證是自簽的 `rpz10-landing`，台灣的 DNS RPZ）。2026-12-10 把收集搬到家裡的 NAS 之後就幾乎沒有收到過（12-12 那份週報只有 1 個市場）。這是刻意的封鎖，本工具不繞過；收不到時舊的機率不會再交給 AI，「資料狀態」表會寫明原因。
- 官方聲明與全球事件（2026-12-13 加入）只能從開始收集那天往後累積；地震、災害警報、疫情通報、論文篇數都是「已經發生的事」的紀錄，和股價有沒有關係沒有驗證過。月的新聞指數（全球政策不確定性、貿易政策、選舉與治理）要到下個月才公布，當成因子時日期往後移 40 天（`exposure.yaml` 的 `lag_days`）；它們反映的是上個月的報紙報導，市場當時就知道了。「流行」這一類目前只有 GDELT 的一個主題，是最弱的一類。
- GDELT DOC API 是全文搜尋（含機器翻譯），沒有只比對標題的語法：只在內文提到主題的文章也會算進熱度。`themes.yaml` 的 `title_terms` 可以讓報告列出的代表性標題只留標題有提到主題的文章（不影響熱度計數）；要排除只是順帶提到的文章，可在查詢裡用 `repeat3:"word"`（單字至少出現 3 次）。
- 只有 OpenAPI 快照時，配股或現金增資等「權」的事件無法精確還原（會在報告中註明）；有 FinMind 就沒有這個問題。
- 期貨上的散戶多空比（小台：三大法人空單減多單，除以總未平倉）與外資期貨淨部位（台指期加小台的四分之一）是 2026-12-11 加的背景資料，只放在週報「台股大盤」給 AI 參考，不進篩選分數。加之前用 2020～2026 每週資料檢驗過（每週和自己過去一年比，前、後 20% 算偏高、偏低；報酬從隔天收盤算 20 個交易日）：和之後 4 週大盤報酬都沒有可靠的關係。散戶多空比的方向是反著走（散戶很偏多時之後平均 +1.2%、很偏空時 +3.3%），前後兩段一致，但可信度 t 約 −1.1；同時檢驗的融資餘額變化、外資期貨部位與其週變化、外資現貨買賣超也都在 ±1 左右。
- **AI 的輸出格式定義有大小上限，現在剛好用滿。** API 把輸出格式編譯成文法，太大就把整個請求拒絕。文件只說有上限、沒有數字；2026-12-13 用 `claude-fable-5-2` 實測 26 份定義，結果都符合「欄位數＋陣列數 ≤ 63」（和選項清單有幾個值無關）。當天加了「各面向的判讀」之後是 68，第一份用它跑的週報因此沒有產生出來。現在第一次呼叫是 49＋14＝63：做法是把內容只是一串名稱或條列的欄位在定義裡寫成文字（用頓號隔開、或一項一行），收到後再拆回清單，所以內容沒有少。之後要在第一次呼叫的輸出加欄位，得先從別的地方省下來（`tests/test_synthesize_validate.py` 會擋）；這個上限是量出來的，API 之後可能改，改了的話程式會自動改送更精簡的定義，最後一級會沒有「各面向的判讀」（報告的警示會寫）。
- **聯準會理事會的打包檔有期限。** 美元廣義指數與工業生產取自 `federalreserve.gov/releases/<發布>/data/FRB_<發布>_xml.zip`。2026-12-21 抓到的檔案裡，聯準會自己的公告寫：資料下載程式（Data Download Program）的打包檔功能 2027-03-31 停用、2027-07-01 整個移除，完整資料請看各發布的網頁。到時候這個網址很可能不能用（還沒發生，是照公告推的）：收不到時這兩個序列會停在最後一筆，收集的狀態會是 partial、事實會標「資料已 N 天未更新」，要在那之前改從發布頁取。
- **因子的「最近一週」會被最晚更新的那個因子拖住。** 篩選用的因子（`exposure.yaml`）要每個因子在那一週都有值才算一週，而美元廣義指數每週一才公布到上週五，所以週六出的週報裡，「因子」那幾筆事實的最近一週是前一週（2026-12-12、12-13 兩份是 12-04 當週；12-19 那份因為 FRED 被擋，還停在 12-04 當週）。「總經與風險指標」那張表與 M 開頭的事實不受影響，各自是該序列的最新一筆。這是原本的算法，2026-12-21 改接來源時沒有動。
- 預設的固定追蹤清單（只有 0050）、新聞主題、因子與曝險假設只是範例，請依自己的需要調整 `*.local.yaml`。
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

測試全部離線執行：使用 `tests/fixtures/` 的真實開放資料片段（證交所、櫃買中心、GPR、GDELT 數值）與合成資料，FinMind、紐約聯準銀行、美國勞工統計局、policyuncertainty.com、聯準會理事會的統計發布、PTT、中央社、重大訊息、國發會、NOAA、聯準會、中央銀行、USGS、GDACS、WHO 與 arXiv 只用合成資料（照實際格式寫的）。來源與授權見 [`tests/fixtures/README.md`](tests/fixtures/README.md)。

```
src/twanalyst/
  sources/      各資料來源（macro＝總經序列，向 finmind, nyfed, bls, epu, frb 收；gpr, ndc, noaa, gdelt, cna, mops,
                polymarket, twse, tpex, finmind, stocknews, ptt, fed, cbc, usgs, gdacs, who, arxiv；xlsx＝讀 .xlsx 的小工具）
  news.py       新聞輿論：股票名稱比對、例行公告過濾、交給 AI 的中央社／個股新聞／重大訊息／PTT 事實
  stocknews.py  個股新聞標題的整理：濾掉不是新聞的、同一件事合成一件、有講原因的排前面
  world.py      官方政策聲明（聯準會、中央銀行）與全球事件（地震、災害警報、疫情、論文篇數）的事實
  domains.py    七個面向：每筆全球事實歸到哪一類、AI 的判讀有沒有進篩選分數
  store.py      資料表；SQLite（預設，data/twanalyst.db，不進 git）或 PostgreSQL
  pg.py         PostgreSQL 連線（和 sqlite3 相同的用法）
  prices.py     還原報酬、週資料、基準率
  signals.py    各種統計量
  sensitivity.py 曝險假設的歷史檢驗
  universe.py   全市場篩選名單（成交金額排名）與它的歷史股價
  screen.py     全市場篩選：五項分數、名次、候選
  holdings.py   持股：市值、損益、參考價位
  factpack.py   事實包（第一階段：全球與大盤；第二階段：逐檔）
  synthesize.py 呼叫 Claude 兩次（結構化 JSON 輸出）
  validate.py   AI 輸出檢查
  report.py     Markdown 週報
  charts.py     網頁版的十四張圖表（HTML＋SVG，不用外部圖表函式庫）
  webpage.py    Markdown → 單一 HTML 檔（樣式、提示框的少量 JavaScript 都內嵌）
  journal.py    判斷紀錄與驗證（依推薦／候選但沒推薦／持股／固定追蹤分開統計）
  weights.py    權重檢討：存每週整份篩選的分數、期滿算報酬、看每一項有沒有用
  cli.py        命令列
  schedule.py   常駐排程（twanalyst schedule）
Dockerfile、docker-compose.yml、.env.example   NAS／Docker 部署
```

## 資料來源與授權

- 臺灣證券交易所 OpenAPI、證券櫃檯買賣中心 OpenAPI：依政府資料開放授權條款使用；資料來源：臺灣證券交易所、證券櫃檯買賣中心。
- Federal Reserve Bank of New York（markets.newyorkfed.org）：Effective Federal Funds Rate (EFFR)。The Effective Federal Funds Rate (EFFR) is subject to the Terms of Use posted at newyorkfed.org. The New York Fed is not responsible for publication of the EFFR by tw-analyst, does not sanction or endorse any particular republication, and has no liability for your use.
- U.S. Bureau of Labor Statistics（Public Data API）：消費者物價指數、失業率、非農就業人數；取得日期寫在每份週報裡。BLS.gov cannot vouch for the data or analyses derived from these data after the data have been retrieved from BLS.gov.
- Board of Governors of the Federal Reserve System：H.10 Foreign Exchange Rates、G.17 Industrial Production and Capacity Utilization（federalreserve.gov，公有領域）。
- Economic Policy Uncertainty（www.PolicyUncertainty.com，Creative Commons Attribution 4.0）：Baker, Bloom & Davis, "Measuring Economic Policy Uncertainty"；Davis, Steven J., 2016, "An Index of Global Economic Policy Uncertainty," Macroeconomic Review, October；"Policy News and Stock Market Volatility" by Scott Baker, Nicholas Bloom, Steven J. Davis and Kyle Kost, 2019；"The Unprecedented Stock Market Reaction to COVID-19" by Scott R. Baker, Nick Bloom, Steven J. Davis, Kyle Kost, Marco Sammon, and Tasaneeya Viratyosin。
- Caldara, Dario and Matteo Iacoviello (2022), "Measuring Geopolitical Risk," American Economic Review, April, 112(4), pp.1194-1225。資料取自 matteoiacoviello.com（Creative Commons BY）。
- 國家發展委員會「景氣指標及燈號」（政府資料開放平台資料集 6099）。
- NOAA Climate Prediction Center, Oceanic Niño Index (ONI)。
- The GDELT Project（DOC 2.0 API）。
- 中央通訊社（RSS 的標題、導言與連結；個人、非營利、非商業用途）。
- 公開資訊觀測站重大訊息（經臺灣證券交易所、證券櫃檯買賣中心 OpenAPI 取得）。
- PTT 股票板（只計算篇數，不保存標題與內文）。
- Polymarket（Gamma API）。
- Federal Reserve Board（FOMC 聲明與經濟預測；公有領域）。
- 中央銀行新聞稿（cbc.gov.tw；政府資料開放授權條款－第 1 版）。
- U.S. Geological Survey 地震目錄（公有領域）。
- GDACS, Global Disaster Alert and Coordination System（© European Union，CC BY 4.0）。
- World Health Organization, Disease Outbreak News（只用標題；CC BY-NC-SA 3.0 IGO）。
- arXiv API（只用論文篇數；中繼資料 CC0）。Thank you to arXiv for use of its open access interoperability.
- FinMind（僅供研究參考，原始資料不得轉散布）：台股歷史股價與法人資料、美股指數、美國公債殖利率、原油價格、臺幣匯率。
