---
name: okx-trader
description: >-
  Use this skill whenever the user asks to analyze crypto markets on OKX, check spot portfolio balances/positions/risk guardrails, make a trading decision, execute a simulated/demo trade, toggle the emergency kill switch, or run a scheduled trading check directly inside Antigravity.
---

# OKX 雙引擎 AI 交易 Agent 操作流程（Antigravity 原生模式）

此 Skill 讓你直接運用 **Antigravity 內建 AI 額度** 擔任交易決策大腦，透過本專案的安全 CLI 工具查詢 OKX 即時行情、技術指標與帳戶倉位，並將所有下單決策強制送入確定性硬風控引擎 `RiskEngine` 與 SQLite 審計帳本（同步顯示於本地 Web 儀表板）。

## 核心安全鐵律（務必遵守）

1. **絕對不可繞過 `okx-agent decide` 直接呼叫 OKX 私有 API 或直接修改資料庫下單。** 所有決策（包含 `HOLD`、`BUY`、`SELL`）都必須經由 `.venv/bin/okx-agent decide` 送審與記帳。
2. **資本保護優先**：趨勢不明、指標背離或處於盤整震盪時，優先輸出 `HOLD`（觀望），切勿為了交易而交易。
3. **現貨規則（SPOT）**：僅操作白名單內現貨，禁止做空；若無該幣種持倉，不得提出 `SELL`。
4. **先看風控與倉位**：下單前必須確認 `kill_switch` 未啟動、`usdt_amount` 符合 `min_order_usdt` ~ `max_order_usdt` 且不觸碰單幣種倉位上限與現金緩衝。

## 標準分析與執行步驟

### 步驟 1：檢查帳戶、倉位與硬風控參數
執行：
```bash
.venv/bin/okx-agent status
```
重點檢視：
- `trading_mode`（`paper` / `okx_demo` / `okx_live`）
- `kill_switch`（若為 `true`，立即停止下單並向使用者回報）
- `account`（`total_equity_usdt`、`available_usdt`、`daily_pnl_usdt`、各幣種 `positions`）
- `risk`（白名單、單筆上下限、信心分數門檻、每日剩餘次數與冷卻期）

### 步驟 2：拉取 OKX 即時行情與技術指標
執行（不帶參數會拉取整個白名單，也可指定幣種如 `BTC-USDT`）：
```bash
.venv/bin/okx-agent market
```
分析重點指標：
- **趨勢結構**：`ema_9`、`ema_21`、`ema_50` 排列與 `trend_label`
- **動能與超買超賣**：`rsi_14`（>70 偏過熱、<30 偏超賣）、`macd_hist` 正負轉折
- **波動與區間**：`bb_position_pct`（布林通道相對位置）、`atr_pct`、`volume_ratio_20`

### 步驟 3：形成決策並送交硬風控審核與執行
針對每個分析的幣種，呼叫 `.venv/bin/okx-agent decide` 寫入審計紀錄（包含 `HOLD` 建議，方便在 Web 儀表板追蹤每次巡檢紀錄）：
```bash
.venv/bin/okx-agent decide \
  --symbol BTC-USDT \
  --action HOLD \
  --usdt 0 \
  --confidence 0.55 \
  --reasoning "1H EMA 糾結呈 SIDEWAYS，RSI=51 中性且缺乏放量突破，維持觀望等待方向明朗。" \
  --source antigravity
```
若訊號明確欲買入或賣出：
```bash
.venv/bin/okx-agent decide \
  --symbol BTC-USDT \
  --action BUY \
  --usdt 100 \
  --confidence 0.78 \
  --stop-loss 82000 \
  --take-profit 92000 \
  --reasoning "EMA9>EMA21>EMA50 多頭排列，RSI=58 健康區間，MACD 柱狀翻正且量能放大 1.4x，小額試單 100 USDT。" \
  --source antigravity
```

### 步驟 4：向使用者精簡回報
回報時條列：
1. 目前交易模式與帳戶淨值／今日損益
2. 各幣種核心指標摘要與判斷結論
3. 硬風控審核結果（通過執行 / 被哪條規則攔截）與訂單成交狀態

## 額外管理指令

- **開啟／解除緊急停機**：
  ```bash
  .venv/bin/okx-agent kill-switch on --reason "市場劇烈波動暫停交易"
  .venv/bin/okx-agent kill-switch off
  ```
- **啟動本地 Web 儀表板**：
  ```bash
  .venv/bin/okx-agent web
  ```
- **當 Antigravity 額度用完，改由自有雲端 API 執行一輪**：
  ```bash
  .venv/bin/okx-agent run-cloud
  ```
