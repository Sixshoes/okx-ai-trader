# PokéTrade OKX 開發藍圖（Phase 1 / Phase 2 / Phase 3 完整計劃）

> 本文件整理 **PokéTrade OKX** 從核心交易底座出發，往「好看好用、適合上班族看盤與中長線紀律實戰」推進的三階段演進藍圖，方便隨時於 GitHub 檢視進度與決定下一階段實作項目。

---

## 一、專案願景與三階段進度總覽

PokéTrade OKX 的核心設計原則是：**AI 負責分析與提案，確定性程式碼負責風控、停損停利與執行審計**；日常優先使用 Antigravity 額度，並支援自有雲端 API 備援、macOS Keychain 金鑰隔離與本機安全鎖。

| 階段 | 定位 | 核心目標 | 目前狀態 |
| :--- | :--- | :--- | :--- |
| **Phase 1** | 介面質感 ＋ 中長線防線 | 左側精靈圖鑑側邊欄、5 款主題皮膚、資產配置圓環圖、互動式 K 線抽屜、TP/SL 與移動止盈守衛 | ✅ **已完成** |
| **Phase 2** | 策略驗證 ＋ 隨身通知 ＋ 復盤 | OKX 歷史回測實驗室、Telegram / Discord 手機推播通知、交易復盤與績效歸因統計 | 🚧 **規劃中（下一階段）** |
| **Phase 3** | 選幣雷達 ＋ 進階執行 ＋ 實盤維運 | 多幣種觀察池雷達、條件式分批建倉／動態定投、實盤上線安全檢查表與自動備份看門狗 | 🔮 **進階擴充** |

```mermaid
flowchart LR
    CORE["核心底座（已就緒）<br/>1D EMA200 + 4H 雙週期 / RiskEngine / Keychain / 人工審批"]
    P1["Phase 1 ✅<br/>圖鑑側邊欄 + 5 主題 + 圓環圖<br/>互動 Canvas K 線 + TP/SL 守衛"]
    P2["Phase 2 🚧<br/>歷史回測實驗室 vs Buy & Hold<br/>TG/Discord 推播 + 復盤統計"]
    P3["Phase 3 🔮<br/>觀察池趨勢雷達 + 分批建倉<br/>實盤安檢表 + 心跳備份維運"]

    CORE --> P1 --> P2 --> P3
```

---

## 二、Phase 1（已完成 ✅）：UI/UX 全面升級 ＋ 互動 K 線圖 ＋ 持倉守衛引擎

第一階段已實作完成並通過自動化測試與本機實機瀏覽器驗證：

### 1. 寶可夢圖鑑側邊欄與多主題介面
- **左側精靈圖鑑側邊欄（`.pokedex-sidebar`）**：桌面版（`>= 1080px`）常駐顯示系統狀態、模式與 AI 來源、四大工作區導覽、主題切換與 PIN / Kill Switch 快捷操作；窄螢幕（`< 1080px`）自動收合為頂部導覽列並修正表格橫向溢位問題（[index.html](src/okx_agent/web/static/index.html)）。
- **5 款寶可夢主題皮膚**：`moonlight`（月光）、`rotom-light`（洛托姆）、`pokeball`（精靈球）、`masterball`（大師球）、`pikachu-gold`（皮卡金），並全面換上統一細線 SVG 圖示與屬性徽章。
- **資產配置圓環圖 & 智慧淨值膠囊**：總覽區加入 SVG「資產配置比例圖」，顯示可用 USDT 與各幣種持倉佔比；淨值快照 `<= 1` 筆時自動收合為精簡膠囊，累積 `>= 2` 筆後展開完整淨值曲線。

### 2. 高解析互動式 K 線圖抽屜（Zero-CDN Native Canvas）
- **多週期切換與技術指標疊加**：零外部 CDN 依賴、純本機高 DPI `<canvas>` 繪製，支援 `4H` / `1D` / `1W` 切換、EMA 20 / 50 / 200、布林通道開關與成交量柱狀圖。
- **持倉視覺輔助**：直接在圖面疊加持倉均價、止損（SL）、止盈（TP）、移動止盈觸發線及歷史 `B` / `S` 買賣點標記，滑鼠移動即時顯示 OHLCV 十字準星讀數。
- **後端計算與 API**：`compute_bollinger_series`、`build_chart_series`（[indicators.py](src/okx_agent/market/indicators.py)）與 `GET /api/markets/{symbol}/candles`（[app.py](src/okx_agent/web/app.py)）。

### 3. 確定性持倉止盈／止損／移動止盈守衛（Position Guard Engine）
- **持久化與資料結構**：於 SQLite 新增 `position_guards` 資料表與索引（[db.py](src/okx_agent/db.py)），搭配 `PositionGuard` / `PositionGuardUpsert` 模型（[models.py](src/okx_agent/models.py)）。
- **確定性觸發邏輯與優先序**：`PositionGuardEngine.evaluate_all()`（[position_guard.py](src/okx_agent/agent/position_guard.py)）持續追蹤波段最高價（`peak_price`），並依 **止損（SL）→ 移動止盈（Trailing Stop）→ 分批／全額止盈（TP）** 優先序觸發；尊重 `require_manual_approval` 人工審批設定與 `Kill Switch`。
- **風控特例放行與排程**：`RiskEngine` 允許 `source == "position_guard"` 的減倉賣單在必要時突破單筆買入上限 `max_order_usdt`（上限至持倉市值 `1.01` 倍），避免大倉位卡在單筆限額而無法止盈止損（[engine.py](src/okx_agent/risk/engine.py)）；背景排程器每 60 秒執行 `_guard_loop` 自動巡檢（[scheduler.py](src/okx_agent/agent/scheduler.py)）。
- **REST API**：提供 `GET /api/guards`、`POST /api/guards`、`POST /api/guards/evaluate`、`DELETE /api/guards/{symbol}`，並整合進 `GET /api/status`（[app.py](src/okx_agent/web/app.py)）。

### Phase 1 上班檢查微調清單（可選）
- [ ] 主題配色與字體對比度是否順眼（`moonlight` / `rotom-light` / `pokeball` / `masterball` / `pikachu-gold`）？
- [ ] K 線抽屜預設顯示週期（目前支援 `4H` / `1D` / `1W`）與預設疊加指標是否符合看盤習慣？
- [ ] 持倉守衛預設建議百分比（例如分批止盈比例、移動回撤 %）是否需要預填範本？

---

## 三、Phase 2（規劃中 🚧）：回測實驗室 ＋ 手機推播通知 ＋ 交易復盤統計

針對「**上班期間不用一直盯盤，只在關鍵結構位置收到通知，並能先用歷史數據驗證規則再進場**」的中長線場景設計：

### 2.1 中長線歷史回測實驗室（Backtest Lab）
- **歷史 K 線抓取與本機快取**：拉取 OKX 公開歷史 `1D` / `4H` K 線（180～365 天），並建立本地資料快取避免重複請求。
- **內建中長線基準策略（可與 `RiskEngine` + `PositionGuard` 規則串接）**：
  1. `1D EMA200` 牛熊趨勢順勢回踩策略
  2. 近 90 日高點深度回撤分批左側定投策略
  3. `1D + 4H` 雙週期共振進場 ＋ 移動止盈（Trailing Stop）出場策略
- **策略體檢指標 & Buy & Hold 對比**：
  - 自動計算並對比單純 **Buy & Hold（買入持有）** 之差異：累積報酬率、年化報酬、最大回撤（Max Drawdown）、Sharpe Ratio、勝率、盈虧比（Profit Factor）、交易次數與總手續費。
  - 在儀表板輸出「策略淨值曲線 vs. Buy & Hold 曲線」對照圖與每筆模擬成交明細。
- **預計模組與端點**：`src/okx_agent/backtest/engine.py`、`POST /api/backtest/run`、新增前端分頁「🧪 回測實驗室」。

### 2.2 上班族手機即時推播通知（Telegram Bot / Discord Webhook）
- **關鍵事件即時推播（低雜訊原則，只推重要訊號）**：
  - AI 巡檢出現高信心（達門檻）買賣訊號時推播摘要與理由。
  - 產生 **待人工審批單（Pending Approval）** 時立刻推播提醒進儀表板/CLI 確認。
  - **持倉守衛（SL / TP / Trailing Stop）觸發**時立即推播執行或送審結果。
  - 每日虧損熔斷或 **Kill Switch** 觸發時發送高優先警示。
  - 可選開關「每日一次資產與持倉簡報」。
- **金鑰安全性與靜音設定**：
  - Telegram Bot Token / Chat ID / Discord Webhook URL 全數比照交易所金鑰存入 **macOS Keychain**，`.env` 維持零明文。
  - 支援設定夜間勿擾時段（DND）、事件類別勾選與「發送測試推播」按鈕。
- **預計模組與端點**：`src/okx_agent/notify/dispatcher.py`、`POST /api/notify/test`、整合進「⚙️ 裝備與 API 設定」。

### 2.3 交易復盤與績效歸因統計（Trade Journal & Analytics）
- **已實現損益與勝率統計**：依幣種（BTC / ETH / SOL）與決策來源／策略標籤計算勝率、平均持有天數、盈虧比與累計手續費。
- **時間維度總結與復盤筆記**：提供週／月已實現損益彙總、每筆訂單附上人工復盤筆記欄位，並支援一鍵匯出 CSV 留存對帳。

---

## 四、Phase 3（進階擴充 🔮）：多幣種雷達 ＋ 分批建倉 ＋ 實盤上線安全與維運

當 Phase 1 與 Phase 2 在紙上／OKX 模擬盤驗證順暢後，再進行更進階的資產配置與實盤準備：

### 3.1 多幣種觀察池與趨勢雷達（Watchlist & Screener）
- **唯讀掃描擴大觀察池**：定期掃描主流 OKX 現貨交易對是否出現「站上 `1D EMA200`」、「近 90 日回撤進入價值區」、「`1D + 4H` 結構共振」等訊號。
- **安全隔離邊界**：觀察池僅作研究與提醒用途，不會自動授權下單；必須由使用者手動加入交易白名單後才會納入可交易標的。

### 3.2 分批建倉與條件式定投（Scaled Entry & Smart DCA）
- **分批建倉機制**：將單一中長線建倉部位拆為多批執行（例如突破確認 30% → 回踩支撐 30% → 趨勢延續 40%），避免單點重倉買在高點。
- **回撤加權定投**：結合 90 日高點回撤深度調整定投倍數，並全數受既有現金緩衝與單幣種倉位上限保護。

### 3.3 實盤上線前安全檢查表與系統維運看門狗（Live-Ready Checklist & Watchdog）
- **實盤解鎖前逐項安檢清單（於儀表板內建確認）**：
  - [ ] 已於 OKX 建立獨立現貨子帳戶與專用 API Key
  - [ ] OKX API 權限已**關閉提幣權限**且已綁定本機固定 IP 白名單
  - [ ] 已填入小額測試風控上限，且理解 `okx_live` 強制開啟人工審批（Human-in-the-Loop）
  - [ ] 已完成 Telegram / Discord 測試推播與 Kill Switch 演練
- **背景維運與資料庫保護**：背景排程心跳與 OKX API 延遲監控、異常斷線告警推播，以及本地 SQLite 帳本自動定期備份機制。

---

## 五、上班看完後的快速決策清單

看完這份藍圖後，只要回覆我以下幾個偏好設定，我們就可以馬上微調 Phase 1 或啟動 Phase 2：

1. **手機推播管道偏好**：你要先接 **Telegram Bot**、**Discord Webhook**，還是兩個都支援？
2. **回測優先策略與幣種**：Phase 2 回測實驗室想優先跑哪幾個幣種與天數區間（例如 `BTC-USDT / ETH-USDT / SOL-USDT` 近 `180` 天或 `365` 天）？
3. **Phase 1 手感調整**：實機介面或 K 線圖／持倉守衛有沒有想先微調的地方，還是直接鎖定進入 Phase 2？
