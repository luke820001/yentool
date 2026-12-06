# YenTool

台股盤後掃描與持倉追蹤。每個交易日盤後由 GitHub Actions 自動掃描，結果發布到 GitHub Pages，
手機以 PWA open 即可查看；桌面另有 Tkinter 介面。

> **待辦事項的單一入口是 [`docs/TASKS.md`](docs/TASKS.md)；**現行交易規則**請看 [`docs/STRATEGY.md`](docs/STRATEGY.md) §3.5 與 [`docs/BACKTEST_LOG.md`](docs/BACKTEST_LOG.md)。**
> 設計與缺陷分析在 [`docs/專案完整分析與優化方案_2026-09-09.md`](docs/專案完整分析與優化方案_2026-09-09.md)，
> 策略與其證據在 [`docs/STRATEGY.md`](docs/STRATEGY.md)。
> `docs/history/` 是已被取代的舊結論，閱讀時請注意適用版本。

## 專案結構

```
scan_headless.py     排程入口（GitHub Actions 跑這支）
main_gui.py          桌面入口

ingestion/           抓資料：價量、法人、TDCC、大盤
analyzer/            指標：起漲分、動能分、蓄勢分、趨勢與支撐壓力
scanner/             選股主流程：市場初篩 → 籌碼驗證 → 模式篩選 → 排名 →
                     持倉標註 → 買進資格 → 匯出
portfolio/           交易帳本：首日建議、真實成交、逐日估值、D10 結算
storage/             SQLite 存取層
gui/                 桌面介面（Tkinter）
mobile/              手機 PWA（靜態檔，Pages 直接發布這個資料夾）
gemini_hook/         AI 摘要（Gemini 主、Groq 備、本地摘要保底）
config/              路徑與參數

tests/               驗收測試（stdlib unittest，不需額外安裝）
tools/               維運腳本：資料稽核、回填、研究庫建置、發布前檢查
archive/             封存區，不參與掃描 —— 執行方式見 archive/README.md
docs/                現行規格、待辦與歷史紀錄
data/                資料庫與輸出（不進版控，見下）
```

## 兩本帳，不要混用

這是 2026-09-09 改版的核心，**把「系統說了什麼」和「你真的買了什麼」分開**：

| | `data/signal_ledger.db` | `data/portfolio_ledger.db` |
|---|---|---|
| 記什麼 | 每次掃描的名單與事後的模擬報酬 | 固定的首日建議、真實成交、逐日損益、D10 結算 |
| 誰寫入 | 掃描程式 | **只有使用者登錄成交**才會產生持倉 |
| 可否公開 | 可以 | 建議部分可以；**持倉與成交不可** |

`positions` / `executions` 只會因為有人記錄真實交易而產生，排程不會寫入。
發布前由 `tools/check_ledger_public.py` 把關：帳本裡只要出現真實成交就拒絕提交，
因為 public repo 的 git 歷史刪不掉（報告 §9.2）。

四種價格是四件事，不可共用同一欄（報告 §5.1）：

- **首日建議價** `Initial_Buy_Price` — 第一次通過完整買進規則時固定，之後永不改寫。
- **最新觀察參考** `Suggested_Buy_Price` — 每天依收盤重算，可以變。
- **實際成交價／平均成本** — 只有成交紀錄能建立，掃描不能覆寫。
- **當前有效停損／停利** — 依成交成本初始化，之後由事件更新。

## 執行

```bash
pip install -r requirements.txt
python scan_headless.py mode_prelaunch    # 一次完整掃描並發布
python main_gui.py                        # 桌面介面
python mobile/serve.py                    # 本機預覽手機版
```

`scan_headless.py` 的離開碼是有意義的，CI 依此區分六種結果（3 / 4 於 2026-10-09 補列，程式早已存在；5 於 2026-12-06 新增）：

| 碼 | 意思 |
|---:|---|
| 0 | 掃描完成並已發布 —— **包含「今天沒有任何標的合格」這種正常結果** |
| 1 | 抓不到行情，沒有東西可發布，保留前一次資料 |
| 2 | 掃描本身出錯 |
| 3 | 該交易日名單已定稿（`final-once-v1`），不重掃、不重發布；不是錯誤 |
| 4 | 同 3，但晚間處置/限制名單改變了已發布的限制欄位，修正後的 payload 要重新部署 |
| 5 | 重試上限：同一交易日的暫定清單只因自檢 fail 而暫定，且最近連續 3 次失敗的錯誤碼與樣本一模一樣，不再重掃（重掃也只會得到同樣結果）；不是錯誤，換一種失敗或 `force_rescan` 會解除 |

自檢裡的「收盤超出當日高低」如果每一列都已被完整性檢查隔離（`Integrity_OK` 為假、旗標含 `ohlc:`、本來就不能買），只記 warn 不判 fail，那幾列照樣列出但標不可買，不會讓整份清單暫定、整晚重掃。詳見 [`docs/排程與即時行情.md`](docs/排程與即時行情.md)。

## 測試

```bash
python -m unittest discover -s tests -v
```

不需要 pytest：CI 只安裝 `requirements.txt`，所以測試一律用標準函式庫的 unittest。
測試內容直接取自報告的數字而非自己編的：§6.2 的十日損益表、§6.3 的費稅
（145.35 / 159.60 / 336.00 → 淨獲利 9,359.05）、§12 的驗收情境。

## 部署

`.github/workflows/scan-timer.yml` 在台灣時間 06:00 / 10:00 的早 cron（GitHub cron 會晚數小時，沒關係）
等到 15:00 後 dispatch `.github/workflows/scan.yml`，名單於 15:00 後**只定稿一次**（`final-once-v1`，見
[`docs/排程與即時行情.md`](docs/排程與即時行情.md)）。`scan.yml` 本身的 14:30 / 17:00 / 18:00 cron（2026-10-09 前
本節誤把它當主排程）只是備援，之後的觸發會因名單已定稿而離開碼 3 / 4 結束。執行內容：

1. 發布 `mobile/` 到 GitHub Pages（含 `scan_result.json` 與 `quotes.json`）。
2. 只提交會累積的小檔案：兩本帳本、股名快取、名單留榜狀態。
3. 大型行情資料庫走 `actions/cache`，不進版控。

`quotes.json` 是持倉估值的來源：它涵蓋「今日名單 ∪ 帳本追蹤中的股票」，
所以一檔股票掉出名單之後，手機仍然有它的收盤價可以繼續算損益（報告 F04）。

## data/ 與版控

`.gitignore` 有 `data/`，但 **`.gitignore` 只影響尚未被追蹤的檔案** ——
`price_volume.db`(87MB)、`inst_trades.db`(11MB) 等在加入 ignore 之前就已進版控，
所以仍然被追蹤，`.git` 目前約 73MB。要不要 `git rm --cached` 讓它們脫離版控，
以及那份 447MB 且已失效的 `_feat_cache.pkl` 要不要刪，
兩件事的取捨都記在 [`docs/TASKS.md`](docs/TASKS.md) 的「待擁有者決定」。

## 已知限制

不要把下面幾點當成已經解決：

- **勝率已於 2026-09-21 用可執行的口徑重新驗證。** 舊文件的「順風年約 71%、六年約 64%」
  出自一個讓鎖利在觸價當天盤中就生效的模擬器——現實中你要隔天才下得了單，其中約 6.7 個
  百分點是模擬器造成的，**那兩個數字已作廢**。修正並重新調參後，現行規則為
  **近 3 年 70.8% / 每筆 +1.95%，更早的資料 69.5% / +2.04%**（556 筆 CORE+ 首日進場，含費稅）。
  勝率高不等於一直在賺：獲利四成來自 17% 碰到停利的交易，沒有大波段的期間就是小賠
  （2022 年 −6.6%/筆）。掃描器每天把**自己實際發出的訊號**重放一次，結果在手機策略卡
  「帳本實際」那一行（`meta.live_record`），跟回測並排。細節見回測登錄簿 K 節。
  規則的單一權威是 `scanner/exit_rules.DEFAULT_RULE`（出場引擎的唯一來源；2026-10-09 補註：同樣的數字另有**鏡像副本**——
  `scanner/scan_mode.py` 的 `PRELAUNCH_*`、`scanner/holding_tracker.py` 的逐模式表、`result_checks.py` 的備援 tuple、
  `mobile/app.js` 的 `STRATEGY`、`gui/app.py` 的規則卡與 `or 10` / `or 20` 預設、`config/report_text.json`。
  目前逐一核對相等，但並非全部有測試釘住，改規則時要一起改）；完整敘述見
  [`docs/STRATEGY.md`](docs/STRATEGY.md) §3.5，每一組測過的組合見
  [`docs/BACKTEST_LOG.md`](docs/BACKTEST_LOG.md)。
- **價格基準未分離（F08）。** `price_volume.db` 混有 yfinance 還原價與交易所未還原價，
  且沒有來源欄位，所以 `quotes.json` 的 `price_basis` 標為 `unverified`，不可直接與券商對帳。
- **持倉存在手機本機。** 目前沒有私人後端，換裝置或清除瀏覽器資料會遺失，請使用匯出功能備份。
