# PokéTrade OKX — 零金鑰雙人現貨屯幣看板與算單助手

> **Zero-Key · Read-Only Public OKX API · Local SQLite Ledger**

本工具不需要填寫任何 OKX 私人 API Key、Secret、Passphrase 或付費 LLM 金鑰，僅串接 **OKX 公開免費行情端點**（`GET /api/v5/market/ticker` 與 `GET /api/v5/market/candles`）搭配 **SQLite 本機可編輯雙人帳本**，打開即可完成牛熊判定、極端波動巡檢、雙人掛單穿價對帳與「回本留幣」鉛筆算單。

---

## 核心功能

1. **牛熊趨勢 ＆ 暴跌暴漲雷達**：
   - 追蹤 `BTC-USDT` 日線（`1D`, 240 根）計算 `EMA 200` 與近 90 日高點回撤，搭配 `4H RSI(14)`：
     - 現價 `< 1D EMA200` ➔ **技術性熊市（執行：買多賣少／回本留幣）**
     - 現價 `>= 1D EMA200` ➔ **多頭牛市（執行：買少賣多）**
   - 單日漲跌幅達 `±8%` 或 `4H RSI <= 28 / >= 75` 時觸發醒目警示，平時顯示「盤面平穩，無須盯盤」。
2. **SQLite 本機雙人帳本 ＆ 穿價提醒**：
   - 區分「我的帳戶 (`mine`)」與「阿朵帳戶 (`gf`)」，自動由啟用中賣單算出 `frozen_btc`（凍結顆數）與 `permanent_btc`（永久底倉）。
   - 自動比對 `BTC-USDT` 近 7 日高低區間，疑似觸及限價單價位時亮起黃色閃爍提醒。
   - 首次啟動時若資料庫為空，會自動寫入雙人倉位、10 筆 BTC 掛單與 `MERL` 質押預設種子資料。
3. **回本留幣鉛筆計算器**：
   - 嚴守「現貨絕不賣虧（目標價不得低於買入均價）」原則：
     - `建議改單賣出顆數 = ceil_8dp( 投入本金_USDT / (目標止盈價 * (1 - 0.001)) )`
     - `免費留存底倉_BTC = 原買入顆數_BTC - 建議改單賣出顆數`
4. **MERL 質押一行巡檢 ＆ 5 主題圖鑑 K 線看板**：
   - 即時計算 `MERL-USDT` 質押總現值與 `2027-01-19` 首筆解鎖倒數天數。
   - 保留 5 款寶可夢主題與互動 Canvas K 線抽屜，並將本機帳本現有限價掛單以水平虛線疊加於圖表上。

---

## 快速安裝與啟動（macOS / Windows 通用）

### 1. 建立虛擬環境並安裝依賴

```bash
# macOS / Linux
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"

# Windows (PowerShell；若公司環境使用本機憑證代理建議使用 uv --native-tls)
uv venv .venv
uv pip install --native-tls -e ".[dev]"
```

### 2. 免設 `.env` 直接使用 CLI 與網頁看板

```bash
# 終端機輸出三段式週報
okx-agent status

# 鉛筆試算單筆回本留幣顆數
okx-agent calc --cost 10.00 --qty 0.00013698 --target 77800

# 啟動本機 Web 看板（預設 http://127.0.0.1:8000）
okx-agent web
```

### 3. 執行自動化測試

```bash
pytest -v
```
