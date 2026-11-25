# PokéTrade OKX — 雙引擎中長線 AI 加密貨幣交易 Agent

專為 **無本機 GPU 環境** 與 **中長線波段／趨勢現貨投資** 打造的本地 Python 交易 Agent：
- **雙週期中長線行情結構**：同步拉取 OKX **主週期 `1D` 日線（完整 240 根 K 線計算 `EMA 200` 牛熊分界線與近 90 日高點回撤）** ＋ **副週期 `4H` 波段確認**，專注大級別趨勢共振與價值回踩，過濾極短線雜訊。
- **模式 A（優先用 Antigravity 額度）**：專案內建 `.agents/skills/okx-trader/SKILL.md`（另附選配 Stdio MCP Server），可直接在 Antigravity 對話框或 `/schedule` 排程中分析與模擬下單。
- **模式 B（額度用完 / 背景自動排程）**：支援 **Gemini API (`google-genai`)** 與 **OpenAI / DeepSeek / OpenRouter / Groq 相容端點**，遇 429 限流自動 Fallback 切換。
- **寶可夢訓練家前端＋視覺化設定中心**：雙護眼主題（🌙 月光道館／☀️ 洛托姆圖鑑）、三大中長線風控性格一鍵套用，**免手動改 `.env`**，網頁填完金鑰可即時連線測試並熱重載生效。
- **確定性硬風控護欄**：中長線預設每日最多 `3` 筆、同幣種冷卻 `240 分鐘（4 小時）`、單筆上限 `300 USDT`、現金保留 `25%`、最低信心 `0.72`、一鍵 **Kill Switch 緊急停機**。

---

## 快速啟動

```bash
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"
cp .env.example .env
.venv/bin/okx-agent web
```

開啟瀏覽器造訪 **`http://127.0.0.1:8000`**，切換至 **「⚙️ 裝備與 API 設定」** 分頁即可完成：
1. 切換交易模式：`paper`（紙上模擬，免 Key 即用） / `okx_demo`（OKX 官方模擬盤） / `okx_live`（雙重安全鎖實盤）。
2. 填入 OKX API Key / Secret / Passphrase 與自有雲端 API Key，並一鍵測試連線。
3. 調整監控白名單幣種、主副 K 線週期（`1D + 4H`）與背景巡檢間隔（預設每 4 小時）。

---

## 常用 CLI 指令一覽

```bash
.venv/bin/okx-agent status          # 查看帳戶餘額、持倉、中長線風控參數與近期決策
.venv/bin/okx-agent market          # 拉取 OKX 1D (EMA200 + 90日回撤) + 4H 雙週期指標
.venv/bin/okx-agent web             # 啟動本地寶可夢儀表板 (http://127.0.0.1:8000)
.venv/bin/okx-agent run-cloud       # 使用自有雲端 API 執行一輪中長線分析
.venv/bin/okx-agent kill-switch on  # 立即啟動緊急停機
.venv/bin/okx-agent kill-switch off # 解除緊急停機
.venv/bin/pytest                    # 執行全套自動化測試
```

## 選配：掛載為 Antigravity MCP Server

若希望 Antigravity 以原生 MCP Tool 呼叫，將以下片段加入 `~/.gemini/config/mcp_config.json`：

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
