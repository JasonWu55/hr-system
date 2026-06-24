# HR AI System — 專案報告

> 面試題目實作報告 · 一套整合 REST API、MCP 工具服務、管理後台與 AI Agent 的 HR 系統

---

## 🚀 使用方法（How to use）

**Dashboard（管理後台）：https://hr.whl.tw**

1. 開啟 **https://hr.whl.tw**，以管理員密碼登入（`ADMIN_PASSWORD`）。
2. 進入後台後即可操作：
   - **API Keys** — 產生 / 列出 / 撤銷 API 金鑰（新金鑰明文僅顯示一次）。
   - **Employees** — 員工目錄、新增員工。
   - **Leave** — 請假審核：核准 ✅ / 駁回 ❌（可加駁回理由）。
   - **Attendance** — 各員工打卡紀錄與工時。
   - **Balances** — 各假別剩餘 / 已用天數。
   - **Knowledge** — 檢視 AI 知識庫的 HR 政策文件。
3. **AI 助理（Telegram）**：對 Bot 直接用中文或英文發問，例如
   - 「我還剩幾天特休？」
   - 「幫我請明天的特休」
   - 「連續病假幾天要附診斷證明？」
   - 也可以傳一張照片（例如診斷證明），Agent 支援圖片輸入；回覆會即時串流顯示。

> 後台瀏覽器只與 Dashboard 同源溝通（簽章 Cookie）；真正的 HR API 憑證只存在伺服器端，瀏覽器永遠拿不到。

[TOC]

---

## 1. 題目理解與目標

打造一套 HR 員工系統，需求拆解為四個層次：

1. **HR 業務系統** — 員工、請假（申請 → 審核 → 核准/駁回）、剩餘假期查詢、出勤打卡。
2. **REST API** — 以標準 HTTP API 暴露上述能力，可被人與程式呼叫。
3. **MCP Server** — 將 HR 操作包裝成 **MCP 工具**，讓 AI Agent 能安全地呼叫。
4. **AI Agent** — 以 **Telegram** 為前端，具備 **RAG**（HR 政策問答）、**記憶**、**多模態**（圖片）、
   **多 Agent 協作** 與 **串流回覆**。

額外補上一個 **管理後台（Dashboard）**，讓 HR 管理者能用瀏覽器完成審核與金鑰管理，而不必手動打 API。

---

## 2. 系統架構

```mermaid
flowchart TD
    U[Telegram 使用者] -->|文字 / 圖片| AG

    subgraph AGENT[agent-telegram · Agno Team]
      AG[Team Router]
      PA[policy_agent<br/>RAG 政策問答]
      HA[hr_actions_agent<br/>HR 操作]
      AG --> PA
      AG --> HA
    end

    PA -.->|RAG| KB[(向量庫<br/>LanceDB / Chroma)]
    OL[Ollama bge-m3] -.->|embeddings| KB
    DOCS[docs/*.md<br/>11 份 HR 政策] -.->|ingest| KB
    AG -.->|記憶 per session| MEM[(SQLite)]

    HA -->|MCP streamable-HTTP<br/>Bearer = managed key| MCP[hr-mcp · 9 tools]
    MCP -->|HTTP + Bearer 轉發| API

    B[管理者瀏覽器] -->|簽章 Cookie| DASH[hr-dashboard]
    DASH -->|server-side proxy<br/>Bearer = admin token| API[hr-api · FastAPI + SQLite]
```

| 服務 | 技術 | Port | 角色 |
|---|---|---|---|
| `hr-api` | FastAPI + SQLModel + SQLite | 8001 | HR REST API：員工、請假/審核、假期餘額、出勤、API Key 管理 |
| `hr-mcp` | FastMCP 3.x（streamable-HTTP） | 8000 | 把 HR 操作包成 9 個 MCP 工具，每次請求驗證金鑰 |
| `hr-dashboard` | FastAPI + Jinja2 + Tailwind/Alpine（CDN） | 8002 | 管理後台：金鑰、員工、請假審核、出勤、餘額、知識庫 |
| `agent-telegram` | Agno v2 + python-telegram-bot v22 | — | AI Agent（Team + RAG + 記憶 + 多模態），Telegram 前端 |

全部以 Docker Compose 編排；**Ollama 為外部服務**，透過 `OLLAMA_HOST` 指向已 pull 好 `bge-m3` 的伺服器。

---

## 3. 技術選型與理由

| 主題 | 決策 | 理由 |
|---|---|---|
| Agent 框架 | **Agno v2** | 原生支援 MCP client、記憶、RAG、多模態、多 Agent Team、串流，整合成本最低 |
| LLM | **OpenAI 相容 API**（`OPENAI_BASE_URL`） | 與供應商解耦，可換任何提供 `/v1/chat/completions` 的 gateway |
| Embedding | **Ollama `bge-m3`** | 本地、離線、多語；對中文 HR 文件檢索表現佳 |
| 向量庫 | **LanceDB（hybrid）/ Chroma** | LanceDB 向量+關鍵字混合檢索；Chroma 為純 CPU 後備（不需 AVX2） |
| 資料庫 | **SQLite + SQLModel** | 單檔、零維運、Docker 內即用；SQLModel 同時是 ORM 與 Pydantic 驗證 |
| MCP 傳輸 | **streamable-HTTP**（`/mcp`） | 容器間以網路呼叫、支援串流；手寫工具比 auto-from-FastAPI 對 Agent 更友善 |
| Telegram | **python-telegram-bot v22**（async） | 成熟的 async API；以節流的 `editMessageText` 實作串流 |

---

## 4. 各元件設計

### 4.1 hr-api（REST API）

- **資料模型**：`Employee`（自關聯 `manager_id`）、`LeaveType`、`LeaveBalance`（員工×假別×年度，
  `quota`/`used_days`）、`LeaveRequest`（`pending`→`approved`/`rejected`）、`Attendance`、`ApiKey`。
- **請假流程**：`POST /leave` 計算天數（含頭尾，`end-start+1`）並驗證餘額足夠 → 狀態 `pending`；
  `approve` 時**原子性**扣除餘額且**冪等**（重複核准不重複扣），餘額不足回 400。
- **啟動種子**：自動建立 3 種假別（特休 14 / 病假 30 / 事假 14）與 4 名員工，並為每人建立當年度餘額。
- **主要端點**：員工 CRUD/餘額、請假申請/查詢/核准/駁回、打卡上/下班/查詢、API Key 管理、健康檢查。

### 4.2 安全與認證（重點設計）

題目雖未要求，但「讓 AI 能呼叫 HR 系統」必然牽涉憑證安全，因此設計了一套**分層金鑰**機制：

- **兩種憑證**：`HR_ADMIN_TOKEN`（超級權限，管理金鑰、略過 scope）與**受管 API Key**（帶 `read`/`write` scope）。
- **儲存**：金鑰以 `prefix + SHA-256(secret)` 保存，比對採 **constant-time**（`hmac.compare_digest`），
  明文只在建立時顯示一次。
- **MCP 每請求驗證**：`hr-mcp` 收到 Bearer 後，**每次**呼叫 hr-api `GET /apikeys/validate` 驗證並取得 scope，
  再把該 token 轉發給下游 — 後台撤銷金鑰可**即時生效、免重啟**。
- **Dashboard 憑證隔離**：瀏覽器只持有簽章 session cookie；Dashboard 在伺服器端代理（proxy）並附上
  `HR_ADMIN_TOKEN`，瀏覽器永不接觸 HR API 憑證，也省去 CORS。
- **向後相容**：`MCP_BEARER` 在啟動時被種成一把受管金鑰，舊設定仍能運作，之後可在後台輪替。

### 4.3 hr-mcp（MCP 工具）

以 FastMCP 暴露 9 個工具，皆薄包裝對應的 hr-api 端點：
`get_employee`、`list_employees`、`get_leave_balance`、`apply_leave`、`list_leave_requests`、
`approve_leave`、`reject_leave`、`clock_in`、`clock_out`。

### 4.4 hr-dashboard（管理後台）

- 零建置（Tailwind 靜態 CSS + Alpine.js/Lucide via CDN + Jinja2）。
- 登入：密碼以 constant-time 比對 → Starlette 簽章 session cookie（`itsdangerous`，金鑰 `DASHBOARD_SECRET`，
  缺少則拒絕啟動）。
- 頁面：總覽 KPI、API Keys、員工、請假審核（核准/駁回）、出勤、餘額、知識庫檢視。
- 知識庫讀取做了 **path-traversal 防護**（限定 `.md` 且須在 `DOCS_PATH` 內）。

### 4.5 agent（Agno AI Agent）

- **多 Agent Team**：`policy_agent`（RAG 政策問答）+ `hr_actions_agent`（MCP 操作），由 router 依問題分派。
- **RAG**：11 份中文 HR 政策（`docs/*.md`）以 `bge-m3` 嵌入；首次對話時**惰性匯入**，Ollama 不可用時**降級**
  （仍可執行操作，政策回答暫無依據）。
- **記憶**：以 `session_id` 持久化於 SQLite，注入最近 5 輪對話，支援多輪指代（如「那病假呢？」）。
- **多模態**：可接收圖片 bytes（如診斷證明）。
- **Telegram 串流**：將回覆即時串流進單一訊息，節流 in-place 編輯（≥0.7s 或累積 60 字才更新），
  超過 ~4000 字自動續訊息，並處理 `RetryAfter`、「message not modified」等 Telegram 邊界情況。

---

## 5. 測試

- **hr-api（pytest）**：健康檢查開放、無憑證 401、admin 全流程（建員工→自動建餘額→請假→列待審→
  超額擋下→核准扣額→冪等核准→駁回→打卡），受管金鑰生命週期（建/列不外洩明文/讀寫 scope/撤銷後 401）、
  `/apikeys/validate`、`MCP_BEARER` 相容 shim。
- **hr-mcp**：工具探索、認證（無/錯 token 拒絕）、完整請假流程（查餘額→請特休→核准→餘額正確遞減）。
- **agent**：`test_bot_stream.py` 以單元測試覆蓋串流節流、no-op 跳過、空值後備、`RetryAfter` 重試、
  溢出續訊息、`BadRequest` 處理（不需網路）；`test_agent.py` / `test_rag.py` 需實機 MCP + Ollama。

---

## 6. 取捨與後續

**有意識的簡化**

- 以 SQLite 取代外部 DB：單檔、Docker 即用；資料量變大或需並發寫入時再換 Postgres。
- 後台採 CDN 零建置前端：免 Node 建置鏈；要更嚴格的 CSP/離線部署時再導入打包流程。
- 部分審核動作的審核人 ID 在後台以預設值帶入：可在加入後台多帳號/角色後改為登入者身分。

**可延伸方向**

- 後台多管理員帳號與 RBAC、稽核日誌。
- 假別規則引擎（年資加給、特休結算）與通知（核准/駁回主動推播）。
- RAG 加入 reranker 與引用出處顯示；知識庫支援上傳與版本控管。
- 將 session cookie 強制 `Secure`、加上 rate limiting 與更完整的觀測性（metrics / tracing）。

---

## 7. 快速啟動（開發者）

```bash
cp .env.example .env        # 填入 OPENAI_*, MCP_BEARER, TELEGRAM_BOT_TOKEN, OLLAMA_HOST,
                            # 以及後台密鑰 HR_ADMIN_TOKEN / ADMIN_PASSWORD / DASHBOARD_SECRET
docker compose up -d --build
```

- HR API 文件：http://localhost:8001/docs
- MCP 端點：http://localhost:8000/mcp
- 後台：http://localhost:8002 （正式環境：https://hr.whl.tw）

> 機密請以 `openssl rand -hex 32` 產生；正式環境請將後台置於 TLS 之後。
