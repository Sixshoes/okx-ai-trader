# OKX 雙引擎 AI 加密貨幣交易 Agent

專為 **無本機 GPU 環境** 打造的本地 Python 交易 Agent：
- **模式 A（優先）**：直接在 **Antigravity** 對話框或排程任務（`/schedule`）裡看行情、分析與執行模擬下單（吃 Antigravity 額度）。
- **模式 B（備援 / 24x7 自動排程）**：當 Antigravity 額度用完，或想背景全自動定時巡檢時，在 `.env` 填入自己的雲端 API Key（支援 **Gemini API (`google-genai`)** 與 **OpenAI / DeepSeek / OpenRouter / Groq 相容端點**），並支援遇 429 限流自動 Fallback 切換。
- **確定性硬風控護欄**：無論決策來自 Antigravity 或自有 API，**每一筆下單都必須通過同一套硬風控引擎（`RiskEngine`）**，內建 Kill Switch 緊急停機、交易對白名單、單筆上下限、單幣種倉位上限、現金緩衝、日虧熔斷、冷卻時間與信心分數門檻。
- **三段安全交易模式**：開箱預設 `paper`（OKX 真實公開行情＋本地 10,000 USDT 虛擬帳戶），填入 OKX 模擬盤 Key 後切換 `okx_demo`（自動帶入 `x-simulated-trading: 1`），`okx_live` 預設雙重上鎖。

---

## 快速啟動

### 1. 啟動本地 Web 儀表板
```bash
.venv/bin/okx-agent web
```
開啟瀏覽器造訪：`http://127.0.0.1:8000`（也可以直接請 Antigravity 幫你用內建瀏覽器打開檢視）。

### 2. 直接在 Antigravity 裡使用（優先消耗 Antigravity 額度）
本專案已內建 `.agents/skills/okx-trader/SKILL.md`，你可以直接在 Antigravity 對話框說：
- 「幫我查一下目前 OKX 白名單的行情與指標，分析有沒有現貨進場機會並走風控記帳」
- 「看一下目前倉位跟今天的損益」
- 「幫我啟動緊急停機開關」
- 若想自動定時巡檢，在 Antigravity 輸入 `/schedule` 設定每 15 分鐘或每小時跑一次分析即可。

---

## 串接 OKX 官方模擬盤（Demo Trading）

1. 登入 OKX 網頁版，點擊右上角切換至 **「模擬交易（Demo Trading）」** 模式。
2. 進入 **API 管理** → 建立一組 **模擬盤專用 API Key**，權限勾選 **讀取（Read）** 與 **交易（Trade）**（切勿勾選提幣 Withdraw）。
3. 編輯專案根目錄的 `.env`：
   ```env
   TRADING_MODE=okx_demo
   OKX_API_KEY=你的模擬盤API_KEY
   OKX_API_SECRET=你的模擬盤SECRET
   OKX_PASSPHRASE=你的Passphrase
   ```
4. 重新啟動 `.venv/bin/okx-agent web` 即可看到頂部徽章切換為 `OKX DEMO 官方模擬盤`。

---

## 設定自有雲端 API 備援（Antigravity 額度用完時無縫切換）

編輯 `.env`，填入任一（或兩個都填，支援主備自動切換）：

```env
# 優先順序（遇配額不足或錯誤會自動切下一個）
LLM_PROVIDER_ORDER=gemini,openai_compat

# (A) Gemini API（使用最新 google-genai SDK）
GEMINI_API_KEY=你的_GEMINI_API_KEY
GEMINI_MODEL=gemini-4-hydrogen

# (B) OpenAI 相容端點（例如 OpenAI / DeepSeek / OpenRouter / Groq）
OPENAI_COMPAT_API_KEY=你的_API_KEY
OPENAI_COMPAT_BASE_URL=https://api.openai.com/v1
OPENAI_COMPAT_MODEL=gpt-4o-mini
```

設定完成後，即可在 Web 儀表板點擊 **「立即由自有 API 分析全白名單」** 或開啟 **「背景自動排程」**，或於終端機執行：
```bash
.venv/bin/okx-agent run-cloud
```

---

## 選配：將本專案掛載為 Antigravity MCP Server

若希望 Antigravity 直接以原生 MCP Tool 形式呼叫本系統（而非 CLI），可將以下設定加入 `~/.gemini/config/mcp_config.json`：

```json
{
  "mcpServers": {
    "okx-ai-trader": {
      "command": "/Users/chenyiting/Documents/03_程式開發專案/交易機器人/.venv/bin/okx-agent-mcp",
      "args": []
    }
  }
}
```

---

## 常用 CLI 指令一覽

```bash
.venv/bin/okx-agent status          # 查看帳戶餘額、持倉、風控參數與近期決策
.venv/bin/okx-agent market          # 拉取 OKX 即時行情與 1H 技術指標
.venv/bin/okx-agent web             # 啟動本地 Web 儀表板 (http://127.0.0.1:8000)
.venv/bin/okx-agent run-cloud       # 使用 .env 設定的自有雲端 API 執行一輪分析
.venv/bin/okx-agent kill-switch on  # 立即啟動緊急停機
.venv/bin/okx-agent kill-switch off # 解除緊急停機
.venv/bin/pytest                    # 執行全套自動化單元與整合測試
```
