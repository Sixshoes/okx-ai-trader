---
name: okx-trader
description: >-
  Use this skill whenever the user asks to analyze BTC/MERL public market trends on OKX, check the dual-person SQLite spot ledger, calculate principal-recovery BTC keep amounts, inspect 7-day limit order price-touch alerts, or launch the local PokéTrade Web dashboard.
---

# PokéTrade OKX 零金鑰雙人現貨屯幣看板與算單助手

本 Skill 採用 **Zero-Key（零金鑰）純公開行情模式**：不讀取任何交易所私鑰、不進行任何自動下單或付費雲端 LLM 呼叫，僅透過 OKX 公開免費行情端點結合本機 SQLite 雙人帳本，快速產出「先判趨勢 ➔ 雙人掛單建議 ➔ MERL 巡檢」三段式精簡報告。

## 核心原則

1. **只抓大針、不做短線**：關注 `1D EMA200` 牛熊分界與 `4H RSI(14)` 極端波動（單日 `±8%` 或 `RSI <= 28 / >= 75`），日常小波動維持觀望、不盯盤。
2. **現貨絕不賣虧**：任何止盈目標價不可低於買入成本均價（且必須高於含 0.1% 手續費保本價）。
3. **回本留幣鉛筆公式**：
   - `建議改單賣出顆數 = ceil_8dp( 投入本金_USDT / (目標止盈價 * (1 - 0.001)) )`
   - `免費留存底倉_BTC = 原買入顆數_BTC - 建議改單賣出顆數`

## 標準執行指令

### 1. 產出三段式巡檢報告
- Windows：`.venv\Scripts\okx-agent.exe status`
- macOS / Linux：`.venv/bin/okx-agent status`

### 2. 快速試算單筆「回本留幣」
```bash
okx-agent calc --cost 10.00 --qty 0.00013698 --target 77800
```

### 3. 啟動本機圖鑑看板
```bash
okx-agent web
```

## 回報格式規範（務必精簡清晰）

執行 `okx-agent status` 後，直接依序向使用者條列回報：
1. **先判趨勢**：`BTC` 現價、`1D EMA200` 距離與 90 日高點回撤、牛熊定調（熊市買多賣少／回本留幣 vs 牛市買少賣多），以及極端波動雷達狀態。
2. **雙人掛單建議**：摘要「我的帳戶」與「阿朵帳戶」的永久底倉顆數、現金尾倉；若有 `⚡ 區間內疑似已觸價成交` 警示優先提醒去 OKX App 核對；並列出值得改單執行回本留幣的建議改填顆數與可多留的免費 BTC。
3. **MERL 巡檢**：一行報告 `MERL` 即時現價、總質押市值（USD）與 `2027-01-19` 首筆解鎖倒數天數。
