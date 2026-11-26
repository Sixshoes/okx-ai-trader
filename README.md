# PokéTrade OKX — 雙引擎中長線 AI 加密貨幣交易 Agent

專為 **無本機 GPU 環境** 與 **中長線波段／趨勢現貨投資** 打造的本地 Python 交易 Agent：
- **雙週期中長線行情結構**：同步拉取 OKX **主週期 `1D` 日線（完整 240 根 K 線計算 `EMA 200` 牛熊分界線與近 90 日高點回撤）** ＋ **副週期 `4H` 波段確認**，專注大級別趨勢共振與價值回踩，過濾極短線雜訊。
- **模式 A（優先用 Antigravity 額度）**：專案內建 `.agents/skills/okx-trader/SKILL.md`（另附選配 Stdio MCP Server），可直接在 Antigravity 對話框或 `/schedule` 排程中分析與模擬下單。
- **模式 B（額度用完 / 背景自動排程）**：支援 **Gemini API (`google-genai`)** 與 **OpenAI / DeepSeek / OpenRouter / Groq 相容端點**，遇 429 限流自動 Fallback 切換。
- **寶可夢圖鑑前端＋視覺化設定中心**：左側精靈圖鑑側邊欄（寬度 `< 1080px` 自動收合）、**5 款寶可夢主題皮膚**（月光／洛托姆／精靈球／大師球／皮卡金）、SVG 資產配置圓環圖與精簡淨值膠囊、三大中長線風控性格一鍵套用，**免手動改 `.env`**，網頁填完金鑰可即時連線測試並熱重載生效。
- **互動式 K 線圖與持倉自動守衛**：零 CDN 依賴的高 DPI `<canvas>` 互動 K 線圖抽屜（`4H` / `1D` / `1W`、EMA 20/50/200、布林通道、持倉/SL/TP/移動止盈線與 B/S 標記），搭配 **TP / SL & Trailing Stop 持倉守衛引擎**（止損 → 移動止盈 → 分批／全額止盈，每 60 秒背景巡檢並遵守人工審批與急停開關）。
- **確定性硬風控護欄**：中長線預設每日最多 `3` 筆、同幣種冷卻 `240 分鐘（4 小時）`、單筆上限 `300 USDT`、現金保留 `25%`、最低信心 `0.72`、一鍵 **Kill Switch 緊急停機**。
- **多層資安防護架構**：macOS Keychain 加密儲存金鑰（`.env` 零明文）、OKX 多組金鑰槽位與子帳戶隔離、本機 PIN 鎖與 CSRF 防護、以及中長線人工審批閘門。

---

## 🗺️ 開發藍圖（Phase 1 / 2 / 3 計劃）

完整 1-2-3 階段功能規劃、技術細節與決策檢查清單請見：**[docs/ROADMAP.md](docs/ROADMAP.md)**

- **Phase 1（已完成 ✅）**：左側精靈圖鑑側邊欄、5 款寶可夢主題、資產配置圓環圖、互動式 K 線抽屜、`TP / SL & Trailing Stop` 持倉守衛引擎。
- **Phase 2（規劃中 🚧）**：中長線歷史回測實驗室（對比 Buy & Hold）、Telegram / Discord 手機即時推播通知、交易復盤與績效歸因統計。
- **Phase 3（進階擴充 🔮）**：多幣種觀察池趨勢雷達、分批建倉與回撤加權定投、實盤上線安全檢查表與自動備份看門狗。

---

## 安全架構與多組 OKX 金鑰管理

1. **macOS Keychain 金鑰保險庫（零明文 `.env`）**：所有 OKX API Key / Secret / Passphrase 與雲端 LLM 金鑰（Gemini / OpenAI-compat）皆透過 `keyring` 寫入系統 Keychain，`.env` 僅保存非機密設定（模式、白名單、週期等），網頁與 CLI 永遠只顯示遮罩後金鑰。
2. **多組 OKX 金鑰槽位（Multi-OKX Key Profiles）與子帳戶隔離**：可同時設定多組金鑰並依權限嚴格分級：
   - `paper`（紙上訓練場，免金鑰）
   - `demo`（OKX 官方模擬盤）
   - `read_only`（實盤唯讀看盤：`RiskEngine` 硬性封鎖所有 `BUY`/`SELL` 下單，僅看盤與記帳）
   - `live_trade`（實盤子帳戶交易：啟用需輸入確認短語，建議於 OKX 建立獨立小額現貨子帳戶並**停用提幣權限**與綁定 IP 白名單）
3. **本機 PIN 鎖與 CSRF 防護**：Web 儀表板僅監聽 `127.0.0.1`，所有狀態變更端點均強制驗證本機 `Origin/Host` 與 `X-CSRF-Token`，並可設定 PBKDF2-HMAC-SHA256 本機 PIN 鎖。
4. **中長線人工審批閘門（Human-in-the-Loop Pending Approvals）**：開啟後（`okx_live` 實盤**強制鎖定開啟**），AI 僅負責分析與起草交易提案並送入待審批佇列，必須由人類於 Web 儀表板或 CLI 複核確認才對 OKX 送單（且送單前會再次重跑硬風控與 Kill Switch 檢查；MCP Server 刻意不暴露核准工具，防止 AI 自行放行）。

---

## 快速啟動

```bash
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"
cp .env.example .env
.venv/bin/okx-agent web
```

開啟瀏覽器造訪 **`http://127.0.0.1:8000`**，切換至 **「⚙️ 裝備與 API 設定」** 分頁即可完成：
1. 設定本機安全 PIN 鎖與檢查 Keychain／CSRF 狀態。
2. 新增或切換多組 OKX 金鑰槽位（`paper` / `demo` / `read_only` / `live_trade`），安全存入 Keychain 並一鍵測試連線。
3. 填入自有雲端 LLM 金鑰（存入 Keychain）、調整監控白名單幣種、主副 K 線週期（`1D + 4H`）與背景巡檢間隔（預設每 4 小時）。

---

## 常用 CLI 指令一覽

```bash
.venv/bin/okx-agent status            # 查看帳戶餘額、持倉、作用中金鑰槽位、待審批單與風控參數
.venv/bin/okx-agent profiles          # 列出所有 OKX 金鑰槽位（僅顯示遮罩資訊，零明文）
.venv/bin/okx-agent approvals         # 列出等待人工確認的中長線交易提案（加 --all 看完整歷史）
.venv/bin/okx-agent approve <id>      # 人工複核並送出指定待審批提案（送單前會重跑硬風控）
.venv/bin/okx-agent reject <id> --reason "理由"  # 駁回指定待審批提案
.venv/bin/okx-agent market            # 拉取 OKX 1D (EMA200 + 90日回撤) + 4H 雙週期指標
.venv/bin/okx-agent web               # 啟動本地寶可夢儀表板 (http://127.0.0.1:8000)
.venv/bin/okx-agent run-cloud         # 使用自有雲端 API 執行一輪中長線分析
.venv/bin/okx-agent kill-switch on    # 立即啟動緊急停機
.venv/bin/okx-agent kill-switch off   # 解除緊急停機
.venv/bin/pytest                      # 執行全套自動化測試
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
