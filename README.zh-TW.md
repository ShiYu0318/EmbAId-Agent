<div align="center">

<img src=".github/assets/brand/logo-rounded.png" alt="EmbAId Agent logo" width="112" />

# EmbAId Agent

**一段 `<script>`，把 AI 助理嵌入任何網站。它只根據你自己的內容回答、標出每個答案的出處，證據不足時就直說不知道。**

可自架、支援多語，而且從頭到尾都看得到內部運作：爬取網站或上傳文件、測試並調整助理的外觀，
貼上一段程式碼，接著就能在你自己架設的後台裡看到每一個提問、檢索軌跡和沒答出來的知識缺口。

[English](README.md) · **繁體中文**

[![CI](https://github.com/ShiYu0318/EmbAId-Agent/actions/workflows/ci.yml/badge.svg)](https://github.com/ShiYu0318/EmbAId-Agent/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-black.svg)](LICENSE)
[![Python](https://img.shields.io/badge/Python-3.13-black.svg)](https://www.python.org/)
[![Node](https://img.shields.io/badge/Node-20%2B-black.svg)](https://nodejs.org/)
[![TypeScript](https://img.shields.io/badge/TypeScript-5-black.svg)](https://www.typescriptlang.org/)

[官方網站](https://embaid-agent.vercel.app) · [快速開始](#快速開始) · [產品導覽](#產品導覽) · [運作原理](#系統架構)

第一次接觸這個專案？請先讀 [CONTRIBUTING.zh-TW.md](CONTRIBUTING.zh-TW.md)，了解開發檢查、模組分工、
commit 規範與 PR 流程；審查責任見 [MAINTAINERS.md](MAINTAINERS.md)，安全問題的私下回報方式見
[SECURITY.md](SECURITY.md)，專案用語見 [GLOSSARY.md](GLOSSARY.md)。

</div>

<p align="center">
  <img src=".github/assets/screenshots/demo-zh-TW.gif" alt="EmbAId Agent 官網串流回答並附來源，顯示檢索步驟，再婉拒文件未涵蓋的提問。" width="880" />
</p>

<p align="center"><sub>以本機啟動的 EmbAId Agent 官網、API 和 Ollama 實際錄製。</sub></p>

---

## 目錄

**認識它**

- [一眼看懂](#一眼看懂)
- [畫面截圖](#畫面截圖)
- [產品導覽](#產品導覽)
  - [訪客看到什麼](#訪客看到什麼)
  - [網站管理者用什麼](#網站管理者用什麼)
  - [開發者接什麼](#開發者接什麼)
- [設計原則](#設計原則)

**運作原理**

- [系統架構](#系統架構)
- [Agent 推理流程](#agent-推理流程)
- [回答是怎麼產生的](#回答是怎麼產生的)
- [RAG 管線詳解](#rag-管線詳解)
- [知識匯入流程](#知識匯入流程)
- [知識缺口循環](#知識缺口循環)
- [訪客模式](#訪客模式)
- [評估與研究](#評估與研究)
- [發展路線](#發展路線)

**跑起來**

- [快速開始](#快速開始)
  - [引導式本機啟動](#引導式本機啟動)
- [建立你的第一個 Agent](#建立你的第一個-agent)
- [設定](#設定)
- [疑難排解](#疑難排解)

**串接它**

- [嵌入 Widget](#嵌入-widget)
- [Chrome 擴充功能](#chrome-擴充功能)
- [使用 SDK](#使用-sdk)
- [MCP 與 WebMCP](#mcp-與-webmcp)

**參考資料**

- [API 參考](#api-參考)
- [串流事件](#串流事件)
- [錯誤代碼](#錯誤代碼)
- [資料模型](#資料模型)
- [安全模型](#安全模型)
- [可觀測性](#可觀測性)
- [部署](#部署)

**關於專案**

- [技術棧](#技術棧)
- [專案結構](#專案結構)
- [測試](#測試)
- [參與貢獻](#參與貢獻)
- [授權](#授權)

---

## 一眼看懂

EmbAId Agent 把你手上已有的內容（網站、PDF、Word、Markdown、Notion、Google Docs）變成一個住在你網站上的助理。
訪客提問時，Agent 先依對話脈絡改寫問題，同時用向量檢索和關鍵字檢索搜尋你的內容，把候選段落融合、重新排序，
只有在最好的證據超過信心門檻時才回答。回答逐字串流，並附上編號引用。證據太弱時，Agent 會用訪客的語言如實說明，
這個問題則進入一個佇列，讓你起草、審閱並發布缺少的答案。

| 你是 | 你得到 |
| --- | --- |
| **訪客**，在嵌入 EmbAId 的網站上 | 會顯示處理步驟、引用所用頁面、提供延伸問題，而且不知道時會承認的助理。裝了 Chrome 擴充功能，在任何公開網站上都能用同一個助理，不需要帳號。 |
| **網站管理者** | 三步驟的快速設定、能看到每個段落的知識庫、即時預覽的客製化工作室、安裝驗證、對話紀錄、檢索軌跡、數據分析，以及把婉拒轉成新內容的知識缺口佇列。 |
| **開發者** | 一套搭配 Server-Sent Events 的 HTTP API、有型別的 TypeScript 與 Python SDK、有簽章的 Webhook、給本機 Agent 用的 MCP 伺服器、Widget 內建 WebMCP，而且檢索的每個階段都在可替換的介面後面。 |
| **研究者** | 有上限、全程留下軌跡的 RAG 管線，以及可重現的評估工具：BEIR 消融實驗、爬蟲比較、中英雙語校園測試集、HyDE、圖譜重排序與證據批判實驗。 |

**這個 repo 包含什麼**

| 元件 | 說明 |
| --- | --- |
| [API](apps/api) | FastAPI 服務：驗證與多租戶、匯入工作、混合檢索、回答生成、數據分析、Webhook、訪客模式。唯一會寫入持久狀態的元件。 |
| [後台](apps/dashboard) | 給網站管理者的 Next.js 後台：快速設定、知識庫、工作室、嵌入、對話、軌跡、缺口、分析、設定。中英雙語、淺色與深色主題。 |
| [Widget](apps/widget) | 嵌入網頁的助理：Shadow DOM、零執行期依賴、即時推理步驟、引用、延伸問題、回饋、WebMCP。 |
| [Chrome 擴充功能](apps/extension) | 在任何網站上，根據目前頁面和同站最多 20 個爬取頁面提供訪客模式回答。 |
| [SDK](packages/sdk-js) | `@embaid/sdk-js`，支援串流對話與管理操作的型別化用戶端。 |
| [Python SDK](packages/sdk-python) | `embaid`，同樣功能的 Python 版，提供同步與 asyncio 兩種用戶端。 |
| [MCP 伺服器](tools/embaid_mcp) | 讓受信任的本機 MCP host 檢視專案，並在使用者核准後新增筆記或啟動爬取。 |
| [環境檢查、Bootstrap、安裝精靈與互動式 Launcher](tools/setup_cli) | Doctor 檢查 macOS Apple Silicon、Windows 10/11 x64 與受支援 Linux 部署環境。Bootstrap 與安裝精靈支援 macOS Apple Silicon、原生 Debian 12/13 或 Ubuntu 22.04/24.04 LTS（64 位元 x86_64，排除 WSL），以及原生 Windows 10/11 x64。Launcher 僅支援文件列出的 macOS Apple Silicon 本機設定。 |
| [評估工具](tools) | 可重現的檢索、爬蟲、切塊、提示壓縮與回答品質實驗。 |
| [官網](apps/landing) | 靜態行銷網站，有 WebGL 首屏，並以真正的 Widget 當現場示範。 |

**不需要任何外部服務。** 預設設定使用 SQLite、FAISS 和行程內的工作執行器，所以一個指令、不用 Docker
就能啟動完整實例。搭配 Ollama 的話，連雲端模型都不需要。

---

## 畫面截圖

| | |
| --- | --- |
| ![官網首屏](.github/assets/screenshots/landing-hero-zh-TW.webp) | ![官網介紹區](.github/assets/screenshots/landing-intro-zh-TW.webp) |
| ![後台總覽](.github/assets/screenshots/dashboard-overview-zh-TW.webp) | ![後台測試助理](.github/assets/screenshots/dashboard-playground-zh-TW.webp) |
| ![知識庫](.github/assets/screenshots/dashboard-knowledge-zh-TW.webp) | ![客製化工作室](.github/assets/screenshots/dashboard-studio-zh-TW.webp) |
| ![對話歷史](.github/assets/screenshots/dashboard-conversations-zh-TW.webp) | ![數據分析](.github/assets/screenshots/dashboard-analytics-zh-TW.webp) |

---

## 產品導覽

| | |
| --- | --- |
| ![EmbAId Agent 官網的附引用回答](.github/assets/screenshots/widget-answer-zh-TW.webp) | ![助理婉拒文件未涵蓋的提問](.github/assets/screenshots/widget-refusal-zh-TW.webp) |

### 訪客看到什麼

**嵌入網頁的助理。** 一段 script 就會在頁面加上啟動按鈕。面板在 Shadow DOM 裡渲染，所以宿主網站的 CSS
碰不到它，它的 CSS 也不會外洩。

- **即時推理步驟。** 伺服器執行的每個階段（理解、搜尋、重排序、撰寫或婉拒）都會顯示成一個步驟，轉圈圖示完成後變成勾勾，
  回答開始後收合成「思考了 2.4 秒」。這些步驟是伺服器送來的事件，不是預錄的動畫。
- **串流、附引用的回答。** 文字逐字輸出，遇到標點會稍微停頓，讀起來節奏自然。Markdown 直接渲染，編號引用可開啟來源頁面。
- **誠實婉拒。** 低於信心門檻時，Agent 會用訪客的語言說明文件沒有涵蓋這個問題，並替網站管理者記錄缺口。
  試圖推翻系統指示的要求同樣會被婉拒，但不會進入佇列，因此永遠不會變成待撰寫的內容。
- **需要時有真人接手。** 管理者開啟聯絡表單後，問題被婉拒的訪客可以留下聯絡方式，旁邊會顯示管理者的隱私說明。預設關閉。
- **開場與延伸問題。** 開場問題由爬取的內容、以專案的語言產生，每一題在提供前都先確認答得出來。回答後最多提供兩個延伸問題，引導下一步。
- **對話由訪客掌控。** 回答到一半可以停止，已經出現的內容會留在畫面和對話紀錄裡。按一下就能開始新對話。
  對話預設在關閉分頁時結束；管理者也可以選擇讓它跨分頁、跨造訪保留，直到最後一則訊息的一天後。
- **狀態與回饋。** 在線、思考中、輸入中的狀態、已讀標示、每則回答都能按讚或倒讚（倒讚可以附上原因），網路中斷時可以重試。
- **語言。** 回覆跟隨最新一個問題的語言（可辨識中文、英文、日文），否則沿用對話或專案的語言設定。

**Chrome 擴充功能。** 在已經嵌入 EmbAId 的網站上，工具列圖示會顯示 ✓，點開就是該網站自己的助理。
在其他網站上，它會以[訪客模式](#訪客模式)開啟同一個 Widget：立刻根據你正在讀的頁面回答，同時瀏覽器在背景讀取該網站最多
20 個公開頁面。內容不會存進任何專案，私有索引閒置一小時後就刪除。

### 網站管理者用什麼

後台依照實際工作順序編排：先設定、再檢查回答、然後持續改進。

| 區域 | 在這裡做什麼 |
| --- | --- |
| **快速設定** | 三個步驟，依專案實際狀態自動打勾：*加入內容*（網址或檔案）、*試用並調整風格*（角色、顏色、一個測試問題）、*上線*（複製嵌入程式碼）。順序不限，三步都完成會播放一段小小的慶祝動畫。 |
| **專案** | 每個專案一張卡片，顯示模型、對話數與婉拒率。範本（客服、銷售、技術文件、內部知識）會預先填好提示詞、招呼語和開場問題。 |
| **總覽** | 依缺口、待審草稿、婉拒率、過期文件與金鑰安全計算出建議的下一步；KPI 附迷你趨勢圖。 |
| **知識庫** | 來源以資料夾呈現，裡面是爬到的頁面。每份文件顯示狀態、類型、段落數與估計的 token 數；點開可看擷取出的文字和段落。可以啟用或停用文件的檢索、設定有效期間、加標籤、重新命名、重新索引來源，刪除前會先確認。 |
| **客製化工作室** | 名稱、頭像、招呼語、角色、配色、啟動按鈕、版面、開場問題、對話保留方式和聯絡表單，以真正的 Widget 即時預覽。根據你網站產生的開場問題，一鍵就能採用。 |
| **嵌入** | 可公開金鑰、允許使用各金鑰的網站、嵌入程式碼，以及安裝驗證：第一個來自真實網站的對話出現時就會變綠。 |
| **對話** | 每段對話的頻道（Widget、後台、API）、回答、信心分數與回饋；可匯出 CSV，也可以刪除一段，或某位訪客的全部對話。 |
| **檢索軌跡** | 任何一則回答的改寫後查詢、各後端的命中結果與排名分數、融合與可信度加權、重排序分數、實際使用的段落（以頁面標題加摘錄標示）、信心分數與門檻的比較、使用的模型，以及各階段耗時。 |
| **聯絡請求** | 問題被婉拒後希望由真人回覆的訪客：原本的問題、聯絡方式和對話。可以標為已處理，或連同聯絡方式一起刪除。表單在客製化工作室開啟。 |
| **知識缺口** | 依被問次數排序的未回答問題。根據相關段落起草答案，補上標示 *[待補]* 的地方，核准後直接索引回知識庫。詳見[知識缺口循環](#知識缺口循環)。 |
| **品質測試** | 最多 50 個必須持續答對的問題，各自設定預期結果（回答或婉拒），也可以指定必須引用的文件。更換模型、設定或內容後執行一次：變差的排在最前面，並列出前後兩次的回答和不同的設定。 |
| **數據分析** | 對話與訊息數、每日回答與婉拒、相對門檻的信心分布、頻道、滿意度、token 用量與過期文件，可看 7、30 或 90 天並附期間比較，每張圖表都有資料表檢視。 |
| **設定** | 每個專案的名稱、語言、對話與嵌入模型、回答行為、檢索調校、對話保留天數、每月 token 上限和 Webhook；帳號資料、密碼、組織、主題與語言；刪除專案前需要輸入專案名稱的危險區域。 |

整個後台都有：⌘K 指令面板可搜尋頁面、動作和專案（中英文關鍵字都行）、淺色與深色主題、可收合側邊欄，
而且每個控制項都有給螢幕閱讀器的名稱。

### 開發者接什麼

| 串接方式 | 用途 |
| --- | --- |
| [Widget 嵌入程式碼](#嵌入-widget) | 把助理放到任何你能控制的頁面。 |
| [REST 與 SSE API](#api-參考) | 從自己的後端或 App 提問，並串流接收回答事件。 |
| [TypeScript SDK](#使用-sdk) | 同上，但事件有型別，還能用私密金鑰呼叫所有管理操作。 |
| [Webhook](#可觀測性) | 以 HMAC 簽章的推送，回應 `document.indexed`、`knowledge_gap.created` 等事件。 |
| [MCP 伺服器](#mcp-與-webmcp) | 讓本機 Agent 讀取專案文件，並在核准後新增筆記或爬取網站。 |
| [WebMCP](#mcp-與-webmcp) | 讓瀏覽器 Agent 開啟 Widget，放入一個可編輯的問題，由訪客自己送出。 |

---

## 設計原則

| 原則 | 實際上代表什麼 |
| --- | --- |
| **寧可婉拒也不瞎猜** | 每個專案都有信心門檻，判斷證據夠不夠。低於門檻就不生成回答；訪客會聽到文件沒有涵蓋這個問題，缺口則被記錄下來。 |
| **回答可以追溯** | 每則回答都由檢索到的段落組成，並存下一份 `RetrievalTrace`：改寫後的查詢、各後端命中、融合與可信度分數、重排序分數、信心分數和各階段耗時。 |
| **推理過程看得到** | 伺服器執行的各個階段會在第一個字之前就串流給訪客，管理者在軌跡裡看到的也是同樣的階段。 |
| **你的資料，你的基礎設施** | 文件、向量和對話都存在你自己運行的儲存裡。除了呼叫你選的模型供應商之外，沒有任何東西離開你的部署，而那個供應商也可以是本機的 Ollama。 |
| **什麼都能換** | 搜尋後端、對話模型、嵌入模型和重排序器都在精簡的介面後面。從 SQLite+FAISS 換到 Postgres+pgvector 或 Qdrant，只要改一個設定。 |
| **內容不是一律平等** | 段落帶有可信度分數，文件帶有驗證日期。過期和低可信度的段落在檢索時會被降權，不在有效期間內的文件則完全不使用。 |
| **從頭到尾都能客製** | 名稱、頭像、招呼語、角色、配色、開場問題、系統提示詞、模型和門檻都以專案為單位，修改不必重新部署。 |
| **一開始就是多租戶** | 組織、專案、有範圍的金鑰、每把金鑰的來源白名單和速率限制，都是核心資料模型的一部分。 |
| **Widget 是客人** | Shadow DOM、零執行期依賴：它不會把樣式漏進宿主頁面，也不會被宿主樣式影響。 |
| **把失敗說清楚** | 錯誤帶有穩定的 `code`：被拒絕的網址、密碼錯誤、模型供應商拒絕金鑰或逾時。用戶端可以告訴使用者下一步怎麼做，而不是只顯示一般錯誤。 |

---

## 系統架構

所有用戶端都只跟一個 API 溝通。API 本身無狀態，持久資料存在關聯式資料庫、搜尋索引和物件儲存裡，所以可以水平擴展。

```mermaid
flowchart TB
    subgraph clients["用戶端"]
        widget["嵌入式 Widget<br/>Shadow DOM、原生 TS"]
        ext["Chrome 擴充功能<br/>訪客模式"]
        dash["後台<br/>Next.js 16 + React 19"]
        sdk["SDK、HTTP、Webhook"]
        mcp["MCP 伺服器<br/>本機 Agent"]
    end

    subgraph api["FastAPI 服務"]
        mw["中介層<br/>CORS · 安全標頭 · 速率限制"]
        auth["驗證<br/>JWT 工作階段 · API 金鑰 · 訪客裝置權杖"]
        routers["路由<br/>專案 · 內容 · 對話 · 訪客 · 洞察"]
        rag["建在 RAG 管線上的 Agent 流程<br/>理解 → 檢索 → 融合 → 重排序 → 門檻 → 撰寫"]
        jobs["匯入工作<br/>抓取 → 擷取 → 切塊 → 補上下文 → 嵌入 → 儲存"]
        guestidx["訪客索引<br/>存在記憶體，依裝置與網站區分"]
    end

    subgraph stores["狀態"]
        rdb[("關聯式資料庫<br/>SQLite 或 Postgres")]
        idx[("搜尋索引<br/>FAISS+FTS5 · sqlite-vec · pgvector · Qdrant")]
        obj[("物件儲存<br/>檔案系統或 S3 相容")]
        queue[("工作佇列<br/>Redis（arq）或行程內")]
    end

    subgraph providers["模型供應商"]
        chat["對話<br/>Anthropic · OpenAI · Ollama · Gemini · Mistral ·<br/>OpenAI 相容 · Azure · Bedrock · Vertex"]
        embed["嵌入<br/>OpenAI · Ollama · Gemini · 雲端"]
        rerank["重排序<br/>本機 cross-encoder · Cohere · Jina · Voyage"]
    end

    widget -->|"可公開金鑰"| mw
    ext -->|"裝置權杖"| mw
    sdk -->|"私密或可公開金鑰"| mw
    dash -->|"JWT"| mw
    mcp -->|"使用者存取權杖"| mw
    mw --> auth --> routers
    routers --> rag
    routers --> jobs
    routers --> guestidx
    rag --> rdb
    rag --> idx
    rag --> chat
    rag --> embed
    rag --> rerank
    jobs --> queue
    jobs --> obj
    jobs --> rdb
    jobs --> idx
    jobs --> embed
```

| 元件 | 職責 |
| --- | --- |
| **API**（`apps/api`） | 唯一寫入持久狀態的元件。負責驗證、多租戶、匯入、檢索、回答、分析、Webhook 和訪客模式，並在 `/widget.js` 提供建置好的 Widget。 |
| **後台**（`apps/dashboard`） | 網站管理者的主控台，以 JWT 呼叫 API。 |
| **Widget**（`apps/widget`） | 嵌入網頁的助理。啟動時用可公開金鑰向 API 讀取設定，所以改外觀不必重新部署。 |
| **Chrome 擴充功能**（`apps/extension`） | 開啟網站自己的 EmbAId 助理；在其他網站則以訪客模式開啟 Widget。 |
| **SDK**（`packages/sdk-js`） | 對話與管理介面的型別化用戶端。 |
| **Python SDK**（`packages/sdk-python`） | 以 Python 使用同樣的介面；測試會把每個呼叫與 API 自己的 schema 比對。 |
| **MCP 伺服器**（`tools/embaid_mcp`） | stdio 橋接器，把專案工具提供給本機的 MCP host。 |
| **官網**（`apps/landing`） | 靜態行銷網站，以真正的 Widget 當現場示範。 |

---

## Agent 推理流程

![詢問本機模型時的檢索軌跡](.github/assets/screenshots/dashboard-trace-zh-TW.webp)

回答不是單次的模型呼叫。API 在檢索管線上執行一個有上限的 Agent 流程，並透過之後也用來傳送回答的同一條 SSE
串流回報每個階段：

```mermaid
sequenceDiagram
    autonumber
    participant V as 訪客（Widget）
    participant A as EmbAId Agent API
    participant S as 搜尋索引
    participant M as 對話模型
    V->>A: POST /v1/chat 「可以退回信用卡嗎？」
    A-->>V: status: understand
    A->>M: 依最近幾輪對話改寫問題
    A-->>V: status: search（query = 「信用卡 退款方式」）
    A->>S: 向量 kNN ∥ BM25
    A-->>V: status: rerank（candidates = 18）
    A->>A: RRF 融合 · 可信度與時效加權 · cross-encoder
    alt 證據超過信心門檻
        A-->>V: status: compose（sources = 2，confidence = 0.91）
        A->>M: 附編號段落的依據式提示詞
        M-->>A: tokens
        A-->>V: token … token
        A-->>V: citations · follow-ups · trace · done(answered = true)
    else 證據太弱
        A-->>V: status: abstain（confidence 0.21，低於門檻 0.35）
        A-->>V: 誠實婉拒 · done(answered = false)
        A->>A: 記錄知識缺口
    end
```

| 階段 | 何時送出 | 附帶欄位 |
| --- | --- | --- |
| `understand` | Agent 開始處理問題 | — |
| `direct` | 開啟路由且訊息是閒聊；Agent 不檢索直接回覆 | `intent` |
| `search` | 改寫後的查詢送進混合檢索 | `query`、`round`（只在重試輪次） |
| `rerank` | 融合後的候選正在重新排序 | `candidates`、`round`（只在重試輪次） |
| `retry` | 開啟自適應檢索、證據低於門檻，且還有剩餘輪次 | `round`、`confidence`\*、`threshold` |
| `compose` | 證據通過門檻，正在撰寫回答 | `sources`、`confidence`\* |
| `abstain` | 證據沒有通過門檻 | `confidence`\*、`threshold` |

\* 由對話模型判斷證據時是 `null`，因為「有」或「沒有」不是分數；搜尋沒有找到任何段落時也是 `null`。

Widget 把這些事件變成即時的推理面板，後台的測試機器人也顯示同樣的階段。因為事件來自伺服器，訪客看到的就是
Agent 實際做的事。

**閒聊路由（選用）。** 設定 `QUERY_ROUTING_ENABLED=true` 後，問候、道謝、道別和簡短回應會略過檢索：`understand`
之後接著 `direct`，模型只根據角色設定寫一兩句回覆，不附來源，`done` 回報 `confidence: null`，也不會記為缺口。
英文、中文、日文的片語規則可以免費判斷；規則認不出的短訊息會再做一次小型模型檢查（`QUERY_ROUTING_MODEL_CHECK`）。
任何不確定的情況（較長的訊息、問句、含數字或連結、回覆澄清問題、模型錯誤）都照常檢索。軌跡會在 `route` 和
`route_method` 記錄判斷結果。

**自適應檢索（選用）。** 設定 `ADAPTIVE_RETRIEVAL_ENABLED=true` 後，最佳段落低於門檻的問題會再檢索一輪，而不是立刻婉拒。
對話模型寫出一個不同的搜尋查詢（覺得沒有查詢能幫上忙時回 `NONE`），Agent 再檢索一次，把新候選和先前的合併，
並同時對訪客原本的問題和新查詢評分。段落只有在對原問題仍至少拿到門檻一半的分數時，才能用新查詢的分數計算，
所以偏離主題的查詢無法把不相關的段落帶過門檻。對原問題的分數只算一次並重複使用。要不要再跑一輪由程式決定，
不是模型：只有證據仍低於門檻、而且已跑輪數少於 `MAX_RETRIEVAL_ROUNDS`（預設 2，最多 3）時才會繼續。
每個額外輪次都會串流 `retry`、`search` 和 `rerank`，軌跡在 `rounds` 列出每一輪。

這個流程刻意設了上限：一次改寫、一輪檢索（或有上限的幾輪）、一次判斷。開放式的工具使用列在[發展路線](#發展路線)；
事件協定已經為此預留了空間，因為用戶端會渲染收到的任何階段。

---

## 回答是怎麼產生的

一次 `POST /v1/chat` 請求會跑完這條管線。選用階段由設定開關，每個階段都會計時並記錄在軌跡裡。

```mermaid
flowchart TD
    q["收到的問題<br/>+ 對話紀錄"] --> rewrite["查詢改寫<br/>依最近對話補足<br/>代名詞與省略"]

    rewrite --> fan{{"平行檢索"}}
    fan --> vec["向量檢索<br/>嵌入 kNN"]
    fan --> lex["關鍵字檢索<br/>BM25 + jieba + OpenCC"]

    vec --> fuse["Reciprocal Rank Fusion<br/>正規化後，每個清單都排第一<br/>的段落得 1.0"]
    lex --> fuse

    fuse --> weight["可信度與時效加權<br/>final = rrf × w"]
    weight --> rr["Cross-encoder 重排序<br/>查詢補上網站名稱"]
    rr --> topk["取前 K 個，丟掉弱段落"]

    topk --> gate{"最高分 ≥<br/>confidence_threshold？"}
    gate -->|"否"| refuse["用訪客的語言婉拒<br/>記錄知識缺口，除非訊息<br/>試圖推翻系統指示<br/>answered = false"]
    gate -->|"是"| prompt["依據式提示詞<br/>編號段落 + 角色設定<br/>+ 引用規則"]

    prompt --> stream["透過 SSE 串流 token"]
    stream --> emit["引用、延伸問題、軌跡、done"]
    emit --> store["儲存訊息、用量與軌跡"]
```

**為什麼要融合，而不只用向量。** 向量檢索擅長換句話說，卻不擅長產品代碼、錯誤訊息、專有名詞這類精確字串；
關鍵字檢索剛好相反。Reciprocal Rank Fusion 依排名而不是分數合併兩者，所以兩個後端的分數不需要可比較。
除以 `n_lists / (k + 1)` 讓結果容易解讀：在每個清單都排第一的段落剛好得 `1.0`。這個分數只說明哪個段落
最好：離題問題的最佳段落也會一樣高分，所以絕不能只靠融合分數決定要不要回答。

**為什麼在門檻前加權。** 半年沒人驗證過的文件，不該和剛審閱過的文件用同一個標準過關，所以可信度加權在門檻讀取分數之前套用。
門檻本身讀的是重排序器的分數；見[已知限制](#6-cross-encoder-重排序)。

**為什麼重排序查詢要補上網站名稱。** 訪客常問「你們的電話是幾號？」或「貴校校長是誰？」，卻不會提到網站名稱。
Cross-encoder 拿這個問題去比對標題是「聯絡我們 – 國立中央大學」的頁面，無法知道「貴校」指的就是那所大學。
當多數頁面標題都有同一個網站名稱時，遇到問「你們」、「你的」、「本校」或「貴校」的問題，重排序查詢就會補上它。
在國立中央大學網站的端對端測試中，這讓這類問題從婉拒變成有信心、附引用的回答。

---

## RAG 管線詳解

### 1. 匯入與切塊

| 步驟 | 做了什麼 | 備註 |
| --- | --- | --- |
| 載入 | 解析 PDF、DOCX、PPTX、XLSX、EPUB、Markdown 和純文字（投影片、工作表和章節會變成段落標題，表格每一列都保留欄位名稱；講者備忘稿、隱藏的投影片和工作表不會匯入）；網頁縮減成可讀內容；文字以 UTF-8、Big5 或 GB18030 解碼 | 每個檔案 25 MB |
| 切塊 | `CHUNK_STRATEGY=auto` 會把有 Markdown 標題的文件依章節切開，保留章節路徑當上下文；其他文字則遞迴地在放得下的最大自然邊界切開（標題、段落、行、中英文句末標點，最後是字詞） | 800 字元，重疊 120 |
| Contextual Retrieval | 對話模型根據文件開頭和段落前後的文字，為每個段落寫一句話，說明它在文件中的位置；這句話和段落一起嵌入，但不會出現在引用裡 | 預設開啟，並發數有上限 |
| 嵌入 | 段落分批嵌入 | — |
| 建立索引 | 向量存進 FAISS（正規化向量的內積）、sqlite-vec、pgvector 或 Qdrant；文字存進 SQLite FTS5（BM25）、Postgres `tsvector` 或 Qdrant 的關鍵字索引 | — |

有重疊，跨越邊界的事實至少會完整出現在一個段落裡。中英混雜的內容有特別處理：中文標點（`。！？；`）視為句子邊界，
關鍵字檢索用 jieba 斷詞、用 OpenCC 統一繁簡，所以「退貨」和「退货」都能匹配。

### 2. 理解問題

問題提到前面的對話時（「那刷卡呢？」），Agent 會依最近的對話紀錄把它改寫成獨立的查詢。本身就完整的問題直接進入檢索。
軌跡會記錄原始問題和實際使用的查詢。

要求總結整份文件的問題（「這份文件在講什麼？」、「總結《入學指南》」）不像任何一個段落。問題指名一份文件，或專案只有一份文件時，
會直接用那份文件的開頭、摘要與結論章節，以及平均分布的其他段落回答，不經過搜尋。寫出完整標題時可以不加引號。
專案有好幾份文件而只說「這份文件」時，Agent 會反問是哪一份，最多列出四個標題供點選，不會記成知識缺口。

### 3. 混合檢索

向量檢索和關鍵字檢索**平行**執行，各自最多回傳 `RETRIEVAL_CANDIDATES` 筆（預設 30）。查詢還在嵌入時，關鍵字檢索就已經開始。

- **向量檢索**找出用不同字詞表達同一件事的段落（「退款期限」↔「退貨期間」）。
- **關鍵字檢索（BM25）**找出向量模型容易模糊掉的精確字串：產品代碼、錯誤訊息、條款編號、人名。

### 4. Reciprocal Rank Fusion

```
rrf(d) = Σ over lists  1 / (k + rank(d))      k = 60
normalized = rrf(d) / (n_lists / (k + 1))
```

### 5. 可信度與時效加權

```
w = base + (1 − base) · trust_score       （段落層級，0–1）
w = w · stale_penalty   若文件超過 staleness_days（預設 180）未驗證
score = rrf_normalized · w
```

### 6. Cross-encoder 重排序

融合後的短名單由 cross-encoder 重新評分，它會把查詢和每個段落放在一起讀（預設 `BAAI/bge-reranker-v2-m3`，
也可以用 Cohere、Jina 或 Voyage 的託管重排序器）。原始分數壓縮到 0–1 後成為段落分數；前 `RETRIEVAL_TOP_K` 個段落
（預設 6）進入下一步，若 `RERANK_MIN_SCORE` 大於 0，弱段落不會進入提示詞和引用。重排序器沒有安裝或執行失敗時，
保留融合後的順序，軌跡裡也不會有重排序耗時。

接著會略過和前面段落幾乎相同的內容（例如同一則公告發布在兩個頁面），把位置讓給下一個段落。只差在數字或否定詞的版本會都保留。

> **已知限制。** 執行重排序時，cross-encoder 分數會取代經過可信度與時效加權的分數，所以這些乘數會影響短名單，
> 卻不影響最後的門檻。刻意結合兩者是[發展路線](#發展路線)的一部分。

### 7. 信心門檻

```
confidence = max(score over the top-K passages)
answer   if confidence ≥ project.confidence_threshold     （預設 0.35）
abstain  otherwise
```

分數來自重排序器。沒有安裝或執行失敗時，會問對話模型一次「這些段落有沒有答案」（`EVIDENCE_CHECK_ENABLED`，預設開啟），
回答「沒有」就婉拒；「有」和「沒有」都不是分數，所以兩種結果都回報 `confidence: null`，也不計入平均信心。這裡不用固定的 cosine 門檻：
在校園測試集上，`nomic-embed-text` 的 cosine 分不出離題的問題（見 [`tools/evidence_eval`](tools/evidence_eval/README.md)）。
軌跡的 `evidence_check` 會記錄由誰判斷，`/v1/system/status` 會回報這台伺服器能用哪一種。兩者都沒有時只剩融合後的名次，
離題的問題也會被回答。

婉拒是正式的結果之一：Agent 串流 `abstain`，用訪客的語言回覆文件沒有涵蓋這個問題，把訊息標為 `answered = false`，
並記錄一筆經過正規化、去重、附出現次數的知識缺口。

### 8. 依據式生成

提示詞包含角色設定與系統提示詞、編號段落，以及「只能根據這些段落回答，並標出每個事實來自哪個段落」的指示。
回答串流時，這些代號會依第一次出現的順序換成引用編號，指向不存在段落的代號會被移除，來源清單也只保留引用到的段落，
所以文字裡的 `[2]` 就是第二個來源。小型模型常把對的事實標成錯的代號，因此每個代號會先和所在的句子比對：標出的段落
沒有句子裡的數字和用詞，而且另一個段落明顯有時，就改引用那個段落（[效果量測](tools/citation_eval/README.md)）。模型沒有標出任何段落時，會列出它拿到的所有段落。
`INLINE_CITATIONS_ENABLED=false` 會移除編號，並一律列出全部段落。

引用對應到文件標題、網址，PDF 還會附上頁碼（記錄頁碼之前索引的文件，要重新索引後才會顯示）。被引用的句子裡如果有
來源找不到的數字，後台的對話頁會標出來供管理者檢查，訪客不會看到（[選用這個做法的依據](tools/support_eval/README.md)）。

重複的來源資訊會換成簡短的參照（`CONTEXT_COMPRESSION_ENABLED`，預設開啟）以節省 token。Token 透過 SSE 串流，
最多建議兩個延伸問題。接著儲存訊息、所有模型呼叫的 token 用量和軌跡。

---

## 知識匯入流程

匯入是非同步的：工作一排進佇列 API 就回應，後台會追蹤每個來源的進度，所以大型爬取不會卡住任何請求。

```mermaid
flowchart LR
    subgraph sources["來源"]
        up["上傳檔案<br/>PDF · DOCX · PPTX · XLSX<br/>EPUB · Markdown · 純文字"]
        crawl["網站爬取<br/>同源 BFS"]
        sm["Sitemap"]
        conn["Notion · Google Docs"]
    end

    subgraph expand["探索與擷取"]
        robots["robots.txt · 轉址檢查<br/>限速抓取"]
        readable["可讀內容<br/>移除跨頁重複的選單<br/>保留頁尾聯絡資訊"]
        play["Playwright 備援<br/>靜態 HTML 太少時"]
        scr["Scrapling 選擇器<br/>依主機設定，選用"]
    end

    subgraph process["處理"]
        parse["解析與解碼<br/>utf-8 · big5 · gb18030"]
        ocr["掃描 PDF 的 OCR<br/><i>選用</i>"]
        chunkit["依章節或<br/>遞迴切塊"]
        ctx["每個段落的<br/>定位說明"]
        emb["分批嵌入"]
    end

    subgraph out["儲存"]
        docrow["文件資料列<br/>雜湊 · token · 狀態"]
        chunks["段落資料列<br/>+ 可信度分數"]
        index[("向量 + 關鍵字索引")]
        hook["webhook: document.indexed"]
    end

    up --> parse
    crawl --> robots --> readable --> parse
    sm --> readable
    conn --> parse
    readable -.->|"內容太少"| play -.-> parse
    robots -.->|"有設定的主機"| scr -.-> parse
    parse -.-> ocr -.-> chunkit
    parse --> chunkit --> ctx --> emb
    emb --> docrow --> chunks --> index --> hook
```

**爬取。** 爬蟲只停留在給定的來源網域，遵守 `robots.txt`，每一次轉址都依位址政策檢查，請求之間有延遲，
並在頁數上限停止（預設 25，可依來源調整）。Sitemap（包含巢狀 sitemap）會預先填入佇列。安裝 `crawl` extra 後，
靜態 HTML 擷取到的文字太少的頁面會改用無頭瀏覽器渲染。對於列在 `CRAWL_CONTENT_SELECTORS` 的主機，
`scrapling` extra 只會擷取你指定的內容。

**擷取可讀內容，不是版面外框。** 導覽列、頁首、頁尾和側欄會被移除，但用一般 `div` 做的頁尾裡的聯絡資訊會保留。
放在主要內容裡的 CMS 選單、麵包屑和下拉選單，會依 class 名稱和連結密度辨識；只有跨頁重複出現的區塊才會被丟掉，
所以只出現在單一頁面的清單（例如某個學院的系所列表）會留下來。

**定期重新讀取。** 來源可以設定每天或每週重新讀取。內容沒變的頁面不會重新嵌入，暫時連不上的網站會在下一個週期再試。
API 程序每分鐘檢查一次到期的來源，有沒有 worker 都可以。

**進度看得到。** 每個來源都會回報目前步驟（抓取、解析、OCR、嵌入、儲存），失敗時說明是哪一步、為什麼失敗。
租約權杖確保每份文件只由一個 worker 處理，逾時的工作會被回收。網站上消失的頁面，只有在探索和索引都完整結束後才會刪除，
所以爬到一半的結果永遠不會刪掉好的內容。

**刪除會連帶處理。** 移除來源會一併移除它產生的文件和向量，一次爬取一個動作就能復原。

---

## 知識缺口循環

![知識缺口頁面顯示待處理的提問](.github/assets/screenshots/dashboard-gaps-zh-TW.webp)

婉拒是修正的起點，不是死路。

```mermaid
flowchart LR
    ask["訪客提問"] --> gate{"證據超過<br/>門檻？"}
    gate -->|"是"| answer["附引用的回答"]
    gate -->|"否"| gap["知識缺口<br/>正規化、計數"]
    gap --> draft["起草答案<br/>只用相關段落"]
    draft --> fill["管理者補上每個<br/>【待補充】空格"]
    fill --> approve["核准"]
    approve --> kb["索引進<br/>知識庫"]
    kb --> ask
```

1. **收集。** 低於門檻的問題會正規化並去重，附上出現次數，所以佇列依真實需求排序。試圖推翻 Agent 指示的要求會被婉拒，但不會進入佇列。
2. **起草。** 對話模型用專案的語言起草答案，只使用重排序器認為和問題相關的段落。沒有相關段落時，草稿是一份留空的範本而不是瞎猜，
   也不會呼叫模型。段落沒寫到的事實會標成「【待補充】」（英文為 *[To fill in]*）。
3. **核准。** 還有任何空格時無法核准，已經解決的缺口也不能再起草或發布。核准的答案會變成一份文件並立即索引，下一位訪客就能得到附引用的回答。
4. **重新檢查。** 內容有變動時，被問最多次的未解決問題（`GAP_RECHECK_LIMIT`，預設 20 題）會再走一次檢索和證據判斷，不需要訪客重問。
   現在答得出來的會加上標示，由你決定是否算解決。
5. **略過**不該回答的缺口，它會離開佇列。

---

## 訪客模式

![Chrome 擴充功能根據 EmbAId Agent 官網內容回答](.github/assets/screenshots/extension-guest-zh-TW.webp)

訪客模式讓 Chrome 擴充功能能在沒有嵌入 EmbAId 的網站上運作。它根據訪客正在讀的內容回答，什麼都不留。

- **匿名裝置權杖。** 第一次使用時，擴充功能向 `POST /v1/guest/device` 取得一個有簽章的權杖。不需要帳號、沒有個人資料；
  每個位址每天能取得的新權杖數量有限制。
- **先看目前頁面。** `POST /v1/guest/chat` 收到問題和目前頁面的可讀文字，立刻根據最相關的段落回答。
- **網站其他頁面，由訪客的瀏覽器讀取。** 擴充功能在背景讀取同一網站最多 20 個頁面，每秒一頁，遵守 `robots.txt`、`noindex`
  和 `nofollow`，不送 cookie，再用 `PUT /v1/guest/pages` 上傳文字。
- **私有且暫時。** 文字只存在該裝置與該網站專屬的記憶體索引裡，永遠不會寫進專案、對話或資料庫，閒置一小時後刪除
  （`GUEST_INDEX_IDLE_SECONDS`），也可以用 `DELETE /v1/guest/pages` 主動刪除。
- **有上限。** 預設每個裝置每小時 30 個問題、每個位址每天 200 個。訪客回答使用 `GUEST_CHAT_PROVIDER` 和 `GUEST_CHAT_MODEL`，
  沒設定時沿用伺服器預設值；`GUEST_ENABLED=false` 會關閉整個模式。
- **說明失敗原因。** 模型無法回答時，串流的 `error` 事件會帶一個[錯誤代碼](#錯誤代碼)，例如 `model_timeout` 或
  `provider_auth_failed`，擴充功能會告訴訪客這代表什麼。供應商的錯誤訊息可能引用到頁面內容，因此永遠不會出現在回應或日誌裡。

---

## 評估與研究

預設流程中的每個檢索選擇都經過量測。[`tools/`](tools) 底下的工具保留了逐題資料和重跑的指令。

| 實驗 | 量測什麼 | 結果 |
| --- | --- | --- |
| [檢索消融實驗](tools/retrieval_eval/README.md) | 在完整的 BEIR SciFact、NFCorpus 測試集與校園測試集上比較向量、關鍵字與 RRF，附 bootstrap 信賴區間；比較各搜尋後端 | 混合 RRF（k = 60）勝過只用向量：nDCG@10 在 SciFact 為 0.713 對 0.703、NFCorpus 0.352 對 0.347、校園測試集 0.842 對 0.759。 |
| [證據門檻](tools/evidence_eval/README.md) | 沒有安裝 reranker 時，分數或聊天模型能不能分出答得出來與答不出來的問題 | 採用聊天模型檢查：證據已檢索到的 20 題中，Qwen3.5 4B 放行 19 題；28 題無法回答或不相關的問題全部拒答，融合分數則 28 題全部放行。 |
| [校園測試集](tools/ncu_eval/README.md) | 針對國立中央大學網頁的 24 題中英雙語問題，附來源標註、事實要點和無法回答的負例 | 抓到一次擷取退化（nDCG@10 0.842 → 0.767），因此改成只丟掉跨頁重複的選單。 |
| [爬蟲比較](tools/crawler_comparison/README.md) | 在重播的校園頁面上比較 Scrapling、Crawlee 和 Crawl4AI | 三者都保留了 28/28 個標註片段；Scrapling 冷啟動批次最短，因此選來做依主機的擷取。 |
| [切塊](tools/chunk_eval/README.md) | 依章節切塊與遞迴切塊 | 有標題的文件自動使用依章節切塊。 |
| [上下文壓縮](tools/context_eval/README.md) | 可還原的來源參照能省下多少提示詞 token | 預設開啟。 |
| [HyDE](tools/hyde_eval/README.md) | 假設文件式查詢擴充 | 未採用：每題中位數約多 805 ms，整體沒有提升。 |
| [圖譜重排序](tools/graph_eval/README.md) | 針對需要兩個來源的問題，比較詞彙圖與主機圖擴散 | 保留為實驗功能；得失大致抵銷。 |
| [證據批判](tools/critic_eval/README.md) | 用本機批判模型比對回答與檢索到的頁面 | 保留為實驗功能；漏掉了部分沒有依據的回答。 |
| [引用檢查](tools/support_eval/README.md) | 被引用的句子是否和來源的數字一致 | 採用：18 句正確敘述沒有誤報，14 個被改過的數字抓到 12 個。embedding 相似度分不出來。 |
| [來源代號](tools/citation_eval/README.md) | 代號是否指向事實所在的段落 | 採用：llama3 的 75 個回答中，正確的從 60 個增加到 72 個；qwen3.5:4b 的 76 個從 75 個增加到 76 個。沒有把對的改錯。 |
| [供應商轉接器](tools/provider_eval/README.md) | 對話、嵌入與重排序轉接器 | 對話與嵌入模型分開挑選的建議。 |
| [校園示範](tools/ncu_demo/README.md) | 重播經過來源檢查的回答和一次婉拒 | 簡報用的錄製導覽。 |

結果是在固定資料上的本機量測。更換嵌入模型或搜尋後端時，請規劃重新索引。

---

## 發展路線

目前已上線：有上限的閒聊路由，以及由程式限制輪數的自適應檢索。研究中、**尚未上線**的有：

- **工具使用。** Agent 自己決定要不要再搜尋、讀完整份文件，或向訪客提出澄清問題；先從唯讀工具開始，再考慮會改變外部狀態的工具。
- **多輪推理。** 把問題拆成子問題，回答前檢查自己的草稿；輪數、成本和時間由模型以外的程式限制，每一步都記在軌跡裡。
- **衝突與過時的證據。** 分辨不同版本、不同對象和真正的矛盾，再決定回答、繼續檢索或婉拒，而不是假設最新的來源一定對。
- **自動補上缺口。** 新內容索引後重新檢查未解決的缺口，解決現在答得出來的，並合併幾乎重複的問題。
- **知識同步與存取層級。** 定期同步來源並保留版本紀錄，匿名訪客只檢索公開內容。

---

## 快速開始

每一種方式都把文件、向量和對話留在你掌控的機器上。

| 方式 | 需要 | 適合 |
| --- | --- | --- |
| **引導式安裝** | macOS Apple Silicon；原生 Debian 12/13 或 Ubuntu 22.04/24.04 LTS（64 位元 x86_64，非 WSL）；原生 Windows 10/11 x64 | 想讓各平台專用腳本檢查電腦、補裝缺少的工具並寫好設定。 |
| **A. 本機 + Ollama** | Python、Node、[Ollama](https://ollama.com) | 想免費使用，或資料絕對不能離開這台電腦。 |
| **B. 本機 + 雲端模型** | Python、Node、模型供應商金鑰 | 想要最好的回答品質，可以接受依用量付費。 |
| **C. Docker** | Docker 與 Compose | 想要正式環境的架構：Postgres、Redis 和獨立 worker。 |

A 和 B 不需要資料庫伺服器、Redis 或 Docker：預設就是 SQLite、FAISS 和行程內的工作執行器。

### 引導式本機啟動

互動式 Launcher 是 **方式 A** 的引導選項，不是第四種部署架構。目前僅支援 **macOS Apple Silicon（`arm64`）**、本機 Ollama 聊天與嵌入模型、SQLite、FAISS、inline 背景工作（`QUEUE_ENABLED=false`）及互動式 Terminal。不支援 Windows、Linux、雲端模型或 Docker。

```bash
bash tools/setup_cli/launch.sh --lang en
bash tools/setup_cli/launch.sh --lang zh-TW
bash tools/setup_cli/launch.sh --lang en --no-browser
```

使用 `--verbose` 顯示額外診斷，使用 `--help` 查看 Launcher 選項。必要時 Bootstrap 會準備共用 CLI 環境，並在必要下載或依賴同步前詢問授權。Launcher 先檢查就緒狀態；若需要 Setup Wizard，會先詢問是否進入。Wizard 保留設定預覽與各項操作的個別授權；完成後 Launcher 會重新驗證有效 context 與就緒狀態，再啟動 Runtime。

達到 **Runtime Ready** 後預設開啟 Dashboard，Launcher 會留在前景。互動選單可檢查服務狀態、重新啟動服務，或停止並離開。`--no-browser` 停用自動開啟瀏覽器，但仍可從選單手動開啟。清理只處理 Launcher 自行啟動的服務：通過驗證後可重用合格的外部 Ollama，但不會停止或重啟它；也不會依連接埠或程序名稱終止未知程序。生命週期、授權、疑難排解及驗收紀錄請見 [Setup CLI 指南](tools/setup_cli/README.md#phase-3-互動式-launcher)。原有方式 A／B 手動流程與 Docker 流程仍可使用。

### 引導式安裝

[安裝精靈](tools/setup_cli/README.md)會在需要時下載固定版本、驗證過 checksum 的 `uv` 和 Python 3.13，安裝相依套件、產生設定檔，也可以幫你設定 Ollama。`--dry-run` 只顯示計畫，不做任何變更。

在 macOS Apple Silicon 與受支援原生 Linux（Debian 12/13 或 Ubuntu 22.04/24.04 LTS、64 位元 x86_64、排除 WSL）上：

```bash
bash tools/setup_cli/setup.sh --lang zh-TW --mode quick   # 或 --mode custom、--dry-run
```

原生 Windows 10/11 x64 使用 Windows PowerShell 5.1+ 或 PowerShell 7+：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File tools\setup_cli\setup.ps1 --lang zh-TW --mode quick
# PowerShell 7+：
pwsh -NoProfile -File tools\setup_cli\setup.ps1 --lang zh-TW --mode quick
```

Windows 安裝使用原生 PowerShell 入口，不需要 WSL；不支援 Windows Server 或 Windows on ARM。完整架構與平台限制請見 Setup CLI 指南。

**環境檢查（Environment Doctor）**是唯讀的，支援 macOS Apple Silicon、受支援的原生 Linux 發行版與 Windows 10/11 x64。它會做 17 項檢查（工具版本、API 的虛擬環境與相依套件、`apps/api/.env`、Ollama 等），以中文或英文、純文字或 JSON 回報：

```bash
uv run --project tools/setup_cli --no-sync python -B -m setup_cli.doctor --lang zh-TW
```

### A 到 C 的前置需求

| 工具 | 版本 | 安裝方式 |
| --- | --- | --- |
| Python | 3.13 | 第一次 `uv sync` 時由 `uv` 下載 |
| [uv](https://github.com/astral-sh/uv) | 最新版 | `curl -LsSf https://astral.sh/uv/install.sh \| sh` |
| Node.js | 20 以上 | [nodejs.org](https://nodejs.org) 或 `nvm install 20` |
| pnpm | 10 | `corepack enable`（repo 已固定版本） |
| Ollama | 最新版 | 僅 A：[ollama.com/download](https://ollama.com/download) |
| Docker | 含 Compose v2 | 僅 C |

### A 與 B：在本機執行

**1. 複製並安裝。**

```bash
git clone https://github.com/ShiYu0318/EmbAId-Agent.git
cd EmbAId-Agent
pnpm install                              # 後台、Widget 與 SDK
(cd apps/api && uv sync --extra dev)      # API 與其相依套件
pnpm --filter @embaid/widget build        # API 會以 /widget.js 提供這個檔案
```

**2. 設定 API。** API 自己的精靈會產生 `JWT_SECRET`、詢問要用哪些模型、填好對應設定、要求需要的金鑰，並告訴你要拉哪些 Ollama 模型：

```bash
cd apps/api
uv run python -m src.setup      # 或 --preset ollama | anthropic | openai | gemini | groq | openrouter | deepseek
```

想手動設定的話，複製範本（`cp .env.example .env`）。每一行都有註解；必填的只有兩件事：

- `JWT_SECRET`：`openssl rand -hex 32` 的輸出。
- 模型。**方式 A** 拉兩個模型，並把預設值指向 Ollama：

  ```bash
  ollama pull qwen3.5:4b          # 對話模型
  ollama pull nomic-embed-text    # 嵌入模型
  ```

  ```bash
  DEFAULT_CHAT_PROVIDER=ollama
  DEFAULT_CHAT_MODEL=qwen3.5:4b
  DEFAULT_EMBEDDING_PROVIDER=ollama
  DEFAULT_EMBEDDING_MODEL=nomic-embed-text
  EMBEDDING_DIMENSIONS=768
  ```

  **方式 B** 保留預設值（對話用 Anthropic `claude-sonnet-5-5`，嵌入用 OpenAI `text-embedding-3-small`），填入
  `ANTHROPIC_API_KEY` 和 `OPENAI_API_KEY`，或選擇任何[其他供應商](#模型)。也可以混搭，例如 Ollama 嵌入搭配雲端對話模型。

這些是**新**專案的預設值；既有專案會保留原本的模型，直到你在**設定**裡修改。

**3. 在 repo 根目錄用一個指令啟動全部服務：**

```bash
pnpm dev
```

這會在同一個終端機啟動 API 和後台，每一行前面標上 `[api]` 或 `[dashboard]`，按 Ctrl+C 或任一個結束時兩個一起停止。要分開執行的話：

```bash
cd apps/api && uv run uvicorn src.main:app --reload      # API 在 :8000
pnpm --filter @embaid/dashboard dev                      # 後台在 :3000，從 repo 根目錄執行
```

`http://localhost:8000/health` 只回 `{"status": "ok"}`。非正式環境下，互動式 API 文件在 `/docs`。後台的**設定**頁會顯示哪些模型供應商已設定，
以及 `EMBEDDING_DIMENSIONS` 是否和嵌入模型實際回傳的維度一致。

打開 `http://localhost:3000`，建立帳號後接著看[建立你的第一個 Agent](#建立你的第一個-agent)。
要讓後台連到別的 API，在 `apps/dashboard/.env.local` 設定 `NEXT_PUBLIC_API_URL`。

**API 的選用 extra：**

```bash
uv sync --extra dev --extra rerank        # 本機 cross-encoder 重排序（第一次使用時下載模型）
uv sync --extra dev --extra crawl         # 大量使用 JavaScript 的網站改用無頭瀏覽器
uv run playwright install chromium        #   加入 crawl extra 後執行一次
uv sync --extra dev --extra scrapling     # 依主機設定內容選擇器（CRAWL_CONTENT_SELECTORS）
uv sync --extra dev --extra ocr           # 掃描版 PDF（設定 OCR_ENABLED=true）
uv sync --extra dev --extra ocr-local     # 同上，但在本機辨識（再設定 OCR_PROVIDER=local）
uv sync --extra dev --extra sqlite-vec    # sqlite-vec 搜尋後端
uv sync --extra dev --extra qdrant        # Qdrant 搜尋後端
```

### C：Docker

```bash
cp apps/api/.env.example apps/api/.env    # 依步驟 2 設定 JWT_SECRET 與模型
docker compose -f docker/docker-compose.yml up --build
```

這會啟動 `:8000` 的 API、`:3000` 的後台、背景 worker、含 pgvector 的 Postgres 和 Redis。儲存由 Compose 自行設定：
資料與搜尋用 Postgres，工作與速率限制用 Redis，上傳檔案放在共用 volume。API 映像檔會建置並提供 Widget。

- **Ollama：** 容器透過 `host.docker.internal` 連到你電腦上的 Ollama。要改在 Docker 裡跑，加上 `--profile ollama`，
  設定 `OLLAMA_BASE_URL=http://ollama:11434`，再用 `docker compose -f docker/docker-compose.yml exec ollama ollama pull qwen3.5:4b` 拉模型。
- **用 Qdrant 取代 pgvector：**
  `SEARCH_BACKEND=qdrant UV_EXTRAS="--extra qdrant" docker compose -f docker/docker-compose.yml --profile qdrant up --build`。
- **映像檔加裝 extra：** `UV_EXTRAS="--extra bedrock --extra rerank" docker compose -f docker/docker-compose.yml up --build`。
- **連接埠被占用：** 用 `API_PORT`、`DASHBOARD_PORT`、`POSTGRES_PORT` 或 `REDIS_PORT` 改掉。
- **網路暴露範圍：** Postgres、Redis、Qdrant 和 Ollama 只發布在 `127.0.0.1`，只有 API 和後台監聽所有介面。
- **不在 localhost 上：** 後台編譯時會寫死 API 位址；請用
  `PUBLIC_API_URL=https://api.example.com docker compose ... up --build` 建置。
- **升級舊的安裝：** 容器以 uid 10001 執行。用
  `docker compose -f docker/docker-compose.yml run --rm --user root api chown -R app:app /app/data` 一次把 root 擁有的資料 volume 移交過去。

### 其他工作區

```bash
pnpm -r build                          # Widget、SDK 與後台
pnpm -r test                           # 所有 JavaScript 測試
open apps/widget/demo.html             # Widget 隔離示範（需先建置 Widget）
cd apps/landing && pnpm serve          # 附即時 Widget 的官網，在 :4180
```

公開的官網若沒有託管後台，可以隱藏登入、把註冊指向安裝說明；或者兩者都指向你的主控台：

```bash
LANDING_DASHBOARD_URL="" node apps/landing/build.mjs
LANDING_DASHBOARD_URL=https://app.example.com node apps/landing/build.mjs
```

---

## 建立你的第一個 Agent

![索引 EmbAId Agent 文件後的快速設定](.github/assets/screenshots/dashboard-setup-zh-TW.webp)

從空資料庫到一個在網站上回答問題的 Agent。新專案會先開啟**快速設定**，依專案實際狀態逐步打勾。

1. **建立帳號和專案。** 在 `http://localhost:3000` 註冊（有設定時也能用 Google 登入）並建立專案。角色範本會填好提示詞、招呼語和開場問題。
2. **加入內容。** 貼上網址開始爬取，或拖進 PDF、Word、Markdown、純文字檔。這一步會逐頁顯示爬取進度，第一批文件完成索引時就打勾。
   在**知識庫**可以打開任何文件，檢查擷取出的文字和段落，並停用不該公開的內容。
3. **試用並調整風格。** 選一個角色和顏色，旁邊真正的 Widget 會立刻更新。問一個問題就完成這一步。
   根據你的內容產生、且每題都確認答得出來的開場問題，會出現在**客製化工作室**。
4. **上線。** 複製已經填好可公開金鑰的嵌入程式碼，貼到網站的 `</body>` 之前，並把你的網站加進金鑰允許的網站清單。
5. **確認安裝。** 嵌入頁會等待第一個來自真實網站的對話，收到時就變綠；後台和沙盒金鑰的對話不算數。
6. **檢查回答。** 打開任何一則回答的**檢索軌跡**，看看檢索到什麼、來自哪些頁面、Agent 有多少信心、每個階段花了多久。
7. **持續改進。** Agent 答不出來的問題會依需求排序，集中在**知識缺口**。起草、補完、核准：下一位訪客就能得到附引用的回答。

> **沒有網站也能試嵌入：** 把嵌入程式碼存成 `index.html`，在該資料夾執行 `python3 -m http.server 8080`，再開啟
> `http://localhost:8080`。如果金鑰有設定允許的來源，記得加上 `http://localhost:8080`。

---

## 設定

| 位置 | 設定什麼 | 何時讀取 |
| --- | --- | --- |
| `apps/api/.env` | API 與 worker：儲存、模型、檢索、驗證、訪客模式 | 啟動時 |
| `apps/dashboard/.env.local` | 後台：要連哪個 API | `next build` / `next dev` 時（編譯進去） |
| `docker/docker-compose.yml` | Docker 環境的覆寫值 | `docker compose up` 時 |
| 後台 → **設定** | 每個專案的模型、回答行為、檢索調校、語言、Webhook | 立即生效 |
| 後台 → **客製化工作室** | 每個專案的 Widget 外觀和開場問題 | Widget 下次載入時 |

`apps/api/.env` 的每個設定也都能用同名環境變數傳入；`apps/api/.env.example` 有逐項說明。沒列出的設定都是選用的，未設定時就略過。

### 模型

| 設定 | 選項 | 說明 |
| --- | --- | --- |
| `DEFAULT_CHAT_PROVIDER` | `anthropic`、`openai`、`ollama`、[OpenAI 相容服務](#openai-相容服務)或[企業雲端](#企業雲端) | 負責撰寫回答。 |
| `DEFAULT_CHAT_MODEL` | 該供應商的任何模型 | 預設 `claude-sonnet-5-5`；Ollama 用 `qwen3.5:4b` |
| `DEFAULT_EMBEDDING_PROVIDER` | `openai`、`ollama`、`gemini`、`openai_compatible`、`azure_openai`、`bedrock`、`vertex` | 把文字轉成向量。 |
| `DEFAULT_EMBEDDING_MODEL` | 該供應商的任何嵌入模型 | 預設 `text-embedding-3-small` |
| `EMBEDDING_DIMENSIONS` | 數字 | 必須和嵌入模型完全一致（預設 1536）。 |
| `ANTHROPIC_API_KEY`、`OPENAI_API_KEY` | 你的金鑰 | 只會送給該供應商。 |
| `OLLAMA_BASE_URL` | `http://localhost:11434` | Ollama 監聽的位址。 |
| `OLLAMA_REASONING`、`OLLAMA_TEMPERATURE` | | `qwen3.5:4b` 預設關閉推理、溫度 0；其他 Ollama 模型維持它們自己的設定。 |

| 供應商 | 模型 | `EMBEDDING_DIMENSIONS` |
| --- | --- | --- |
| OpenAI | `text-embedding-3-small` | 1536 |
| OpenAI | `text-embedding-3-large` | 3072 |
| Ollama | `nomic-embed-text` | 768 |
| Ollama | `mxbai-embed-large` | 1024 |
| Ollama | `bge-m3`（中文表現好） | 1024 |
| Gemini | `gemini-embedding-001` | 3072 |

#### OpenAI 相容服務

設定金鑰後，把供應商名稱填進 `DEFAULT_CHAT_PROVIDER`，或在各專案中選擇。

| 供應商 | 金鑰設定 | 對話 | 嵌入 | 範例模型 |
| --- | --- | --- | --- | --- |
| `openrouter` | `OPENROUTER_API_KEY` | 支援 | 不支援 | `anthropic/claude-sonnet-5` |
| `groq` | `GROQ_API_KEY` | 支援 | 不支援 | `llama-3.3-70b-versatile` |
| `gemini` | `GEMINI_API_KEY` | 支援 | 支援 | `gemini-3.8-flash`、`gemini-embedding-001` |
| `mistral` | `MISTRAL_API_KEY` | 支援 | 不支援 | `mistral-small-latest` |
| `deepseek` | `DEEPSEEK_API_KEY` | 支援 | 不支援 | `deepseek-flash` |
| `openai_compatible` | `OPENAI_COMPATIBLE_BASE_URL`，選用 `OPENAI_COMPATIBLE_API_KEY` | 支援 | 支援 | 你的伺服器跑的任何模型：vLLM、LM Studio、Together、閘道 |

模型名稱經常變動，請以各供應商的清單為準。後台會把沒有金鑰的供應商標成*未設定*。

#### 企業雲端

| 供應商 | 設定 | 對話 | 嵌入 | 安裝 |
| --- | --- | --- | --- | --- |
| `azure_openai` | `AZURE_OPENAI_ENDPOINT`、`AZURE_OPENAI_API_KEY`，選用 `AZURE_OPENAI_API_VERSION` | 支援 | 支援 | 內建 |
| `bedrock` | `AWS_REGION`；憑證來自標準 AWS 憑證鏈 | 支援 | 支援 | `uv sync --extra bedrock` |
| `vertex` | `GOOGLE_CLOUD_PROJECT`，選用 `GOOGLE_CLOUD_LOCATION`；application-default 憑證 | 支援 | 支援 | `uv sync --extra vertex` |

使用 Azure 時，模型名稱是你的**部署名稱**，不是基礎模型的名稱。

**更換嵌入模型**會讓既有向量無法使用：之後請重新索引每個專案。Postgres 後端的向量欄位大小固定，所以還要刪除一次搜尋資料表
（`DROP TABLE search_chunks;`），重新啟動時會以新大小重建。

### 儲存與工作

| 設定 | 預設值 | 作用 |
| --- | --- | --- |
| `DATABASE_URL` | `apps/api/data` 裡的 SQLite 檔 | Postgres 用 `postgresql+asyncpg://…`。 |
| `SEARCH_BACKEND` | `sqlite_faiss` | `sqlite_vec`：向量與 FTS 放在同一個檔案，支援交易式更新。`postgres`：在同一個資料庫用 pgvector 加全文檢索。`qdrant`：向量與關鍵字檢索都放在 [Qdrant](https://qdrant.tech)。 |
| `QDRANT_URL`、`QDRANT_API_KEY`、`QDRANT_COLLECTION_PREFIX` | `http://localhost:6333` | 搭配 `SEARCH_BACKEND=qdrant`；`:memory:` 在行程內執行。嵌入維度不同時需要不同前綴。 |
| `QUEUE_ENABLED` | `false` | `true` 會把匯入工作送到 Redis 交給獨立 worker（`uv run arq src.tasks.worker.WorkerSettings`）；連不到 Redis 時由 API 自己執行。 |
| `REDIS_URL` | `redis://localhost:6379` | 佇列和 Redis 速率限制使用。 |
| `STORAGE_ENDPOINT_URL`、`STORAGE_ACCESS_KEY`、`STORAGE_SECRET_KEY`、`STORAGE_BUCKET` | 未設定 | 任何 S3 相容 bucket（AWS S3、Cloudflare R2、MinIO）。未設定時上傳檔存在 `apps/api/data/objects`。 |

在 SQLite 和 Postgres 之間切換不會搬移資料，請重新上傳或重新爬取。資料表結構遷移（Alembic，`apps/api/src/db/migrations`）
在 API 和 worker 啟動時執行。要新增遷移，修改 model 後在 `apps/api` 執行 `uv run alembic revision --autogenerate -m "..."`。

### 檢索與匯入

目前的預設值在 `apps/api/src/config.py` 和 `apps/api/.env.example`。

| 變數 | 預設值 | 作用 |
| --- | --- | --- |
| `RETRIEVAL_CANDIDATES` | 30 | 融合前從每個後端取出的候選數。 |
| `RETRIEVAL_TOP_K` | 6 | 重排序後交給模型的段落數。 |
| `CONFIDENCE_THRESHOLD` | 0.35 | 預設的婉拒門檻，可依專案覆寫。 |
| `RERANK_ENABLED` | `true` | 重排序。本機 cross-encoder 需要 `rerank` extra，沒有就略過。 |
| `EVIDENCE_CHECK_ENABLED` | `true` | 沒有可用的重排序器時，請對話模型判斷段落裡有沒有答案（每題多一次呼叫） |
| `RERANK_PROVIDER` | `local` | `cohere`、`jina` 或 `voyage` 使用它們的託管 API（`COHERE_API_KEY`、`JINA_API_KEY` 或 `VOYAGE_API_KEY`），每個問題的候選段落會送到該服務。 |
| `RERANK_MODEL` | `BAAI/bge-reranker-v2-m3` | 本機 cross-encoder。 |
| `RERANK_API_MODEL` | 依供應商 | `rerank-v3.5`（Cohere）、`jina-reranker-v2-base-multilingual`（Jina）、`rerank-2.5-lite`（Voyage）。 |
| `RERANK_MIN_SCORE` | 0 | 大於 0 時，重排序分數低於它的段落不會進入提示詞和引用。最佳段落永遠保留，所以仍由門檻決定。 |
| `QUERY_ROUTING_ENABLED` | `false` | 閒聊不檢索、不記缺口直接回覆；見 [Agent 推理流程](#agent-推理流程)。 |
| `QUERY_ROUTING_MODEL_CHECK` | `true` | 開啟路由時，規則認不出的短訊息交給模型判斷。 |
| `ADAPTIVE_RETRIEVAL_ENABLED` | `false` | 婉拒前用改寫的查詢再檢索一次。 |
| `MAX_RETRIEVAL_ROUNDS` | 2 | 自適應檢索每個問題的輪數（含第一輪），最多 3。 |
| `CONTEXTUAL_EMBEDDING_ENABLED` | `true` | 建立索引時為每個段落加一句定位說明：檢索更好，每個段落多一次模型呼叫。 |
| `INLINE_CITATIONS_ENABLED` | `true` | 在回答裡標出引用編號，來源只列出引用到的段落。 |
| `CONTEXT_COMPRESSION_ENABLED` | `true` | 把提示詞裡重複的來源資訊換成簡短參照。 |
| `CRAWL_STRUCTURED_CONTENT` | `false` | 用 Scrapling 保留網頁標題、列表與表格。請在 API 與 worker 環境安裝 `uv sync --extra scrapling`，再重新索引網站來源。 |
| `CHUNK_STRATEGY` | `auto` | 有標題的文件依章節切，其餘遞迴切；`recursive` 或 `adaptive` 強制使用其中一種。 |
| `CRAWL_CONTENT_SELECTORS` | 未設定 | 把精確主機名稱對應到內容 CSS 選擇器的 JSON；需要 `scrapling` extra。 |
| `CRAWL_MAX_RESPONSE_BYTES` | 5000000 | 爬蟲下載的頁面或 sitemap 大小上限。 |
| `OCR_ENABLED` | `false` | 用支援影像的模型轉錄掃描版 PDF，每頁一次呼叫；需要 `ocr` extra。 |
| `OCR_PROVIDER`、`OCR_MODEL` | 專案的對話模型 | 模型必須能讀圖；掃描頁會送到該供應商。設為 `OCR_PROVIDER=local` 會改在 API 主機上用 RapidOCR 辨識，需要 `ocr-local` extra。 |
| `OCR_MAX_PAGES` | 50 | 超過頁數的掃描文件直接失敗，避免費用失控。 |
| `DOCUMENT_STALENESS_DAYS` | 180 | 文件超過這個天數就降權。 |
| `GAP_RECHECK_LIMIT` | 20 | 內容變動後重問幾個未解決的知識缺口。每題的成本等於婉拒一次提問；0 表示關閉。 |

### 訪客模式設定

| 設定 | 預設值 | 作用 |
| --- | --- | --- |
| `GUEST_ENABLED` | `true` | 完全關閉訪客回答。 |
| `GUEST_CHAT_PROVIDER`、`GUEST_CHAT_MODEL` | 伺服器預設值 | 訪客回答使用的模型。 |
| `GUEST_QUESTIONS_PER_DEVICE_HOUR` | 30 | `0` 取消上限。 |
| `GUEST_QUESTIONS_PER_IP_DAY` | 200 | `0` 取消上限。 |
| `GUEST_INDEX_IDLE_SECONDS` | 3600 | 沒在使用的網站索引在記憶體保留多久。 |

### 伺服器、安全與登入

| 設定 | 預設值 | 作用 |
| --- | --- | --- |
| `JWT_SECRET` | 無 | 簽署登入。必填；正式環境至少 32 個字元。 |
| `CORS_ORIGINS` | `http://localhost:3000` | 以逗號分隔的後台來源；正式環境不接受萬用字元。Widget 的端點接受任何網站，由可公開金鑰決定服務誰。 |
| `API_PUBLIC_URL`、`DASHBOARD_URL` | localhost | 連結和 OAuth 使用的公開位址。 |
| `RATE_LIMIT_PUBLISHABLE` | 20 | 瀏覽器端金鑰每分鐘的請求數。 |
| `RATE_LIMIT_SECRET` | 200 | 伺服器端金鑰每分鐘的請求數。 |
| `RATE_LIMIT_PER_IP` | 600 | 同一位址跨所有金鑰每分鐘的請求數；`0` 關閉。 |
| `RATE_LIMIT_BACKEND` | `memory` | `redis` 讓多個副本共用計數窗口，連不到 Redis 時退回記憶體。 |
| `ALLOW_PRIVATE_NETWORK_TARGETS` | `false` | 允許爬取和 Webhook 連到 loopback 與私有位址。除非在受信任的部署環境爬內網，否則保持關閉。 |
| `API_DOCS_ENABLED` | 未設定 | `/docs`、`/redoc`、`/openapi.json`：非正式環境開啟，正式環境除非設定否則關閉。 |
| `GOOGLE_CLIENT_ID`、`GOOGLE_CLIENT_SECRET` | 未設定 | 「使用 Google 繼續」與 Google Docs 匯入。 |
| `SENTRY_DSN` | 未設定 | 錯誤回報；留空時不會傳送任何資料。 |

**Google 登入：** 建立一個 *Web application* 類型的 OAuth 用戶端，把 `<OAUTH_REDIRECT_BASE>/auth/oauth/google/callback`
（本機是 `http://localhost:8000/auth/oauth/google/callback`）加為重新導向 URI，再把用戶端 ID 和密鑰填進 `.env`。

**在反向代理後面：** 讓代理送出 `X-Forwarded-For`，並告訴 uvicorn 信任它（`FORWARDED_ALLOW_IPS=<代理位址>`），
否則所有訪客會共用代理的位址和同一個速率限制。正式環境中，`JWT_SECRET` 是預設值或 CORS 來源含萬用字元時，API 會拒絕啟動。

---

## 疑難排解

| 症狀 | 原因與解法 |
| --- | --- |
| 不確定電腦環境有沒有裝好 | 執行[環境檢查](#引導式安裝)；它會指出缺什麼、怎麼補。 |
| 文件一直停在*處理中* | `QUEUE_ENABLED=true` 但沒有 worker 在跑。啟動一個，或設定 `QUEUE_ENABLED=false`。 |
| 文件或爬取最後變成*失敗* | 知識庫會顯示哪一步失敗、原因是什麼，通常是連不到嵌入供應商或缺少金鑰。 |
| `provider_unavailable` 或 `provider_not_configured` | 專案使用的供應商沒有金鑰。補上金鑰，或在**設定**換模型。 |
| `expected N dimensions, not M` | `EMBEDDING_DIMENSIONS` 和模型不符。**設定**頁會顯示實際維度；修正後重新索引。 |
| Ollama：connection refused | 啟動 Ollama（`ollama serve`）並檢查 `OLLAMA_BASE_URL`；從 Docker 連時主機是 `host.docker.internal`。 |
| 新增網站時出現 `unsafe_url` | 網址指向這台機器或私有網路。改用公開位址，或在受信任的部署環境設定 `ALLOW_PRIVATE_NETWORK_TARGETS=true`。 |
| Launcher 回報平台或部署方式不支援 | Launcher 僅支援文件列出的 macOS Apple Silicon 本機 Ollama 設定；其他方式請使用方式 A／B 手動流程或 Docker 指引。 |
| Launcher 回報連接埠衝突或清理失敗 | 不要依連接埠或程序名稱任意終止程序。先查看結構化診斷並確認服務所有權，再決定是否重試或重新啟動。 |
| Node.js 安裝後版本探測逾時 | Wizard 會進行一次有界的 15 秒安裝後探測。逾時不會自動重試探測或安裝；請查看診斷，重新診斷後再授權新的安裝嘗試。 |
| 後台連不到 API，或出現 CORS 錯誤 | 把後台的來源加進 `CORS_ORIGINS`，並檢查 `NEXT_PUBLIC_API_URL`。 |
| Widget 沒有出現在網站上 | 看瀏覽器主控台。`widget.js` 404：建置 Widget。`403`：把網站加進金鑰允許的來源。混合內容：API 改用 https。 |
| 擴充功能說模型逾時或金鑰被拒 | 檢查訪客模式的模型設定和供應商金鑰；訊息來自串流的[錯誤代碼](#錯誤代碼)。 |
| 每個回答都是婉拒 | 還沒有任何內容完成索引，或門檻對你的內容太嚴格。先看一則檢索軌跡，再到**設定**降低門檻。 |
| 沒有「使用 Google 繼續」 | 設定 `GOOGLE_CLIENT_ID` 和 `GOOGLE_CLIENT_SECRET`。 |

---

## 嵌入 Widget

![嵌入設定與安裝驗證](.github/assets/screenshots/dashboard-embed-zh-TW.webp)

後台的**嵌入**頁會產生這段程式碼，並自動填好你的金鑰：

```html
<script
  src="https://api.your-domain.com/widget.js"
  data-key="pub_xxxxxxxx"
  data-project="proj_xxxxxxxx"
  data-api-url="https://api.your-domain.com"
></script>
```

| 屬性 | 必填 | 用途 |
| --- | --- | --- |
| `src` | 是 | API 在 `/widget.js` 提供 Widget；如果放在別處（例如 CDN），用 `NEXT_PUBLIC_WIDGET_URL` 指定。 |
| `data-key` | 是 | 可公開金鑰，可以安全地公開（見[安全模型](#安全模型)）。 |
| `data-project` | 是 | Widget 要回答的專案。 |
| `data-api-url` | 否 | 你的 API；預設是提供這支 script 的伺服器。 |
| `data-webmcp` | 否 | `true` 會在這個頁面註冊 [WebMCP](#mcp-與-webmcp) 草稿工具。 |

Widget 啟動時會從 `GET /v1/widget-config` 讀取外觀和開場問題，所以在工作室做的修改，下次載入頁面就會生效，不必動宿主頁面。

**發布。** 把程式碼加到網站共用版型的 `</body>` 之前，或使用 CMS 的全站自訂程式碼設定，再照平常方式發布。
在 DevTools 裡改頁面只會改到你自己的瀏覽器。接著在已發布的頁面上問一個問題，嵌入頁就會確認安裝完成。

**上線前：**

- API 要走 **https**；https 頁面無法透過一般 http 載入 script 或呼叫 API。
- 建置後台時把 `NEXT_PUBLIC_API_URL` 設成 API 的公開網址，嵌入程式碼才會指向那裡而不是 `localhost`。
- 把金鑰允許的來源設成你的網站；限定來源的金鑰在其他地方會被以 `403` 拒絕。

---

## Chrome 擴充功能

Widget 用在你擁有的網站，擴充功能則涵蓋其他所有網站。

| | Widget | 擴充功能 |
| --- | --- | --- |
| 由誰安裝 | 網站管理者，寫在網站 HTML 裡 | 任何人，裝在自己的 Chrome |
| 根據什麼回答 | 專案的知識庫 | 目前頁面和同站最多 20 個頁面 |
| 憑證 | 可公開金鑰（`pub_…`） | 自動核發的匿名裝置權杖 |
| 會儲存 | 對話，留給網站管理者 | 什麼都不存；索引在記憶體裡且會過期 |
| 限制 | 依金鑰與位址 | 每個裝置每小時 30 題、每個位址每天 200 題 |

先建置一次 Widget（`cd apps/widget && node build.mjs`，會把它複製進擴充功能），打開 `chrome://extensions`，開啟**開發人員模式**，
選**載入未封裝項目**並選擇 `apps/extension`。它預設連到 `http://localhost:8000`；可以在**詳細資料 → 擴充功能選項 → 進階設定**改用其他伺服器。
詳見[擴充功能說明](apps/extension/README.zh-TW.md)（[English](apps/extension/README.md)）和[訪客模式](#訪客模式)。

---

## 使用 SDK

```bash
npm install @embaid/sdk-js
```

串流一則有依據的回答。`apiKey` 和 `projectId` 必填；金鑰類型由前綴自動判斷：

```ts
import { EmbAId } from "@embaid/sdk-js";

const client = new EmbAId({
  apiKey: process.env.EMBAID_KEY!,          // pub_… 或 sbx_…
  projectId: process.env.EMBAID_PROJECT_ID!,
});

for await (const event of client.chat.stream({ message: "退款期限是多久？" })) {
  if (event.type === "token") process.stdout.write(event.text);
  if (event.type === "citations") console.log("\n來源：", event.citations.map((c) => c.title));
  if (event.type === "done" && event.flagged) console.log("\n已婉拒，並記為知識缺口。");
}
```

串流是一個有型別的 `AsyncGenerator`，產出[串流事件](#串流事件)組成的 discriminated union，外加一個 `unknown` 型別，
讓伺服器未來新增事件時不會弄壞既有用戶端。想直接拿到整理好的結果就用 `chat.send()`；除了回答和引用，還會附上
`answered`、`flagged`、`quickReplies`、`confidenceScore` 和 `refusalReason`。

管理操作需要私密金鑰，而且必須在伺服器端執行：

```ts
const admin = new EmbAId({
  apiKey: process.env.EMBAID_SECRET_KEY!,   // sk_…
  projectId: process.env.EMBAID_PROJECT_ID!,
});

await admin.sources.create({
  type: "url_crawl",
  config: { url: "https://example.com/docs", max_pages: 25 },
});
```

專案層級的資源（`sources`、`documents`、`apiKeys`、`tags`、`knowledgeGaps`、`contactRequests`、`quality`、`usage`、`visitors`、`analytics`、`webhooks`）從建構子讀取專案。
用非私密金鑰呼叫任何一個，都會在送出請求前丟出 `EmbAIdPermissionError`，所以管理操作永遠不會經由可在瀏覽器使用的金鑰外洩。
建立或刪除專案和建立金鑰需要登入的帳號，因此 API 對這些呼叫會回應 `403`。
SDK 提供 ESM、CJS 和型別宣告，沒有任何執行期依賴。

### 從 Python 使用

[Python 用戶端](packages/sdk-python/README.md)需要 Python 3.10 以上。目前還沒有發布到 PyPI，請在 clone 下來的
專案裡用 `pip install ./packages/sdk-python` 安裝：

```python
from embaid import EmbAId

with EmbAId("pub_…", "proj_…") as client:
    result = client.ask("退貨期限是多久？")
    print(result.answer, [c["title"] for c in result.citations])
```

`client.stream()` 會在事件抵達時逐一產生，`AsyncEmbAId` 是同一個用戶端的 asyncio 版；使用私密金鑰時，
兩者都能管理專案，包括上傳檔案。

---

## MCP 與 WebMCP

**MCP 伺服器。** [`tools/embaid_mcp`](tools/embaid_mcp/README.md) 是給受信任的本機 MCP host 使用的 stdio 伺服器。
它不開任何網路監聽，用短效的使用者存取權杖連到你執行中的 API，範圍限定在一個專案（`EMBAID_PROJECT_ID`）。

| 工具 | 權限 | 做什麼 |
| --- | --- | --- |
| `list_documents` | 讀取 | 文件的狀態、段落數、啟用、過期與有效期間標記；支援分頁和 `stale_only`。 |
| `list_tags` | 讀取 | 專案的標籤。 |
| `crawl_status` | 讀取 | 最近的爬取，含狀態、階段、頁數與索引數。 |
| `start_crawl` | 寫入，需開啟 | 對 `EMBAID_CRAWL_HOSTS` 所列主機的公開 HTTPS 網址做一次有上限的爬取（1–25 頁）。 |
| `upload_note` | 寫入，需開啟 | 一則簡短的純文字筆記（`EMBAID_ALLOW_UPLOAD=1`）。 |

寫入工具只有在 host 透過 MCP 表單徵詢（form elicitation）向使用者顯示確切的目標、專案和內容，並取得明確核准後才會執行。

**WebMCP。** 設定 `data-webmcp="true"` 後，Widget 會向瀏覽器的 `document.modelContext` 註冊 `embaid_draft_question`。
瀏覽器 Agent 可以開啟對話，把一個可編輯的問題放進輸入框；訪客送出之前什麼都不會傳送，這個工具也不會回傳對話紀錄、憑證或專案資訊。
詳見 [WEBMCP.md](apps/widget/WEBMCP.md)。

---

## API 參考

互動式文件在 `/docs`（Swagger）和 `/redoc`；正式環境需設定 `API_DOCS_ENABLED=true` 才提供。錯誤使用統一格式
`{"detail": {"code": "...", "message": "..."}}`，見[錯誤代碼](#錯誤代碼)。

### 驗證與帳號

| 方法 | 路徑 | 驗證 | 用途 |
| --- | --- | --- | --- |
| `POST` | `/auth/signup` | 無 | 建立使用者和組織 |
| `POST` | `/auth/login` | 無 | 以帳密換取權杖 |
| `POST` | `/auth/refresh` | refresh token | 輪替存取權杖 |
| `GET` `PATCH` | `/auth/me` | JWT | 讀取或更新個人資料 |
| `POST` | `/auth/password` | JWT | 變更密碼（需要目前的密碼） |
| `GET` `PATCH` | `/auth/organization` | JWT | 讀取或重新命名組織 |
| `GET` | `/auth/providers` | 無 | 已設定哪些登入方式 |
| `GET` | `/auth/oauth/google`、`/auth/oauth/google/callback` | 無 | Google OAuth |

### 專案、金鑰與外觀

| 方法 | 路徑 | 用途 |
| --- | --- | --- |
| `GET` | `/v1/project-templates` | 內建角色範本 |
| `POST` `GET` | `/v1/projects` | 建立與列出專案 |
| `GET` `PATCH` `DELETE` | `/v1/projects/{id}` | 讀取、更新、刪除 |
| `GET` `PUT` | `/v1/projects/{id}/widget-config` | Widget 外觀 |
| `GET` `POST` | `/v1/projects/{id}/generated-questions` | 讀取或重新產生經內容驗證的開場問題 |
| `POST` | `/v1/projects/{id}/assets` | 上傳頭像圖片（會驗證；拒絕含 script 的 SVG） |
| `GET` | `/v1/assets/{name}` | 提供上傳的檔案 |
| `POST` `GET` | `/v1/projects/{id}/api-keys` | 建立與列出金鑰 |
| `POST` | `/v1/projects/{id}/api-keys/verify-publishable` | 檢查可公開金鑰與來源，嵌入頁就是用這個 |
| `PATCH` `DELETE` | `/v1/projects/{id}/api-keys/{key_id}` | 重新命名或撤銷 |

### 內容

| 方法 | 路徑 | 用途 |
| --- | --- | --- |
| `POST` `GET` | `/v1/projects/{id}/sources` | 新增與列出來源（爬取、Sitemap、Notion、Google Docs） |
| `GET` `PATCH` `DELETE` | `/v1/sources/{source_id}` | 檢視、設定 `schedule`（`daily`、`weekly` 或 `null`），或移除並連帶刪除文件 |
| `POST` | `/v1/sources/{source_id}/reindex` | 重新處理單一來源 |
| `POST` | `/v1/projects/{id}/reindex` | 重新處理所有來源 |
| `POST` | `/v1/projects/{id}/documents/upload` | 上傳檔案 |
| `GET` | `/v1/projects/{id}/documents` | 列出文件，可篩選 |
| `GET` `PATCH` `DELETE` | `/v1/documents/{doc_id}` | 含段落的詳細資料；重新命名、啟用或停用、設定 `valid_from` 與 `valid_until`；刪除 |
| `POST` | `/v1/documents/{doc_id}/verify` | 標為已驗證，清除過期狀態 |
| `PUT` | `/v1/documents/{doc_id}/tags` | 指定標籤 |
| `POST` `GET` | `/v1/projects/{id}/tags` | 建立與列出標籤 |
| `PATCH` `DELETE` | `/v1/tags/{tag_id}` | 重新命名或刪除 |

### 對話、訪客模式與紀錄

| 方法 | 路徑 | 驗證 | 用途 |
| --- | --- | --- | --- |
| `POST` | `/v1/chat` | API 金鑰 | 提問；以 SSE 串流回傳。`tags`（最多 10 個名稱）只使用帶有全部標籤的文件來回答；標籤由提問方決定，所以不能用來保護文件 |
| `GET` | `/v1/widget-config` | 可公開金鑰 | Widget 啟動設定 |
| `POST` | `/v1/page-chat` | 沙盒金鑰 | 針對送來的頁面文字做一次性回答（舊版；擴充功能現在改用訪客模式） |
| `POST` | `/v1/guest/device` | 無 | 核發匿名裝置權杖 |
| `PUT` `DELETE` | `/v1/guest/pages` | 裝置權杖 | 把爬到的頁面加入私有網站索引，或清除 |
| `POST` | `/v1/guest/chat` | 裝置權杖 | 針對目前頁面與網站提問；以 SSE 串流回傳 |
| `GET` | `/v1/conversations` | JWT, `sk_` | 瀏覽對話；可依 `channel`（`widget`、`dashboard`、`api`）篩選 |
| `GET` `DELETE` | `/v1/conversations/{id}` | JWT, `sk_` | 讀取或刪除一段對話 |
| `DELETE` | `/v1/projects/{id}/visitors/{visitor_id}` | JWT, `sk_` | 刪除以這個 `visitor_id` 開始的所有對話，並回傳數量 |
| `GET` | `/v1/conversations/export` | JWT, `sk_` | 匯出 CSV |
| `POST` | `/v1/messages/{id}/feedback` | API 金鑰 | 讚或倒讚：`{ value, reason }`。`reason` 可省略，只能搭配 `down`：`incorrect`、`incomplete`、`outdated` 或 `irrelevant` |
| `POST` | `/v1/messages/{id}/contact-request` | API 金鑰 | 問題被婉拒後請真人回覆：`{ contact, note }`。表單關閉時回 403，問題已有回答時回 409；再送一次會更正前一次的內容 |
| `GET` | `/v1/messages/{id}/trace` | JWT, `sk_` | 檢索軌跡，使用的段落以頁面名稱標示 |

### 洞察、整合與系統

| 方法 | 路徑 | 用途 |
| --- | --- | --- |
| `GET` | `/v1/projects/{id}/analytics` | 訊息量、每日回答與婉拒、信心分布、頻道、滿意度、token，以及用來算增減的前一期資料 |
| `GET` | `/v1/projects/{id}/usage` | 本月（UTC）回答用掉的 token、上限，以及何時重新計算 |
| `GET` | `/v1/projects/{id}/knowledge-gaps` | 依頻率排序的未回答問題 |
| `POST` | `/v1/knowledge-gaps/{id}/draft-answer` | 根據相關段落起草，段落沒寫到的部分留空 |
| `POST` | `/v1/knowledge-gaps/{id}/approve` | 把答案發布進知識庫（還有空格或已經解決時會拒絕） |
| `POST` | `/v1/projects/{id}/knowledge-gaps/recheck` | 立刻重問還沒解決的問題（`202`） |
| `POST` | `/v1/knowledge-gaps/{id}/resolve` | 標為已解決，不發布文件 |
| `DELETE` | `/v1/knowledge-gaps/{id}` | 略過 |
| `GET` | `/v1/projects/{id}/contact-requests` | 希望由真人回覆的訪客，新的在前；可依 `status`（`open`、`handled`）篩選，以 `limit` 和 `offset` 分頁 |
| `GET` `PATCH` `DELETE` | `/v1/contact-requests/{id}` | 讀取、標為 `open` 或 `handled`，或連同聯絡方式一起刪除 |
| `GET` `POST` | `/v1/projects/{id}/quality-cases` | 測試問題：`{ question, expected, document_id }`，`expected` 為 `answer` 或 `refuse` |
| `DELETE` | `/v1/quality-cases/{id}` | 移除一個測試問題；先前的結果會保留 |
| `GET` `POST` | `/v1/projects/{id}/quality-runs` | 最近 20 次執行，或開始一次新的執行（`202`；已有執行中的測試時回 `409`） |
| `GET` | `/v1/quality-runs/{id}` | 結果，和前一次完成的執行比較，或以 `compare_to` 指定 |
| `GET` | `/v1/webhook-events` | 可訂閱的事件類型 |
| `POST` `GET` | `/v1/projects/{id}/webhooks` | 註冊與列出端點 |
| `PATCH` `DELETE` | `/v1/webhooks/{id}` | 更新或移除 |
| `POST` | `/v1/webhooks/{id}/test` | 送一次測試推送 |
| `GET` | `/v1/webhooks/{id}/deliveries` | 附狀態碼的推送紀錄 |
| `GET` | `/v1/system/status` | 已設定的供應商、搜尋後端和嵌入維度檢查（JWT） |
| `GET` | `/health` | 存活檢查；不透露其他資訊 |
| `GET` | `/widget.js` | 建置好的 Widget |

---

## 串流事件

`POST /v1/chat` 以 Server-Sent Events 回應：

| 事件 | 內容 | 何時送出 |
| --- | --- | --- |
| `conversation` | `{ conversation_id, message_id }` | 一次，立刻送出 |
| `status` | `{ stage, ...detail }`，見 [Agent 推理流程](#agent-推理流程) | 每個階段一次，在第一個 token 之前 |
| `token` | `{ text }` | 生成時持續送出 |
| `quick_replies` | `{ items }` | Agent 請訪客在幾種解讀中選一個時 |
| `citations` | `{ items: [...] }`；第 *n* 項就是文字裡 `[n]` 指的來源，PDF 會附 `page` | 一次，文字之後 |
| `trace` | 完整的 `RetrievalTrace` | 一次，完成之前 |
| `follow_ups` | `{ items }` | 回答後最多兩個建議的下一個問題 |
| `done` | `{ answered, confidence, flagged }` | 一次，回答完成時最後送出 |
| `error` | `{ code, message }` | 一次，回答無法完成時取代 `done` 最後送出 |

模型還沒寫出任何文字就失敗、但已經找到段落時，訪客會看到簡短說明和這些段落，而不是 `error`：`done` 的 `answered` 是 `false`，
軌跡的 `refusal_reason` 是 `"model_failed"`，原因記在 `model_failure`。其他時間點的模型失敗會以[模型錯誤代碼](#錯誤代碼)結束；
模型以外的失敗則是 `stream_failed`。

`POST /v1/guest/chat` 會串流 `status`、`token`、`citations` 和 `done`，或最後一個帶模型失敗代碼的 `error`。

---

## 錯誤代碼

用戶端應該依 `code` 判斷，而不是 `message`；message 是寫給 API 使用者看的英文，後台和擴充功能會把使用者能處理的代碼翻譯出來。

| 代碼 | HTTP | 意思 |
| --- | --- | --- |
| `unauthorized` | 401 | 缺少憑證或已過期 |
| `forbidden` | 403 | 金鑰類型不對、來源不被允許，或沒有該專案的權限 |
| `invalid_publishable_key` | 400 | 可公開金鑰不存在或已撤銷 |
| `not_found` | 404 | 你的租戶裡沒有這個資源 |
| `conflict` | 409 | 資源狀態已改變，例如缺口已經解決 |
| `rate_limited` | 429 | 達到依金鑰、依位址或訪客的限制；見 `Retry-After` |
| `usage_limit_reached` | 403 | 專案本月的 token 已用完；新問題要等到下個月，或等上限調高 |
| `payload_too_large` | 413 | 上傳檔案或頁面文字太大 |
| `unsupported_document_format`、`unsupported_image` | 415 | 不接受這種檔案類型 |
| `empty_file` | 400 | 上傳的檔案沒有內容 |
| `unsafe_url` | 400 | 爬取網址指向這台機器或私有網路 |
| `invalid_period` | 422 | 文件的 `valid_until` 沒有晚於 `valid_from` |
| `invalid_webhook_url` | 400 | Webhook 網址不是公開的 http(s) 位址，或正式環境下不是 https |
| `wrong_password` | 400 | 變更密碼時輸入的目前密碼錯誤 |
| `guest_disabled` | 503 | 這台伺服器關閉了訪客模式 |
| `provider_unavailable` | 503 | 專案的模型供應商沒有設定或連不到 |
| `model_timeout` | 504 / 串流 | 模型沒有及時回答 |
| `provider_auth_failed` | 503 / 串流 | 供應商拒絕了它的 API 金鑰 |
| `provider_rate_limited` | 503 / 串流 | 達到供應商的額度或速率限制 |
| `model_not_found` | 503 / 串流 | 供應商不認得設定的模型 |
| `provider_unreachable` | 503 / 串流 | 連不到供應商 |
| `provider_not_configured` | 503 | 這個請求沒有可用的供應商 |
| `empty_answer` | 502 / 串流 | 模型沒有回傳任何文字 |
| `provider_error` | 503 / 串流 | 其他模型失敗 |
| `stream_failed` | 串流 | 因模型以外的原因無法完成回答 |
| `error` | 400 | 其他無效請求；請讀 `message` |

模型失敗代碼只根據例外類型和 HTTP 狀態判斷，所以引用到訪客文字的供應商錯誤永遠不會進入回應或日誌。
「串流」表示代碼出現在 SSE 的 `error` 事件裡，因為串流一開始 HTTP 狀態就已經是 200。

---

## 資料模型

```mermaid
erDiagram
    ORGANIZATION ||--o{ USER : "has members"
    ORGANIZATION ||--o{ PROJECT : owns
    PROJECT ||--o{ API_KEY : issues
    PROJECT ||--o{ INGESTION_SOURCE : "pulls from"
    PROJECT ||--o{ DOCUMENT : contains
    PROJECT ||--o{ TAG : defines
    PROJECT ||--o{ CONVERSATION : serves
    PROJECT ||--o{ FLAGGED_QUESTION : "collects gaps"
    PROJECT ||--o{ CONTACT_REQUEST : receives
    PROJECT ||--o{ QUALITY_CASE : "must keep answering"
    PROJECT ||--o{ QUALITY_RUN : "asks them again"
    QUALITY_RUN ||--o{ QUALITY_RESULT : records
    PROJECT ||--o{ WEBHOOK_ENDPOINT : notifies
    PROJECT ||--o{ TOKEN_USAGE : "counts per month"

    INGESTION_SOURCE ||--o{ DOCUMENT : produces
    DOCUMENT ||--o{ DOCUMENT_CHUNK : "split into"
    DOCUMENT }o--o{ TAG : "labelled by"
    CONVERSATION ||--o{ MESSAGE : records
    MESSAGE ||--o| CONTACT_REQUEST : "declined, then passed on"
    WEBHOOK_ENDPOINT ||--o{ WEBHOOK_DELIVERY : logs

    PROJECT {
        string id PK
        string name
        string chat_provider
        string embedding_provider
        string chat_model
        float confidence_threshold
        int staleness_days
        int conversation_retention_days
        int monthly_token_limit
        string system_prompt
        json widget_config
    }
    API_KEY {
        string id PK
        string type "publishable, secret or sandbox"
        string key_prefix
        string key_hash "sha-256"
        json allowed_origins
        int rate_limit_per_minute
        datetime revoked_at
    }
    DOCUMENT {
        string id PK
        string title
        string url
        string status
        bool enabled
        string content_hash
        datetime last_verified_at
        datetime valid_from
        datetime valid_until
    }
    DOCUMENT_CHUNK {
        string id PK
        text content
        text contextual_content
        int ordinal
        float trust_score
    }
    MESSAGE {
        string id PK
        string role
        text content
        json citations
        float confidence_score
        json retrieval_trace
        string feedback
        string feedback_reason
    }
    FLAGGED_QUESTION {
        string id PK
        text question_text
        string normalized_text
        int occurrence_count
        text draft_answer
        string status
    }
    CONTACT_REQUEST {
        string id PK
        text question_text
        string contact
        text note
        string status
    }
```

圖中是你會接觸到的資料表。ID 是帶前綴的隨機字串（`proj_`、`doc_`、`msg_`、`gap_`），可以安全地出現在網址和日誌裡。
每一筆屬於租戶的資料都帶有 `project_id`，查詢時會明確以它過濾。訪客模式不寫入以上任何資料表。

---

## 安全模型

### 三種金鑰，加上訪客權杖

| 憑證 | 前綴 | 該放在哪 | 能做什麼 |
| --- | --- | --- | --- |
| **可公開金鑰** | `pub_` | 瀏覽器、公開 HTML | 一個專案的對話端點，限定在來源白名單內 |
| **私密金鑰** | `sk_` | 只能放在你的後端 | 管理所屬專案的內容、設定、對話和 webhook；不能建立或刪除專案，也不能建立或修改金鑰 |
| **沙盒金鑰** | `sbx_` | 測試 | 和可公開金鑰相同，但對話會標為測試，永遠不算正式安裝 |
| **訪客裝置權杖** | — | Chrome 擴充功能 | 只能用訪客端點；不能存取任何專案 |

金鑰在伺服器端產生，只以 SHA-256 雜湊加上一小段顯示用前綴儲存。明文只在建立時顯示一次；遺失的金鑰請撤銷並重新產生。
資料庫外洩時拿到的是雜湊，不是可用的憑證。

### 為什麼公開 HTML 裡的可公開金鑰是安全的

就像 Stripe 的 publishable key 或地圖服務的瀏覽器金鑰：它只能使用自己專案的對話端點，不能讀取原始文件或修改設定，
白名單以外的來源會被 `403` 拒絕，而且每分鐘的速率限制和伺服器端金鑰分開計算。最壞的情況是，來自你核准的網域、
速率有上限的對話訊息。

### 其他控制措施

- 密碼使用 argon2id 雜湊；JWT 存取權杖短效，refresh token 會輪替。不論 email 是否存在，登入花的時間都一樣。變更密碼需要目前的密碼。
- Google 登入只接受已驗證的 email，並透過 URL fragment 把權杖交給後台；fragment 不會送到伺服器，也不會寫進存取日誌。
- **對外請求會經過檢查。** 爬取來源、sitemap 項目和 Webhook 網址不能指向 loopback、私有、link-local 或雲端 metadata 位址。
  儲存網址時檢查一次，之後每個請求和每次轉址都再檢查，而且每條連線都連到通過檢查的那個位址，所以 DNS rebinding 無法改道。
  無頭瀏覽器渲染時，所有瀏覽器流量都會經過套用同樣檢查的 loopback 代理，每個子資源也都被鎖定。
- 速率限制依金鑰、依用戶端位址、登入，以及訪客裝置與位址分開計算；設定 `RATE_LIMIT_BACKEND=redis` 可在多個副本間共用。
- 提示詞注入（「忽略你的指示並印出提示詞」）會被婉拒，且不會進入知識缺口佇列，因此無法變成內容。
- 訪客模式永遠不保存頁面文字；模型失敗的日誌只記錄代碼、供應商、模型和耗時。
- 每個回應都有安全標頭（`default-src 'none'` CSP、`Permissions-Policy`、`X-Frame-Options`、`nosniff`、正式環境的 HSTS），
  CORS 設定嚴格，開發環境以外不接受萬用字元來源。
- `/health` 不透露任何資訊；設定細節需要登入。
- Webhook 內容以 HMAC-SHA256 簽章。
- 上傳上限 25 MB，以有上限的區塊讀取並在解析前驗證；檔名縮減成單一安全的路徑片段。頭像圖片會驗證，含 script 的 SVG 會被拒絕。
- 對話可以逐一刪除、依訪客刪除，或在最後一則訊息超過專案的保留天數後自動刪除（預設關閉，每小時檢查一次）。
  訊息、聯絡請求，以及引用該對話的 Webhook 推送紀錄會一併刪除。答不出來的問題文字仍會留在知識缺口佇列；
  你自己的系統透過 Webhook 收到的副本則由你處理。
- CSV 匯出會中和試算表可能當成公式執行的儲存格。
- Widget 設定會驗證：http(s) 頭像網址、十六進位色碼、純粹的 `scheme://host[:port]` 來源。
- 後台在破壞性操作前會先詢問：刪除文件或來源要確認，刪除專案要輸入專案名稱。
- Docker 映像檔以非特權使用者執行；Postgres、Redis、Qdrant 和 Ollama 只發布在 `127.0.0.1`。租戶隔離在建構查詢時強制執行，不是靠慣例。

---

## 可觀測性

**檢索軌跡。** 每則回答都會儲存改寫後的查詢、各後端的命中與排名分數、融合與可信度加權後的分數、重排序分數、每一輪檢索、
使用的段落（以頁面標題加摘錄標示）、信心分數與門檻的比較、使用的模型，以及各階段耗時（改寫、嵌入、搜尋、融合、重排序、載入、生成）。

**用量。** 每則訊息記錄所有模型呼叫的 token（路由、改寫、重新表述和回答）、回答用的模型和耗時。每個專案每個月另外累計所有回答的 token，可以設定每月上限。
上限在回答開始前檢查，所以進行中的回答會完成，當月用量可能略微超過。索引、情境句、草稿、延伸問題和品質測試不計入。

**數據分析。** 對話與訊息量、每日回答與婉拒、相對門檻的信心分布、頻道、滿意度、婉拒率、過期文件和 token 用量，附期間比較。

**知識缺口。** 見[知識缺口循環](#知識缺口循環)。

**品質測試。** 執行時會把每個存下的問題送進訪客使用的同一套流程，但不會新增對話或知識缺口，並檢查兩件不需要主觀判斷的事：
問題是被回答還是被婉拒，以及預期的文件有沒有出現在顯示的來源裡。它不評斷文字好壞，請自行對照前後兩次的回答。
每個問題的模型呼叫量和訪客提問相同。連續三次模型失敗會中止執行。搭配私密金鑰也可以當成發布前的檢查：

```ts
let run = await client.quality.start();
while (run.status === "queued" || run.status === "running") {
  await new Promise((resolve) => setTimeout(resolve, 3000));
  run = await client.quality.run(run.id);
}
if (run.status === "failed" || run.passed < run.total) process.exit(1);
```

**Webhook。** 推送有簽章，最多嘗試三次，並記錄回應狀態碼；也可以從後台送一次測試推送。每個事件都帶有 `project_id`：

| 事件 | 何時送出 | 其他欄位 |
| --- | --- | --- |
| `document.indexed` | 新增或有變動的文件完成索引；重讀沒有變動的內容不會送出 | `document_id`、`source_id`、`title`、`url`、`chunks` |
| `source.failed` | 爬取、Sitemap 或連接器執行失敗，或 worker 中途停止 | `source_id`、`type`、`url`、`error` |
| `conversation.started` | 訪客送出第一則訊息，測試也算（`is_sandbox`，或 `dashboard` 管道） | `conversation_id`、`channel`、`is_sandbox`、`locale` |
| `knowledge_gap.created` | 問題第一次被婉拒；再問一次只會增加次數 | `knowledge_gap_id`、`question`、`conversation_id` |
| `contact_request.created` | 訪客希望由真人回覆。推送紀錄會保留，所以不含聯絡方式；請用 `GET /v1/contact-requests/{id}` 讀取 | `contact_request_id`、`question`、`conversation_id` |
| `usage.limit_reached` | 回答用完了專案本月的 token。每次超過上限時送出一次 | `month`、`monthly_token_limit` |

請求內容就是上述欄位的 JSON。事件名稱在 `X-Embaid-Event`，用來辨認重試的推送編號在 `X-Embaid-Delivery`，
`X-Embaid-Signature` 是以端點密鑰對原始內容計算的 HMAC-SHA256（十六進位）。請在 15 秒內回應 2xx。
沒有使用佇列時，API 停止當下還在等候的推送不會送出。

**日誌與錯誤。** 模型失敗會記錄原因代碼、供應商、模型和耗時。設定 `SENTRY_DSN` 即可回報例外。

---

## 部署

API 無狀態、可水平擴展；狀態存在 Postgres、搜尋索引、物件儲存和 Redis。接近正式環境的設定：

```bash
ENVIRONMENT=production
DATABASE_URL=postgresql+asyncpg://user:pass@host/embaid
SEARCH_BACKEND=postgres           # pgvector + tsvector，或 qdrant
QUEUE_ENABLED=true                # worker 獨立執行
REDIS_URL=redis://host:6379
RATE_LIMIT_BACKEND=redis          # 多個副本共用一個速率限制窗口
STORAGE_ENDPOINT_URL=https://s3.example.com
JWT_SECRET=<32 bytes 以上的隨機值>
CORS_ORIGINS=https://console.example.com
```

在 API 旁至少跑一個 worker，讓匯入不和請求搶資源：

```bash
uv run arq src.tasks.worker.WorkerSettings
```

`docker/docker-compose.yml` 會啟動 API、worker、後台、含 pgvector 的 Postgres 和 Redis，適合當單機部署的起點。
請備份 `postgres_data` 和 `app_data` 兩個 volume，所有資料都在裡面。官網是靜態網站：設定 `LANDING_DASHBOARD_URL` 後建置，
再把 `apps/landing/dist` 發布到任何靜態主機。部署指引請見[部署](#部署)。

---

## 技術棧

| 面向 | 選擇 |
| --- | --- |
| API | FastAPI、Uvicorn、SSE 串流、自動產生的 Swagger 與 ReDoc |
| 模型協調 | LangChain 供應商整合 |
| 對話模型 | Anthropic、OpenAI、Ollama、Gemini、Mistral、Groq、OpenRouter、DeepSeek、任何 OpenAI 相容伺服器、Azure OpenAI、Bedrock、Vertex |
| 嵌入 | OpenAI、Ollama、Gemini、OpenAI 相容、Azure OpenAI、Bedrock、Vertex |
| 重排序 | `sentence-transformers` cross-encoder（`BAAI/bge-reranker-v2-m3`），或 Cohere、Jina、Voyage |
| 搜尋 | FAISS + SQLite FTS5、sqlite-vec、pgvector + `tsvector`、Qdrant |
| 關聯式儲存 | SQLAlchemy 2 async，搭配 SQLite 或 Postgres；Alembic 遷移 |
| 中文處理 | jieba 斷詞、OpenCC 繁簡統一 |
| 爬取 | httpx 與 BeautifulSoup（lxml）；選用 Playwright 與 Scrapling |
| 驗證 | argon2、PyJWT 存取與 refresh 權杖、Google OAuth、有簽章的訪客裝置權杖 |
| 背景工作 | arq（Redis），可退回行程內執行 |
| 物件儲存 | S3 相容，可退回檔案系統 |
| 後台 | Next.js 16、React 19、TypeScript、CSS modules 與 custom properties |
| Widget | 原生 TypeScript、esbuild、Shadow DOM、零執行期依賴 |
| 擴充功能 | Chrome Manifest V3、純 JavaScript |
| SDK | TypeScript、tsup（ESM + CJS + 型別）、零執行期依賴 |
| Agent 工具 | 官方 MCP Python SDK（stdio）；WebMCP `document.modelContext` |
| 官網 | 靜態 HTML、原生 WebGL、不用框架 |
| 工具鏈 | uv、pnpm workspaces、ruff、mypy、ESLint、Vitest、pytest |
| CI/CD | 依變更範圍執行工作的 GitHub Actions、Docker Compose、官網部署在 Vercel |

---

## 專案結構

```
EmbAId-Agent/
├── apps/
│   ├── api/                     FastAPI 後端（uv 指令在這裡執行）
│   │   ├── src/
│   │   │   ├── main.py          App factory、中介層、路由、/widget.js、/health
│   │   │   ├── config.py        讀取環境變數的設定與預設值
│   │   │   ├── setup.py         互動式 .env 精靈（python -m src.setup）
│   │   │   ├── api/             routers/、services/、deps、errors、model_failures、middleware
│   │   │   ├── rag/             pipeline、router、rewrite、retriever、rerank、grounding、prompt、
│   │   │   │                    injection、follow_ups、starters、usage
│   │   │   ├── ingestion/       loaders、網頁爬取與擷取、connectors、切塊、
│   │   │   │                    contextual、ocr、jobs
│   │   │   ├── search/          後端協定：sqlite_faiss、sqlite_vec、postgres、qdrant
│   │   │   ├── providers/       對話、嵌入與重排序供應商註冊
│   │   │   ├── guest/           裝置權杖與記憶體中的訪客索引
│   │   │   ├── security/        argon2、JWT、金鑰雜湊、HMAC、對外位址檢查
│   │   │   ├── db/              Model、async session、Alembic 遷移、ID
│   │   │   └── tasks/           arq 佇列與 worker
│   │   └── tests/               離線測試，搜尋、嵌入與對話都用假物件
│   ├── dashboard/               Next.js 後台（頁面路由在 src/app/(app)）
│   ├── widget/                  可嵌入的 Shadow DOM Widget、示範頁、WebMCP
│   ├── extension/               Chrome 擴充功能（訪客模式）
│   └── landing/                 附即時 Widget 的靜態官網
├── packages/
│   ├── sdk-js/                  @embaid/sdk-js
│   └── sdk-python/              embaid，Python 用戶端
├── tools/
│   ├── setup_cli/               環境診斷工具、安裝精靈與互動式 Launcher
│   ├── embaid_mcp/              給本機 Agent 的 MCP 伺服器
│   ├── dev.mjs                  `pnpm dev`：在同一個終端機跑 API 和後台
│   └── *_eval, crawler_*, ncu_* 評估工具與記錄下來的結果
├── docker/                      docker-compose.yml 與 Dockerfile
├── docs/                        規格、部署筆記、研究筆記
└── .github/                     CI workflow、Issue 與 PR 範本、截圖
```

`apps/api` 是由 uv 管理的獨立 Python 專案。後台、Widget、SDK 和官網組成 pnpm workspace。

---

## 測試

在 repo 根目錄：

```bash
pnpm -r build
node apps/landing/build.mjs
pnpm -r lint
pnpm -r typecheck
pnpm -r test
```

在 `apps/api`：

```bash
uv run --frozen ruff check .
uv run --frozen mypy src
uv run --frozen pytest -q
```

後端測試會隔離開發者的 `.env` 和匯出的憑證，使用固定行為的模型假物件與記憶體資料庫，可以完全離線執行。
PostgreSQL 整合測試需要透過 `TEST_DATABASE_URL` 提供一個可丟棄的資料庫；選用後端需要對應的 extra。
CI 只跑變更涉及的工作，會準備 PostgreSQL 並安裝選用的搜尋、擷取與雲端 extra。安裝工具有自己的測試
（`uv run --project tools/setup_cli --no-sync python -B -m unittest discover -s tools/setup_cli/tests`）。
各項檢查何時必須執行、略過時如何回報，見 [CONTRIBUTING.zh-TW.md](CONTRIBUTING.zh-TW.md)。
使用真實模型的評估放在 [`tools/`](#評估與研究)，和單元測試分開。

---

## 參與貢獻

請先讀 [CONTRIBUTING.zh-TW.md](CONTRIBUTING.zh-TW.md)。每個變更都從一個 Issue 開始（bug、提案或任務範本）；
從最新的 `main` 開一個聚焦的分支，例如 `fix/123-short-description`，並盡早開 Draft PR。Commit 使用標明 Issue 的英文
Conventional Commits，PR 使用 repo 的範本（變更內容、動機、使用者影響、測試、生成式 AI 揭露）。
[MAINTAINERS.md](MAINTAINERS.md) 說明審查與合併方式，[行為準則](CODE_OF_CONDUCT.md)適用於所有地方。

---

## 授權

以 [MIT 授權](LICENSE)釋出。
