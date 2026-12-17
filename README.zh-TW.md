<div align="center">

# EmbAId Agent

**一段 `<script>`，把可客製化、可自架的 AI 助理嵌入網站。**

透過單一 `<script>` 標籤，將 AI 代理嵌入任何網站。支援 RAG 技術、高度可客製化，並可自行託管。

[English](README.md) · **繁體中文**

[![CI](https://github.com/ShiYu0318/EmbAId-Agent/actions/workflows/ci.yml/badge.svg)](https://github.com/ShiYu0318/EmbAId-Agent/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-black.svg)](LICENSE)
[![Python](https://img.shields.io/badge/Python-3.13-black.svg)](https://www.python.org/)
[![Node](https://img.shields.io/badge/Node-20%2B-black.svg)](https://nodejs.org/)
[![TypeScript](https://img.shields.io/badge/TypeScript-5-black.svg)](https://www.typescriptlang.org/)

[官方網站](https://embaid-agent.vercel.app) · [快速開始](#快速開始) · [Agent 推理流程](#agent-推理流程)

新加入專案請先閱讀 [CONTRIBUTING.zh-TW.md](CONTRIBUTING.zh-TW.md)，了解開發檢查、模組分工、commit 規範與 PR 流程。
審查責任與維護方式見 [MAINTAINERS.md](MAINTAINERS.md)，安全問題的私下回報方式見 [SECURITY.md](SECURITY.md)。

</div>

<p align="center">
  <img src=".github/assets/screenshots/hero-zh-TW.png" alt="EmbAId Agent 官網的星系首頁，展開的聊天視窗裡有提問、推理步驟與附出處的回答" width="880" />
</p>

---

## 目錄

- [概述](#概述)
- [畫面截圖](#畫面截圖)
- [設計原則](#設計原則)
- [系統架構](#系統架構)
- [Agent 推理流程](#agent-推理流程)
- [RAG 管線詳解](#rag-管線詳解)
- [知識匯入流程](#知識匯入流程)
- [功能總覽](#功能總覽)
- [研發路線：Agentic 檢索](#研發路線agentic-檢索)
- [技術棧](#技術棧)
- [專案結構](#專案結構)
- [快速開始](#快速開始)
- [建立你的第一個 Agent](#建立你的第一個-agent)
- [設定](#設定)
- [嵌入 Agent](#嵌入-agent)
- [Chrome 擴充功能](#chrome-擴充功能)
- [疑難排解](#疑難排解)
- [使用 SDK](#使用-sdk)
- [API 參考](#api-參考)
- [安全模型](#安全模型)
- [可觀測性](#可觀測性)
- [部署](#部署)
- [測試](#測試)
- [參與貢獻](#參與貢獻)
- [授權](#授權)

---

## 概述

EmbAId Agent 把你自己的內容變成一個住在你網站上的 AI Agent。把它指向你的檔案、網站或 Notion，
它會把內容切塊、嵌入，寫進一個由你掌控的向量資料庫。訪客提問時，Agent 會依序處理：理解並改寫問題、
執行混合檢索、重新排序證據、判斷證據是否足夠，然後才依據證據寫出回答，逐字串流並附上來源段落。

每個新問題都依照預先定義、有上限的檢索流程取證。系統根據分數門檻決定生成回答或婉拒；開啟選用功能後，
閒聊會略過檢索直接回覆，證據不足時則會換個查詢再檢索幾輪（輪數由程式限制）。
模型自主選擇工具、追問澄清與判斷證據是否過期或衝突仍在規劃中，詳見[研發路線](#研發路線agentic-檢索)。

系統會即時回報「搜尋知識庫」與「比對候選段落」等執行進度，這些是處理階段事件，不是模型的內部思考。
營運者可以檢視檢索軌跡，低於門檻的問題則會進入知識缺口佇列。引用與門檻提供查核依據，但不保證回答正確。

**它做什麼**

1. **匯入**知識：上傳檔案、爬取網站、Sitemap、Notion、Google Docs。
2. **建立索引**：遞迴切塊、可選的 Contextual Retrieval（由 LLM 為每段寫一句定位說明）、
   Dense 向量加上 BM25 全文索引，存在你擁有的資料庫裡。
3. **先推理再回答**：依對話脈絡改寫查詢、Dense 與 BM25 混合檢索、Reciprocal Rank Fusion、
   可信度與時效加權、Cross-encoder 重排序，再通過信心門檻判斷，每一步都即時串流給訪客。
4. **回答或婉拒**：證據成立時給出附引用的回答；證據不足時誠實說明文件沒有涵蓋，並記錄為知識缺口。
5. **以嵌入式 Agent 上線**：一段 script、Shadow DOM 隔離、零執行期相依，名稱、人格、外觀與模型都可自訂。
6. **回報成效**：檢索軌跡、與上期比較的數據分析、安裝驗證，以及依頻率排序的待補問題清單。

**適合誰**

- 想在自己的內容與基礎設施上，運行一個有品牌識別的 AI Agent，而不把資料交給第三方 SaaS 的團隊。
- 想要一個每個階段都能檢查、串流、替換的 Agentic RAG 參考實作的開發者。
- 需要客製的不只是顏色的人：人格、檢索行為、模型、儲存方式與門檻，每個專案都能各自設定。

**不需要任何外部服務也能運行。** 預設使用 SQLite、FAISS 與內建工作執行器，一個指令就能啟動完整服務，
不需要 Docker。

---

## 畫面截圖

| | |
| --- | --- |
| ![官網首頁](.github/assets/screenshots/landing-hero.png) | ![官網開場區](.github/assets/screenshots/landing-intro.png) |
| **官網首頁。** WebGL 粒子在十個形狀之間變形，講述產品從匯入到回答的流程。 | **一段 script。** 開場區附上嵌入程式碼與 RAG 管線的階段。 |
| ![儀表板總覽](.github/assets/screenshots/dashboard-overview.png) | ![測試機器人與推理步驟](.github/assets/screenshots/dashboard-playground.png) |
| **儀表板總覽。** 上線進度、建議下一步，以及附趨勢的關鍵指標。 | **測試機器人。** 在儀表板右下角上線前試答，並展開 Agent 的推理步驟。 |
| ![嵌入設定與安裝驗證](.github/assets/screenshots/dashboard-embed.png) | ![證據不足時婉拒並記錄知識缺口的 Agent](.github/assets/screenshots/widget-demo.png) |
| **嵌入設定。** 金鑰、允許網域、嵌入程式碼，以及自動安裝驗證。 | **在你的網站上。** Agent 顯示推理過程，依據你的文件回答並附上出處。 |

---

## 設計原則

| 原則 | 實際上代表什麼 |
| --- | --- |
| **全面可客製** | 名稱、頭像、問候語、人格、主色、起始問題、System Prompt、聊天與嵌入模型、檢索門檻，每個專案各自設定，在儀表板修改後不必重新部署。 |
| **資料與基礎設施都是你的** | 文件、向量與對話都存在你營運的儲存空間。除了你選擇的模型供應商，沒有資料會離開你的部署，而那個供應商也可以是本地的 Ollama。 |
| **每個元件都能替換** | 搜尋後端、聊天模型、嵌入模型與重排序器都藏在精簡的介面後面。從 SQLite+FAISS 換成 Postgres+pgvector 只要改一個環境變數。 |
| **看得見的推理** | Agent 在第一個回答字元出現前，就會串流它執行的每個階段：理解、搜尋、重排序、組織回答或婉拒。訪客看到的步驟，和營運者在軌跡裡看到的完全一致。 |
| **可追溯的回答** | 每則回答都由檢索到的段落組成，並產生一份 `RetrievalTrace`：改寫後的查詢、各後端命中與排名、融合分數、可信度加權、信心值與各階段耗時。 |
| **寧可婉拒，不要亂猜** | 每個專案都有信心門檻判斷證據是否足夠。低於門檻時，Agent 不會生成回答，而是說明文件沒有涵蓋這個問題，並記錄為知識缺口。 |
| **內容不是一律平等** | 段落帶可信度分數，文件帶驗證日期。過時與低可信的段落在檢索時會被降權。 |
| **從第一天就支援多租戶** | 組織、專案、有範圍限制的 API 金鑰、每把金鑰的允許網域與速率限制，都是核心資料模型的一部分。 |
| **Agent 是網站的客人** | 嵌入式 Agent 渲染在 Shadow DOM 裡且零執行期相依，樣式既不會外洩到宿主頁面，也不會被宿主樣式影響。 |

---

## 系統架構

四個可部署的介面共用同一個 API。API 本身無狀態，所有持久化狀態都在關聯式資料庫、搜尋索引與物件儲存中。

```mermaid
flowchart TB
    subgraph clients["用戶端"]
        widget["嵌入式 Agent<br/>Shadow DOM、原生 TS"]
        dash["管理儀表板<br/>Next.js 15 + React 19"]
        sdk["TypeScript SDK<br/>或直接呼叫 HTTP"]
    end

    subgraph api["FastAPI 服務"]
        mw["中介層<br/>CORS · 安全標頭 · 速率限制"]
        auth["驗證層<br/>JWT 工作階段 · API 金鑰"]
        routers["路由<br/>專案 · 內容 · 對話 · 分析"]
        rag["Agent 推理迴圈<br/>理解 → 檢索 → 融合 → 重排序 → 門檻 → 組織回答<br/>各階段以 status 事件串流"]
        jobs["匯入工作<br/>載入 → 切塊 → 補脈絡 → 嵌入"]
    end

    subgraph stores["狀態"]
        rdb[("關聯式資料庫<br/>SQLite 或 Postgres")]
        idx[("搜尋索引<br/>FAISS+FTS5 或 pgvector+tsvector")]
        obj[("物件儲存<br/>本機檔案或 S3/MinIO")]
        queue[("工作佇列<br/>Redis（arq）或內建執行器")]
    end

    subgraph providers["模型供應商"]
        chat["聊天模型<br/>Anthropic · OpenAI · Ollama"]
        embed["嵌入模型<br/>OpenAI · Ollama"]
        rerank["Cross-encoder 重排序<br/>sentence-transformers"]
    end

    widget -->|"發佈用金鑰"| mw
    sdk -->|"私密金鑰"| mw
    dash -->|"JWT"| mw
    mw --> auth --> routers
    routers --> rag
    routers --> jobs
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
| **API**（`apps/api`） | 唯一會寫入持久化狀態的元件，負責驗證、多租戶、匯入排程、檢索與回答生成。 |
| **儀表板**（`apps/dashboard`） | 營運主控台：上線檢查清單、知識庫、含推理步驟的浮動測試機器人、客製化工作室、含安裝驗證的嵌入設定、對話紀錄、數據分析、知識缺口與 ⌘K 指令面板。以 JWT 呼叫 API。 |
| **Widget**（`apps/widget`） | 訪客在你網站上看到的嵌入式 Agent：狀態提示、即時推理步驟、有節奏的串流與引用標籤。啟動時以發佈用金鑰向 API 讀取設定。 |
| **SDK**（`packages/sdk-js`） | 同時涵蓋對話與管理介面的型別化用戶端，附串流輔助工具。 |
| **官網**（`apps/landing`） | 靜態行銷網站，包含 WebGL 粒子首頁、腳本化的推理示範，並嵌入真正的 Widget 作為現場示範。 |

---

## Agent 推理流程

回答不是一次單純的模型呼叫。API 會在檢索管線上執行一個 Agent 推理迴圈，並把每個進入的階段，透過之後
用來傳送回答的同一條 SSE 串流回報出去：

```mermaid
sequenceDiagram
    autonumber
    participant V as 訪客（Widget）
    participant A as EmbAId Agent API
    participant S as 搜尋索引
    participant M as 聊天模型
    V->>A: POST /v1/chat「可以退回信用卡嗎？」
    A-->>V: status: understand
    A->>M: 依最近幾輪對話改寫問題
    A-->>V: status: search（query =「退款方式 信用卡」）
    A->>S: Dense kNN ∥ BM25
    A-->>V: status: rerank（candidates = 18）
    A->>A: RRF 融合 · 可信度與時效加權 · Cross-encoder
    alt 證據通過信心門檻
        A-->>V: status: compose（sources = 2, confidence = 0.91）
        A->>M: 附編號段落的 grounded prompt
        M-->>A: tokens
        A-->>V: token … token
        A-->>V: citations · trace · done（answered = true）
    else 證據不足
        A-->>V: status: abstain（confidence 0.31，低於門檻 0.55）
        A-->>V: 誠實婉拒 · done（answered = false）
        A->>A: 記錄知識缺口
    end
```

| 階段 | 何時送出 | 附帶欄位 |
| --- | --- | --- |
| `understand` | Agent 開始處理問題 | — |
| `direct` | 已開啟路由且訊息是閒聊，Agent 不檢索直接回覆 | `intent` |
| `search` | 改寫後的查詢送入混合檢索 | `query`、`round`（僅重試輪） |
| `rerank` | 融合後的候選段落正在重新排序 | `candidates`、`round`（僅重試輪） |
| `retry` | 已開啟自適應檢索、證據低於門檻且還有剩餘輪數，Agent 用重新改寫的查詢再搜尋一次 | `round`、`confidence`、`threshold` |
| `compose` | 證據通過門檻，正在撰寫回答 | `sources`、`confidence` |
| `abstain` | 證據未通過門檻 | `confidence`、`threshold` |

Widget 會把這些事件轉成即時的「思考中」面板：每個階段以一個步驟呈現，轉圈的圖示會在完成後變成勾勾；
回答開始時面板會收合成「已思考 2.4 秒」，訪客也可以再展開。因為步驟來自伺服器，而不是預錄的動畫，
訪客看到的就是 Agent 實際做的事。儀表板內建的測試機器人也會顯示相同的步驟。

**閒聊路由（選用）。** 設定 `QUERY_ROUTING_ENABLED=true` 後，打招呼、道謝、道別與簡短的感嘆會略過檢索：
`understand` 之後接著 `direct`，模型只依人設寫一兩句回覆，不附來源，`done` 回報 `confidence: null`，
也不會記錄成知識缺口。英文、中文與日文的固定詞句規則（打招呼、道謝、道別，以及「wow」「哈哈」等常見感嘆）
免費判斷；規則認不出的短訊息，會再請模型做一次很小的檢查（`QUERY_ROUTING_MODEL_CHECK`）。所有不確定的
情況，包括較長的訊息、含有提問、數字或連結的訊息、回答檢索型回覆中提問（例如澄清問題）的訊息，以及模型錯誤或
逾時，都照常檢索。Trace 會在 `route` 與 `route_method` 記錄這個決定。

**自適應檢索（選用）。** 設定 `ADAPTIVE_RETRIEVAL_ENABLED=true` 後，最佳段落低於信心門檻的問題不會立刻被婉拒，
而是再多一輪：聊天模型寫出一個不同的搜尋查詢（認為沒有更好的查詢時回覆 `NONE`），Agent 再檢索一次，把新的候選段落
與先前的合併，再分別以「訪客的問題」與「改寫後的查詢」替候選池評分。段落對訪客問題的分數只算一次並重複使用，所以每一輪只把新的候選段落
對訪客問題重排序，也只把仍與問題相關的段落對改寫查詢重排序。段落只有在對訪客問題的分數仍達門檻一半以上時，
才能採用它對改寫查詢的分數（用來救回措辭不佳的問題），因此偏題的查詢無法把不相關的段落帶過門檻。是否再跑一輪由程式決定，不由模型決定：
只有在證據仍低於門檻、且已跑的輪數少於 `MAX_RETRIEVAL_ROUNDS`（預設 2，最多 3，包含第一輪）時才會繼續。第一輪
就通過門檻的問題不會多花成本；最後一輪仍低於門檻的問題會被婉拒，並只記錄一次知識缺口。每個額外的輪次都會串流
`retry`、`search` 與 `rerank` 階段，Trace 也會在 `rounds` 列出每一輪。

推理迴圈刻意保持有界：一次改寫、一輪檢索（開啟自適應檢索時為有上限的幾輪）、一次決策。開放式的多輪思考與工具調用在
[研發路線](#研發路線agentic-檢索)上；事件協定已經為此設計好，用戶端會渲染任何送達的階段。

### 串流回應格式

`POST /v1/chat` 會回傳 Server-Sent Events：

| 事件 | 內容 | 送出時機 |
| --- | --- | --- |
| `conversation` | `{ conversation_id, message_id }` | 立即送出一次 |
| `status` | `{ stage, ...detail }`，見上表 | 每個階段一次，在第一個 token 之前 |
| `token` | `{ text }` | 生成期間持續送出 |
| `citations` | `{ items: [...] }` | 檢索後送出一次 |
| `trace` | 完整的 `RetrievalTrace` | 結束前送出一次 |
| `done` | `{ answered, confidence, flagged }` | 回答完成時，最後送出一次 |
| `error` | `{ code, message }` | 回答無法完成時取代 `done`，最後送出一次 |

---

## RAG 管線詳解

這一節依序說明管線的每個階段，以及程式中實際使用的預設值。

### 1. 匯入與切塊

| 步驟 | 做什麼 | 備註 |
| --- | --- | --- |
| 載入 | 解析 PDF、DOCX、Markdown 與純文字；網頁會去除導覽列、頁首與頁尾只保留正文；文字以 UTF-8、Big5 或 GB18030 解碼 | 單檔 25 MB |
| 遞迴切塊 | 以能放得下的最大自然邊界切分：段落、換行、中英文句讀，最後才是詞，因此很少把一句話切成兩半 | 相鄰段落保留重疊 |
| Contextual Retrieval | 可選。由聊天模型為每段寫一句「這段在文件中講什麼」的定位說明，與段落一起嵌入，但不會顯示在引用中 | 限制並行數量 |
| 嵌入 | 段落分批轉成 Dense 向量 | 分批處理 |
| 建立索引 | 向量寫入 FAISS（正規化後做內積，`IndexFlatIP`）或 pgvector（cosine）；文字寫入 SQLite FTS5（BM25）或 Postgres `tsvector`（`ts_rank`） | — |

重疊確保跨越邊界的資訊至少完整出現在其中一段。中英混排有特別處理：中文標點（`。！？；：、，`）是切分
邊界；全文檢索以 jieba 斷詞，並用 OpenCC 統一簡繁體，所以「退貨」與「退货」能互相匹配。

### 2. 理解問題

當提問指涉前文，例如「那信用卡呢？」，Agent 會依最近幾輪對話補齊代名詞與省略的部分。
可以單獨理解的問題會直接進入檢索。原始問題與實際用於檢索的查詢都會保留在軌跡中。
最新提問明確使用中文、英文或日文時，預設以該語言回覆。API 可指定回覆語言，難以判斷時則沿用對話或專案設定。

### 3. 混合檢索

Dense 與全文檢索**同時並行**，各自最多取回 `RETRIEVAL_CANDIDATES`（30）筆：

- **Dense 檢索**找出用不同說法表達同一件事的段落（「退款期限」↔「退貨時間」）。
- **全文檢索（BM25）**找出 Dense 模型容易模糊掉的精確字詞：產品型號、錯誤訊息、條款編號、專有名詞。

### 4. Reciprocal Rank Fusion

兩份結果依「排名」而不是「分數」合併，因此兩者不相容的分數尺度永遠不會直接比較：

```
rrf(d) = Σ（每份清單）1 / (k + rank(d))      k 為平滑常數
正規化 = rrf(d) / (清單數 / (k + 1))
```

正規化讓融合分數容易解讀：在每份清單都排第一的段落，分數剛好是 `1.0`。也因此單一的信心門檻，在不同專案
之間代表相同的意義。

### 5. 可信度與時效加權

```
w = base + (1 − base) · trust_score       （段落層級，0–1）
w = w · stale_penalty   若文件已過期（超過 staleness_days 未驗證）
score = 正規化 rrf · w
```

加權發生在信心門檻**之前**，所以在融合路徑上，來源的可信度與新舊會直接影響 Agent 要不要回答，而不只是
影響排序。

### 6. Cross-encoder 重排序

可選。融合後的候選段落會交給 Cross-encoder（預設為多語言模型，可用 `RERANK_MODEL` 更換）重新評分。它會把問題與
段落放在一起閱讀，而不是比較兩個各自獨立的向量，所以更精準但也更慢，因此只用在融合後的候選清單上，而不是
整個索引。原始分數經 sigmoid 壓到 0–1 後成為段落分數，取前 `RETRIEVAL_TOP_K`（6）段進入下一步。若重排序器
沒有安裝或執行失敗，會保留融合後的順序；此時軌跡中的 `reranked_hits` 為空，也不會有 `rerank` 耗時。

> **已知限制。** 啟用重排序時，Cross-encoder 的分數會取代加權後的分數，所以可信度與時效加權只影響候選清單，
> 不影響最後的門檻判斷。保留兩種分數並有意識地合併，是[研發路線](#研發路線agentic-檢索)中證據判斷的一部分。

### 7. 信心門檻

```
confidence = 前 K 段中的最高分
confidence ≥ 專案的 confidence_threshold → 回答
否則 → 婉拒
```

婉拒是正式的結果之一：Agent 會串流一個 `abstain` 階段，用訪客的語言說明文件沒有涵蓋這個問題，把訊息標記為
`answered = false`，並把問題正規化、去重後記錄為知識缺口，同時累計出現次數。

### 8. 依據證據生成回答

Prompt 包含人格與 System Prompt、編號的段落，以及「只能依據這些段落作答並以編號引用」的指示。Token 透過
SSE 串流，引用會對應回文件標題與網址。完成後，訊息與其軌跡會被保存。

**知識缺口變成內容待辦。** 未通過門檻的問題會正規化並記錄出現次數，在儀表板依實際需求排序。模型可以草擬
回答給人審核，核准後的回答會直接寫回知識庫並建立索引。這個佇列會明確告訴你下一份該寫的文件是什麼。

---

## 知識匯入流程

匯入是非同步的。API 在工作排入佇列後立即回應，儀表板會輪詢文件狀態，所以大量爬取不會卡住任何請求。

```mermaid
flowchart LR
    subgraph sources["來源"]
        up["上傳檔案<br/>PDF · DOCX · Markdown · 純文字"]
        crawl["網站爬取<br/>同網域 BFS"]
        sm["Sitemap"]
        conn["Notion · Google Docs"]
    end

    subgraph expand["探索"]
        robots["遵守 robots.txt<br/>限速抓取"]
        readable["移除導覽列、頁首、頁尾<br/>擷取正文"]
        play["Playwright 備援<br/>靜態 HTML 太少時"]
    end

    subgraph process["處理"]
        parse["解析與解碼<br/>utf-8 · big5 · gb18030"]
        chunkit["遞迴切塊<br/>相鄰段落重疊"]
        ctx["Contextual Retrieval<br/><i>可選</i><br/>LLM 為每段寫定位句"]
        emb["分批嵌入"]
    end

    subgraph out["寫入"]
        docrow["文件資料列<br/>摘要 · token 數 · 狀態"]
        chunks["段落資料列<br/>+ 可信度分數"]
        index[("向量 + 全文索引")]
        hook["webhook: document.indexed"]
    end

    up --> parse
    crawl --> robots --> readable --> parse
    sm --> readable
    conn --> parse
    readable -.->|"內容太少"| play -.-> parse
    parse --> chunkit --> ctx --> emb
    emb --> docrow --> chunks --> index --> hook
```

**爬取行為。** 爬蟲只停留在指定的網域、遵守 `robots.txt`、在請求之間加入延遲，並在達到頁數上限時停止。這是成本與雜訊控制，因為每一頁都要花一次嵌入。靜態 HTML 擷取不到足夠文字的頁面，在安裝 Playwright
擴充後會改用無頭瀏覽器渲染。

**刪除會連帶清除。** 移除一個匯入來源，會一併移除它產生的文件與向量，一次爬取可以一個動作完整撤銷。

---

## 功能總覽

### 匯入與索引

- 上傳 PDF、DOCX、Markdown、純文字，單檔 25 MB，依內容類型與副檔名雙重判斷格式
- 選用的 OCR：以能讀圖的模型辨識掃描版 PDF，最多 4 頁並行，並有頁數上限
- 同網域 BFS 網站爬取，遵守 `robots.txt`，擷取正文，可選無頭瀏覽器處理 JavaScript 渲染的頁面
- Sitemap 展開，支援巢狀 Sitemap
- Notion 與 Google Docs 連接器
- 針對中英混排調校的遞迴切塊
- 可選的 Contextual Retrieval
- 以 Redis 與 arq 執行背景工作，未設定佇列時改用內建執行器
- 匯入分步驟追蹤（擷取、解析、OCR、嵌入、儲存），失敗時顯示是哪一步與原因
- 以 lease token 確保同一份文件只有一個 worker 處理，逾時的工作會自動恢復
- 以 Alembic 版本化管理資料庫結構，API 與 worker 啟動時自動升級
- 可重新索引單一來源或整個專案
- 刪除時連帶清除文件、段落與向量

### 檢索與回答

- 回答前以 `status` 事件串流即時推理步驟
- 逐字 SSE 串流，回答立即開始出現
- 對話記憶：追問會先依最近幾輪對話改寫再檢索
- Dense 與 BM25 混合檢索，並行執行
- 正規化的 Reciprocal Rank Fusion
- 可選的 Cross-encoder 重排序，以及最低分數門檻（`RERANK_MIN_SCORE`）過濾弱段落
- 選用的查詢路由：閒聊不檢索直接回覆，規則判斷不了時模型檢查與檢索同時進行
- 選用的自適應檢索：證據不足時改寫查詢再檢索，最多 3 輪，每輪只重排序新的候選段落
- 在信心門檻前套用可信度加權與過期懲罰
- 引用對應回文件標題與網址
- 每個專案各自的信心門檻，以訪客語言婉拒
- 中文感知的文字處理（jieba 斷詞、OpenCC 簡繁正規化）

### 多租戶平台

- 組織、使用者與專案
- 三種權限與前綴各不相同的 API 金鑰
- 每把金鑰的允許來源（網站網域或原生 App ID）與速率限制
- 每個專案各自的模型供應商、門檻、過期天數與 System Prompt
- 用來快速建立專案提示詞與 Widget 設定的人格範本
- 文件層級的啟用與停用，停用後不參與檢索
- 標籤、篩選與各標籤統計

### 營運

- 由實際專案狀態計算的六步上線檢查清單，附「下一步」捷徑
- 安裝驗證：嵌入設定頁會等待第一則來自真實網站的對話並確認上線（從儀表板發起的對話會另外標記，不列入計算）
- 總覽頁的「建議下一步」，依知識缺口、待核准草稿、婉拒率、過期文件與金鑰安全推導
- ⌘K 指令面板，快速前往頁面、執行動作與切換專案
- 每則訊息保存檢索軌跡，可在儀表板檢視，包含各階段耗時、每一輪的檢索結果與使用的模型
- 每則訊息記錄 token 用量（含路由、改寫查詢等回答前的模型呼叫）、回答模型與耗時
- 附「與上期比較」的數據分析：對話與訊息量、每日已回答與婉拒、對照專案門檻的信心分布、對話來源、滿意度、
  過期文件、Token 用量，每張圖都能切換成資料表
- 知識缺口佇列，含出現次數、LLM 草擬回答，以及一鍵寫回知識庫
- 訊息層級的讚與倒讚回饋
- 對話瀏覽與匯出
- 附 HMAC 簽章、傳送紀錄、重試與測試觸發的對外 Webhook
- 可選的 Sentry 錯誤追蹤

### 嵌入式 Agent

- 一段 `<script>`，以 data 屬性設定
- 狀態提示（線上、思考中、輸入中）、已讀提示，以及即時推理面板
- 有節奏的逐字呈現，遇到標點會稍作停頓，讀起來更自然
- 引用標籤、回饋按鈕，以及網路錯誤時的重試
- Shadow DOM 隔離，零執行期相依
- 以發佈用金鑰向 API 讀取設定，修改外觀不必重新部署
- 可自訂主色、淺色／深色／跟隨系統的外觀、顯示角落、頭像、問候語、人格與起始問題
- 串流回答，附行內引用與 Markdown 渲染
- 淺色、深色與自動主題；多語系介面

### 其他用戶端與工具

- Chrome 擴充功能：不用登入就能對任何網站提問；網站本身有 EmbAId 助理時直接打開它
- 環境診斷工具（`tools/setup_cli`）：檢查 macOS Apple Silicon 與 Windows 10／11 的本機部署環境；
  引導式安裝精靈目前支援 macOS

---

## 工具操作與評測

[本機 MCP 服務](tools/embaid_mcp/README.md)可供代理查詢指定專案的文件、標籤與爬取狀態。
寫入筆記或啟動爬取需要管理者啟用，並由使用者逐次確認。
[WebMCP](apps/widget/WEBMCP.md) 讓支援的瀏覽器打開客服視窗並填寫草稿，送出前可編輯。

[爬蟲比較](tools/crawler_comparison/README.md)記錄三套引擎在中央大學網頁重播的結果。
[檢索評測](tools/retrieval_eval/README.md)涵蓋 BEIR、向量資料庫與混合排序。
[中大雙語問答](tools/ncu_eval/README.md)另測來源、必要事實與拒答。
更換嵌入模型或搜尋後端前，請先安排重建索引。

## 研發路線：Agentic 檢索

目前的 Agent 走的是固定且有界的路徑。已上線的第一步是選用的查詢路由與自適應檢索：Agent 會略過閒聊的檢索，
並在證據不足時換個查詢再試，輪數由程式限制。下一階段正在研究中，**尚未上線**，目標是讓檢索更具自主性，
並能判斷證據本身：

- **自主調用工具（Tool Use）。** Agent 自行判斷要再搜尋一次、閱讀整份文件，還是向訪客反問以釐清條件。
  先從唯讀工具與轉介草稿開始，再開放會改變外部狀態的操作。
- **多輪思考與自主規劃。** 把問題拆成子問題、進行多輪檢索，並在回答前自我檢查。輪數、成本與時間上限都由
  模型之外的程式控制，每一步都留在軌跡中。
- **文件衝突與資訊過期下的補查與拒答決策。** 相關不等於正確：一段文字可能符合問題，卻描述了已被取代的政策、
  不同的產品版本，或不適用於這位訪客的條件。Agent 將能分辨「版本不同」「適用對象不同」與「真正矛盾」，
  再決定要**回答、補查更多證據，或婉拒**，而不是預設最新的來源一定是對的。
- **知識同步與存取層級。** 排程同步、版本歷史與增量更新；匿名訪客只能檢索公開內容。

---

## 技術棧

| 面向 | 選擇 |
| --- | --- |
| API | FastAPI、Uvicorn、SSE 串流、自動產生的 Swagger 與 ReDoc |
| 模型串接 | LangChain 供應商整合 |
| 聊天模型 | Anthropic、OpenAI、Ollama，每個專案可選 |
| 嵌入模型 | OpenAI 或 Ollama，每個專案可選 |
| 重排序 | `sentence-transformers` Cross-encoder（可選 `rerank` 擴充） |
| 向量檢索 | 本機用 FAISS，Postgres 上用 pgvector |
| 全文檢索 | 本機用 SQLite FTS5，部署時用 Postgres `tsvector` |
| 關聯式資料庫 | SQLAlchemy 2 async，搭配 SQLite 或 Postgres |
| 中文處理 | jieba 斷詞、OpenCC 正規化 |
| 驗證 | argon2 密碼雜湊、PyJWT access 與 refresh token、Google OAuth |
| 佇列 | Redis 上的 arq，附內建備援 |
| 物件儲存 | S3 或 MinIO，備援為本機檔案系統 |
| 爬取 | httpx 與 BeautifulSoup，可選 Playwright（`crawl` 擴充） |
| 儀表板 | Next.js 15、React 19、TypeScript、CSS 自訂屬性 |
| Widget | 原生 TypeScript、esbuild、Shadow DOM、零執行期相依 |
| 官網 | 靜態 HTML、原生 WebGL 粒子、無框架 |
| SDK | TypeScript、tsup（ESM + CJS + 型別），零執行期相依 |
| 工具鏈 | uv（Python）、pnpm workspaces、ruff、mypy、ESLint、Vitest、pytest |
| CI/CD | GitHub Actions、Docker Compose |

---

## 專案結構

```
EmbAId-Agent/
├── apps/
│   ├── api/                     FastAPI 後端，uv 指令請在此目錄執行
│   │   ├── src/
│   │   │   ├── main.py          App 工廠、中介層、路由註冊
│   │   │   ├── config.py        以環境變數為基礎的設定
│   │   │   ├── db/              SQLAlchemy 模型、async session、Alembic migrations、ID 工具
│   │   │   ├── search/          後端介面 + sqlite_faiss、postgres、factory
│   │   │   ├── rag/             pipeline、router、retriever、rerank、rewrite、prompt、usage
│   │   │   ├── ingestion/       loaders、web crawl、connectors、chunking、contextual、ocr、jobs
│   │   │   ├── providers/       聊天與嵌入模型供應商註冊
│   │   │   ├── security/        argon2、JWT、API 金鑰雜湊、HMAC 簽章
│   │   │   ├── api/             routers/、services/、deps、errors、middleware
│   │   │   └── tasks/           arq 佇列與 worker
│   │   └── tests/               以假物件替代搜尋、嵌入與聊天的離線測試
│   ├── dashboard/               Next.js 管理主控台
│   ├── widget/                  嵌入式 Agent（Shadow DOM）+ 示範頁
│   ├── extension/               Chrome 擴充功能（任何網站的訪客問答）
│   └── landing/                 靜態官網，含 WebGL 粒子首頁與現場示範
├── packages/
│   └── sdk-js/                  @embaid/sdk-js 官方 TypeScript 用戶端
├── tools/
│   └── setup_cli/               環境診斷工具與安裝精靈
├── docker/                      docker-compose.yml 與 Dockerfile
└── .github/                     CI 工作流程與 README 截圖
```

`apps/api` 是以 uv 管理的獨立 Python 專案；dashboard、widget 與 SDK 組成 pnpm workspace。
Landing page 有獨立的 Node 建置腳本，貢獻與維護指南則放在 repository 根目錄。

---

## 快速開始

EmbAId Agent 有三種執行方式。不論哪一種，文件、向量和對話紀錄都只會存在你自己掌控的機器上。

| 方式 | 需要準備 | 適合情境 |
| --- | --- | --- |
| **A. 本機加 Ollama** | Python、Node、[Ollama](https://ollama.com) | 想免費試用，或資料完全不能離開這台電腦。 |
| **B. 本機加雲端模型** | Python、Node、Anthropic 和（或）OpenAI 的 API 金鑰 | 想要最好的回答品質，可以接受依用量付費給模型供應商。 |
| **C. Docker** | 有 Compose 的 Docker | 想要接近正式環境的架構：Postgres、Redis 和獨立的 worker。 |

A 和 B 不需要資料庫伺服器、Redis 或 Docker。預設使用 SQLite、FAISS，背景工作直接在 API 裡執行。

### 前置需求

| 工具 | 版本 | 安裝方式 |
| --- | --- | --- |
| Python | 3.13 | 第一次執行 `uv sync` 時，`uv` 會自動下載 |
| [uv](https://github.com/astral-sh/uv) | 最新版 | `curl -LsSf https://astral.sh/uv/install.sh \| sh` |
| Node.js | 20 以上 | [nodejs.org](https://nodejs.org) 或 `nvm install 20` |
| pnpm | 10 | `corepack enable`（repo 已鎖定確切版本） |
| Ollama | 最新版 | 只有方式 A 需要：[ollama.com/download](https://ollama.com/download) |
| Docker | 含 Compose v2 | 只有方式 C 需要 |

### 方式 A、B：在本機執行

**1. 下載專案並安裝依賴。**

```bash
git clone https://github.com/ShiYu0318/EmbAId-Agent.git
cd EmbAId-Agent
pnpm install                              # 儀表板、widget 與 SDK
(cd apps/api && uv sync --extra dev)      # API 與它的依賴
pnpm --filter @embaid/widget build        # API 會以 /widget.js 提供這個檔案
```

**2. 建立 API 設定檔。** 最快的方式是用設定精靈：它會產生 `JWT_SECRET`、問你要用哪種模型、自動填好對應的
設定、請你輸入需要的金鑰，還會告訴你該下載哪些 Ollama 模型：

```bash
cd apps/api
uv run python -m src.setup                    # 或加上 --preset ollama | anthropic | openai | gemini | groq | openrouter | deepseek
```

想手動設定的話，複製範本 `cp .env.example .env`。每一行都有註解，必填的只有兩項：

- `JWT_SECRET`：貼上 `openssl rand -hex 32` 產生的字串。
- 模型。**方式 A** 先下載兩個模型，再把預設值改成 Ollama：

  ```bash
  ollama pull qwen3.5:4b              # 對話模型
  ollama pull nomic-embed-text    # 向量模型
  ```

  ```bash
  DEFAULT_CHAT_PROVIDER=ollama
  DEFAULT_CHAT_MODEL=qwen3.5:4b
  DEFAULT_EMBEDDING_PROVIDER=ollama
  DEFAULT_EMBEDDING_MODEL=nomic-embed-text
  EMBEDDING_DIMENSIONS=768
  ```

  **方式 B** 維持預設值，填入 `ANTHROPIC_API_KEY`（對話）和 `OPENAI_API_KEY`（向量）。也可以混著用，
  例如向量用 Ollama、對話用雲端模型。

這些是**新專案**的預設值。專案會沿用建立當下的模型設定，之後可以在儀表板的「設定」頁修改。

**一個指令同時啟動。** 在 repo 根目錄執行：

```bash
pnpm dev
```

它會在同一個終端機裡同時執行第 3、4 步，每行輸出前面標上 `[api]` 或 `[dashboard]`。按 Ctrl+C，或其中一個服務
結束時，兩個服務都會停止。想分開在兩個終端機啟動的話，照第 3、4 步操作即可。

**3. 啟動 API**（第一個終端機）：

```bash
cd apps/api
uv run uvicorn src.main:app --reload
```

打開 `http://localhost:8000/health` 確認狀態，它只會回 `{"status": "ok"}`。哪些模型供應商已經設定好，以及
啟動幾秒後 `EMBEDDING_DIMENSIONS` 和向量模型實際輸出的維度是否一致，請看儀表板的「設定」頁；登入後也可以從
`GET /v1/system/status` 取得同一份報告。非正式環境的互動式 API 文件在 `/docs`。

**4. 啟動儀表板**（第二個終端機，在 repo 根目錄）：

```bash
pnpm --filter @embaid/dashboard dev
```

打開 `http://localhost:3000` 註冊帳號，接著照著[建立你的第一個 Agent](#建立你的第一個-agent)操作。儀表板預設連到
`http://localhost:8000`；要改成其他位址，把 `apps/dashboard/.env.example` 複製成 `apps/dashboard/.env.local`，
再設定 `NEXT_PUBLIC_API_URL`。

**API 的選用功能：**

```bash
uv sync --extra dev --extra rerank    # Cross-encoder 重排序（第一次使用時會下載模型）
uv sync --extra dev --extra crawl     # 爬取大量使用 JavaScript 的網站時，用無頭瀏覽器補抓
uv sync --extra dev --extra ocr       # 把掃描版 PDF 頁面轉成圖片供 OCR 使用（需設定 OCR_ENABLED=true）
uv run playwright install chromium    # 加了 crawl 之後執行一次
```

### 方式 C：Docker

```bash
cp apps/api/.env.example apps/api/.env    # 照步驟 2 設定 JWT_SECRET 和模型
docker compose -f docker/docker-compose.yml up --build
```

這會啟動 API（`:8000`）、儀表板（`:3000`）、背景 worker、含 pgvector 的 Postgres，以及 Redis。Compose 會自行覆寫
儲存相關設定：資料和搜尋用 Postgres，工作佇列用 Redis，上傳的檔案存在共用的 volume。API 的映像檔會一併打包並提供
widget。

- **Ollama：** 容器透過 `host.docker.internal` 連到你電腦上的 Ollama。想把 Ollama 也放進 Docker，加上
  `--profile ollama`，設定 `OLLAMA_BASE_URL=http://ollama:11434`，再用
  `docker compose -f docker/docker-compose.yml exec ollama ollama pull qwen3.5:4b` 把模型下載進去。
- **port 被佔用：** 用 `API_PORT`、`DASHBOARD_PORT`、`POSTGRES_PORT`、`REDIS_PORT` 改掉，例如
  `POSTGRES_PORT=5433 docker compose -f docker/docker-compose.yml up --build`。
- **對外開放的範圍：** Postgres、Redis、Qdrant 與 Ollama 只發佈在 `127.0.0.1`，因為它們使用預設密碼或沒有驗證。
  只有 API 與儀表板監聽所有網路介面。
- **從舊版升級：** 容器現在以非特權使用者（uid 10001）執行。舊版建立的資料 volume 屬於 root，請執行一次
  `docker compose -f docker/docker-compose.yml run --rm --user root api chown -R app:app /app/data` 交出擁有權。
- **用 Qdrant 取代 pgvector：**
  `SEARCH_BACKEND=qdrant UV_EXTRAS="--extra qdrant" docker compose -f docker/docker-compose.yml --profile qdrant up --build`。
- **選用套件：** 用 `UV_EXTRAS` 裝進 API 的映像檔，例如
  `UV_EXTRAS="--extra bedrock --extra rerank" docker compose -f docker/docker-compose.yml up --build`。
- **不是在 localhost 使用：** 儀表板在建置時就會把 API 位址寫進去，所以要用 API 的公開網址建置：
  `PUBLIC_API_URL=https://api.example.com docker compose ... up --build`。

### 其他 workspace

```bash
pnpm -r build                          # widget、SDK 與儀表板
pnpm -r test                           # 所有 JavaScript 測試
open apps/widget/demo.html             # widget 隔離示範（需先建置 widget）
cd apps/landing && pnpm serve          # 官網與實際嵌入的 widget，在 :4180
```

建置公開版官網時，若沒有公開架設的儀表板，可以把登入按鈕隱藏、讓「開始建立 Agent」按鈕導向安裝說明；或者兩者
都指向你架設好的儀表板：

```bash
LANDING_DASHBOARD_URL="" node apps/landing/build.mjs
LANDING_DASHBOARD_URL=https://app.example.com node apps/landing/build.mjs
```

---

## 建立你的第一個 Agent

從空白的資料庫，到 Agent 在網站上回答問題。儀表板的上線進度條會依專案的實際狀態，一步步幫你打勾。

1. **註冊帳號並建立專案。** 在 `http://localhost:3000` 註冊，接著建立專案。人設範本（客服、技術文件、內部知識）
   會幫你填好系統提示、問候語和建議問題，之後都可以修改。
2. **加入知識。** 在「知識庫」拖入 PDF、Word、Markdown 或純文字檔，或是加入網站，讓爬蟲在你允許的網域內沿著
   連結抓取。每份文件都會顯示狀態，索引完成後會從「處理中」變成「就緒」。點開文件可以檢查抽出的文字和切塊，
   不該公開的內容可以停用。
3. **調整 Agent。** 在「客製化工作室」設定名稱、頭像、問候語、人設、主題色和建議問題。右邊的預覽就是真正的
   widget，你看到的就是訪客看到的。點預覽裡的建議問題，可以看到範例回答的樣子。
4. **部署。** 在「嵌入設定」建立一把可公開金鑰，並列出允許使用它的網站。你會拿到要貼上的程式碼，儀表板右下角的
   測試機器人也會解鎖，不用離開儀表板就能試用部署後的 Agent。
5. **測試回答。** 點開右下角的測試機器人提問，展開推理步驟，就能看到檢索到哪些內容、信心多高、引用了哪些來源。
   「檢索軌跡」可以看任何一則回答的完整細節。
6. **放到你的網站上。** 把程式碼貼在 `</body>` 前面。嵌入設定頁會等待第一則來自真實網站的對話，收到後就會
   變成綠色；從儀表板發出的對話會另外標記，不會被當成網站已經接上。
7. **持續改善。** Agent 答不出來的問題會集中到「知識缺口」，依訪客詢問的次數排序。草擬答案、核准之後，
   就會直接寫回知識庫。

> **沒有網站也能先試嵌入：** 把程式碼存成 `index.html`，在那個資料夾執行 `python3 -m http.server 8080`，
> 再打開 `http://localhost:8080`。如果金鑰有設定允許網域，要把 `http://localhost:8080` 加進去。

---

## 設定

| 位置 | 設定什麼 | 何時讀取 |
| --- | --- | --- |
| `apps/api/.env` | API 和 worker：儲存、模型、檢索、登入 | 啟動時 |
| `apps/dashboard/.env.local` | 儀表板：要連到哪個 API | `next build` 或 `next dev` 時（會編譯進程式） |
| `docker/docker-compose.yml` | Docker 版的覆寫設定：Postgres、Redis、port | `docker compose up` 時 |
| 儀表板 →「設定」 | 每個專案的模型、信心門檻、語言 | 立即生效 |

`apps/api/.env` 裡的每一項設定，也可以用同名的環境變數傳入。`apps/api/.env.example` 對每一項都有說明。

### 模型

| 設定 | 選項 | 說明 |
| --- | --- | --- |
| `DEFAULT_CHAT_PROVIDER` | `anthropic`、`openai`、`ollama`、[OpenAI 相容服務](#openai-相容服務)或[企業雲](#企業雲) | 負責寫出回答。 |
| `DEFAULT_CHAT_MODEL` | 該供應商的任一模型名稱 | 例如 `claude-sonnet-5-5`（預設）、`claude-sonnet-5`、`qwen3.5:4b` |
| `DEFAULT_EMBEDDING_PROVIDER` | `openai`、`ollama`、`gemini`、`openai_compatible`、`azure_openai`、`bedrock`、`vertex` | 把文字轉成搜尋用的向量。 |
| `DEFAULT_EMBEDDING_MODEL` | 該供應商的任一向量模型 | 見下表 |
| `EMBEDDING_DIMENSIONS` | 數字 | 必須和向量模型完全一致。 |
| `ANTHROPIC_API_KEY`、`OPENAI_API_KEY` | 你的金鑰 | 只會送給該供應商。 |
| `OLLAMA_BASE_URL` | `http://localhost:11434` | Ollama 的位址。 |

常見的向量模型與維度：

| 供應商 | 模型 | `EMBEDDING_DIMENSIONS` |
| --- | --- | --- |
| OpenAI | `text-embedding-3-small` | 1536 |
| OpenAI | `text-embedding-3-large` | 3072 |
| Ollama | `nomic-embed-text` | 768 |
| Ollama | `mxbai-embed-large` | 1024 |
| Ollama | `bge-m3`（中文表現好） | 1024 |
| Gemini | `gemini-embedding-001` | 3072 |

#### OpenAI 相容服務

很多服務都在自己的網址提供 OpenAI 格式的 API。填好金鑰後，把供應商名稱設為 `DEFAULT_CHAT_PROVIDER`
（或在儀表板的「設定」為個別專案選擇）就能使用。

| 供應商 | 金鑰設定 | 對話 | 向量 | 範例模型 |
| --- | --- | --- | --- | --- |
| `openrouter` | `OPENROUTER_API_KEY` | 可 | 否 | `anthropic/claude-sonnet-5`（一把金鑰就能用上百種模型） |
| `groq` | `GROQ_API_KEY` | 可 | 否 | `llama-3.3-70b-versatile`（速度很快） |
| `gemini` | `GEMINI_API_KEY` | 可 | 可 | `gemini-3.8-flash`、`gemini-embedding-001` |
| `mistral` | `MISTRAL_API_KEY` | 可 | 否 | `mistral-small-latest` |
| `deepseek` | `DEEPSEEK_API_KEY` | 可 | 否 | `deepseek-flash` |
| `openai_compatible` | `OPENAI_COMPATIBLE_BASE_URL`，`OPENAI_COMPATIBLE_API_KEY` 可不填 | 可 | 可 | 你的伺服器上的模型：vLLM、LM Studio、Together、Mistral、API 閘道 |

模型名稱經常更新，請以各家的模型清單為準。缺少金鑰的供應商，在儀表板會標示「未設定」。

#### 企業雲

| 供應商 | 設定 | 對話 | 向量 | 安裝 |
| --- | --- | --- | --- | --- |
| `azure_openai` | `AZURE_OPENAI_ENDPOINT`、`AZURE_OPENAI_API_KEY`，`AZURE_OPENAI_API_VERSION` 可不填 | 可 | 可 | 已內建 |
| `bedrock` | `AWS_REGION`；憑證走 AWS 標準機制（環境變數、`~/.aws`、IAM 角色） | 可 | 可 | `uv sync --extra bedrock` |
| `vertex` | `GOOGLE_CLOUD_PROJECT`，`GOOGLE_CLOUD_LOCATION` 可不填；憑證來自 `gcloud auth application-default login` 或服務帳號 | 可 | 可 | `uv sync --extra vertex` |

使用 Azure 時，模型名稱要填你在 Azure 建立的**部署名稱**，不是模型本身的名稱。

**更換向量模型**後，既有的向量就不能用了，之後要在儀表板對每個專案重新索引。使用 Postgres 後端時，向量欄位的
長度是固定的，還要先刪除一次搜尋用的表格（`DROP TABLE search_chunks;`），API 重新啟動時會用新的長度
重建。

### 儲存與背景工作

| 設定 | 預設值 | 作用 |
| --- | --- | --- |
| `DATABASE_URL` | `apps/api/data` 裡的 SQLite 檔 | 改成 `postgresql+asyncpg://…` 就會使用 Postgres。 |
| `SEARCH_BACKEND` | `sqlite_faiss` | `sqlite_vec` 使用單檔交易式索引（`uv sync --extra sqlite-vec`）。`postgres` 會在同一個資料庫裡使用 pgvector 加全文檢索。`qdrant` 把向量和關鍵字搜尋都放在 [Qdrant](https://qdrant.tech)（需要 `uv sync --extra qdrant`）。 |
| `QDRANT_URL`、`QDRANT_API_KEY`、`QDRANT_COLLECTION_PREFIX` | `http://localhost:6333` | 搭配 `SEARCH_BACKEND=qdrant` 使用。可以用 `docker run -p 6333:6333 qdrant/qdrant` 啟動伺服器、使用 Qdrant Cloud，或設成 `:memory:` 直接在 API 程序裡執行。Collection 會依第一次寫入的向量長度建立，向量維度不同的專案要用不同的前綴。 |
| `QUEUE_ENABLED` | `false` | `true` 會把匯入工作送到 Redis，交給獨立的 worker 處理（`uv run arq src.tasks.worker.WorkerSettings`）。Redis 連不上時，API 會改成自己執行。 |
| `REDIS_URL` | `redis://localhost:6379` | 開啟佇列時使用。 |
| `STORAGE_ENDPOINT_URL`、`STORAGE_ACCESS_KEY`、`STORAGE_SECRET_KEY`、`STORAGE_BUCKET` | 未設定 | 把上傳的檔案存到任何 S3 相容的儲存空間（AWS S3、Cloudflare R2、MinIO）。未設定時存在 `apps/api/data/objects`。 |

在 SQLite 和 Postgres 之間切換不會搬移資料，要重新上傳檔案或重新爬取網站。

API 與 worker 啟動時會自動套用資料庫 schema migration（Alembic，位於 `apps/api/src/db/migrations`），
升級不需要手動步驟；在引入版本化 migration 之前建立的資料庫也會直接沿用。要修改 schema，先改 model，
再到 `apps/api` 執行 `uv run alembic revision --autogenerate -m "..."`。

### 檢索調校

檢索相關的預設值會隨專案演進而調整，因此不在這裡重複列出，目前的數值請見 `apps/api/src/config.py` 與
`apps/api/.env.example`。

| 變數 | 作用 |
| --- | --- |
| `RETRIEVAL_CANDIDATES` | 融合前從每個後端取回的候選數。越高召回越好，成本也越高。 |
| `RETRIEVAL_TOP_K` | 重排序後交給模型的段落數。 |
| `CONFIDENCE_THRESHOLD` | 拒答門檻的全域預設值，可在每個專案覆寫。 |
| `QUERY_ROUTING_ENABLED` | 閒聊（打招呼、道謝、感嘆）不檢索也不記錄知識缺口，直接回覆。預設關閉，詳見[Agent 推理流程](#agent-推理流程)。 |
| `QUERY_ROUTING_MODEL_CHECK` | 開啟路由時，對規則認不出的短訊息詢問聊天模型（每則一次小呼叫）。設為 `false` 則只用免費的規則。 |
| `ADAPTIVE_RETRIEVAL_ENABLED` | 第一輪低於門檻時，先用模型改寫的查詢再檢索一次，再決定是否婉拒。預設關閉，詳見[Agent 推理流程](#agent-推理流程)。 |
| `MAX_RETRIEVAL_ROUNDS` | 開啟自適應檢索時每個問題的檢索輪數上限，包含第一輪（預設 2，最多 3）。每多一輪要多一次小型模型呼叫、一次嵌入、一次搜尋，並把該輪新的候選段落對問題重排序、把仍與問題相關的段落對新查詢重排序。 |
| `RERANK_ENABLED` | Cross-encoder 重排序。需要 `rerank` 選用功能，沒有安裝時會略過。 |
| `RERANK_MODEL` | 重排序使用的 Cross-encoder（預設為多語模型）。 |
| `RERANK_MIN_SCORE` | `0` 保留所有檢索到的段落。大於 `0` 時，重排序分數低於它的段落不會放進提示與引用，所以只用到一頁的答案只會引用那一頁，而不是整個 top-k。分數最高的段落一定保留，信心門檻仍照常決定要不要回答。沒有重排序時不起作用。 |
| `RERANK_PROVIDER` | `local`（上面的 Cross-encoder），或用 `cohere`／`jina`／`voyage` 的託管重排序 API，搭配 `COHERE_API_KEY`／`JINA_API_KEY`／`VOYAGE_API_KEY`。託管版不用額外安裝，但每次提問的候選段落都會送到該服務。 |
| `RERANK_API_MODEL` | 託管重排序使用的模型，預設為 `rerank-v3.5`（Cohere）或 `jina-reranker-v2-base-multilingual`（Jina）或 `rerank-2.5-lite`（Voyage）。 |
| `OLLAMA_REASONING`、`OLLAMA_TEMPERATURE` | `qwen3.5:4b` 預設關閉推理、溫度設為 0。其他 Ollama 模型在省略這兩項時採用模型自己的設定。 |
| `CRAWL_CONTENT_SELECTORS` | 主機名稱對應正文 CSS 選取器的 JSON，需安裝 `scrapling` extra。 |
| `CRAWL_STRUCTURED_CONTENT` | 用 Scrapling 擷取網頁正文並保留 Markdown 標題、列表與表格。API 和 worker 需先安裝 `uv sync --extra scrapling`，再為網站建立新索引。預設關閉。 |
| `CHUNK_STRATEGY` | 預設 `auto`。辨識到 Markdown 標題時按章節切塊，純文字則遞迴切塊。兩種策略也可手動指定。 |
| `CONTEXT_COMPRESSION_ENABLED` | 在提示中引用重複的來源資訊。預設開啟。 |
| `CONTEXTUAL_EMBEDDING_ENABLED` | 建立索引時由 LLM 為每段寫一句定位說明。檢索更準，但每段都要呼叫一次模型。 |
| `OCR_ENABLED` | 用能讀圖的聊天模型辨識沒有文字層的 PDF 頁面（掃描檔），每頁呼叫一次模型。預設關閉，需要 `ocr` extra。關閉時，整份都是掃描頁的 PDF 會失敗並說明原因。 |
| `OCR_PROVIDER`、`OCR_MODEL` | OCR 使用的聊天供應商與模型，留空就沿用專案的聊天模型。模型必須能讀圖，掃描頁會傳給該供應商。 |
| `OCR_MAX_PAGES` | 一份文件最多 OCR 幾頁（預設 `50`），超過就失敗，避免模型費用失控。 |
| `DOCUMENT_STALENESS_DAYS` | 文件超過多久視為過時並降低權重。 |

### 伺服器、安全與登入

| 設定 | 預設值 | 作用 |
| --- | --- | --- |
| `JWT_SECRET` | 無 | 簽署登入憑證。必填；正式環境至少 32 個字元。 |
| `CORS_ORIGINS` | `http://localhost:3000` | 儀表板的網址，以逗號分隔。正式環境不接受萬用字元。widget 用的端點任何網站都能呼叫，由可公開金鑰決定是否提供服務。 |
| `API_PUBLIC_URL`、`DASHBOARD_URL` | localhost | 對外的網址，用於連結和 OAuth。 |
| `RATE_LIMIT_PUBLISHABLE` | `20` | 瀏覽器端金鑰每分鐘的請求上限。 |
| `RATE_LIMIT_SECRET` | `200` | 伺服器端金鑰每分鐘的請求上限。 |
| `RATE_LIMIT_PER_IP` | `600` | 同一個用戶端位址每分鐘的請求上限，不分金鑰，避免有人用亂編的金鑰繞過金鑰限制。設為 `0` 關閉。 |
| `RATE_LIMIT_BACKEND` | `memory` | `memory` 在每個 API 行程內計數。`redis` 把計數放在 `REDIS_URL`，所有副本共用同一個視窗；Redis 連不上時退回記憶體計數。compose 檔設為 `redis`。 |
| `ALLOW_PRIVATE_NETWORK_TARGETS` | `false` | 允許爬取來源與 webhook 連到 loopback、私有與 link-local 位址。除非是在可信任的部署裡爬內部網站，否則不要開。 |
| `CRAWL_MAX_RESPONSE_BYTES` | `5000000` | 爬蟲願意下載的單一頁面或 sitemap 大小上限。 |
| `API_DOCS_ENABLED` | 未設定 | `/docs`、`/redoc` 與 `/openapi.json`。未設定時，非正式環境開啟、正式環境關閉。 |
| `GOOGLE_CLIENT_ID`、`GOOGLE_CLIENT_SECRET` | 未設定 | 啟用「使用 Google 繼續」和 Google 文件匯入。 |
| `SENTRY_DSN` | 未設定 | 錯誤回報。留空時不會送出任何資料。 |

**Google 登入：** 在 Google Cloud Console 建立類型為「網頁應用程式」的 OAuth 用戶端，把
`<OAUTH_REDIRECT_BASE>/auth/oauth/google/callback`（本機是 `http://localhost:8000/auth/oauth/google/callback`）
加入已授權的重新導向 URI，再把用戶端 ID 和密鑰填進 `.env`。

正式環境中，若 `JWT_SECRET` 仍是預設值，或 CORS 來源使用萬用字元，API 會拒絕啟動。其他沒有列出的設定都是選用的，
未設定時會安全地略過。

**放在反向代理後面時：** 位址限流用的是伺服器看到的用戶端位址。請讓代理送出 `X-Forwarded-For`，並讓 uvicorn
信任它（`FORWARDED_ALLOW_IPS=<代理位址>` 或 `--forwarded-allow-ips`），否則所有訪客都會被當成代理的位址，共用同一個上限。

---

## 嵌入 Agent

想針對不屬於你的網站提問，請改用 [Chrome 擴充功能](#chrome-擴充功能)。

儀表板的「嵌入設定」頁會幫你產生這段程式碼：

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
| `src` | 是 | 你的 API 會在 `/widget.js` 提供 widget。若檔案放在 CDN，用 `NEXT_PUBLIC_WIDGET_URL` 指定。 |
| `data-key` | 是 | 可公開金鑰，放在網頁裡是安全的，詳見[安全模型](#安全模型)。 |
| `data-project` | 是 | Agent 要回答的專案。 |
| `data-api-url` | 否 | 你的 API。預設為提供這支 script 的伺服器。 |

widget 啟動時會從 `GET /v1/widget-config` 讀取外觀與建議問題，所以在儀表板做的修改，重新整理頁面就會生效，
不用改動你的網站。它完全在 Shadow DOM 裡渲染，網站的 CSS 不會影響它，它的樣式也不會外洩。

**發布嵌入程式碼。** 把程式碼加到網站共用版型的 `</body>` 前，或使用 CMS 的全站自訂程式碼區，
再發布網站。用開發者工具修改只影響目前的頁面，重新整理就會消失。先在「嵌入設定」開啟測試
機器人，再到已發布的頁面送一題，確認安裝狀態。

**上線前：**

- 用 **https** 提供 API。https 的網頁無法載入 http 的 script，也無法呼叫 http 的 API。
- 以 API 的公開網址設定 `NEXT_PUBLIC_API_URL` 再建置儀表板，產生的程式碼才會指向它，而不是 `localhost`。
- 把金鑰的允許網域設成你的網站。任何網站都能連到 widget 的端點，但限定網域的金鑰從其他地方使用時會回傳 `403`。

---

## Chrome 擴充功能

Widget 適合用在你自己擁有的網站；EmbAId Chrome 擴充功能則涵蓋其他所有網站：任何人都能對正在看的網站提問，
不需要帳號。

- 網站本身已嵌入 EmbAId 時，工具列圖示會顯示 ✓，點下去會打開網站自己的助理。
- 沒有的話，擴充功能會在頁面上打開同一套元件，先用目前頁面立即回答，同時由瀏覽器在背景讀同一網站最多 20 個
  公開頁面（每秒一頁、遵守 `robots.txt`、不帶 cookie）。
- 讀到的文字只放進這台裝置、這個網站專屬的記憶體索引，不會加入任何專案，閒置一小時後刪除。

| | Widget | 擴充功能 |
| --- | --- | --- |
| 由誰安裝 | 網站擁有者，加在網站的 HTML 裡 | 任何人，裝在自己的 Chrome |
| 回答依據 | 專案的知識庫 | 目前頁面與同網站最多 20 頁 |
| 憑證 | 可公開金鑰（`pub_…`） | 自動取得的匿名裝置憑證 |
| 用量上限 | 依金鑰與位址 | 每台裝置每小時 30 題、每個位址每天 200 題（可調整） |

安裝方式與 `GUEST_*` 伺服器設定請見[擴充功能說明](apps/extension/README.zh-TW.md)（[English](apps/extension/README.md)）。

---

## 疑難排解

| 狀況 | 原因與解法 |
| --- | --- |
| 文件一直停在「處理中」 | `QUEUE_ENABLED=true` 但沒有啟動 worker。啟動一個（`uv run arq src.tasks.worker.WorkerSettings`），或改成 `QUEUE_ENABLED=false`。 |
| 文件最後變成「失敗」 | 在儀表板點開文件看錯誤訊息。通常是向量模型的供應商連不上，或缺少金鑰。 |
| `provider_unavailable: openai_api_key is not set` | 專案使用的供應商沒有金鑰。補上金鑰，或在「設定」把專案改用其他模型。 |
| `expected N dimensions, not M` | `EMBEDDING_DIMENSIONS` 和向量模型不一致。儀表板的「設定」頁會顯示實際的維度（`GET /v1/system/status` 也有）。改正後參考[更換向量模型](#模型)。 |
| Ollama：connection refused | 啟動 Ollama（`ollama serve`），並確認 `OLLAMA_BASE_URL`。從 Docker 連線時，主機是 `host.docker.internal`。 |
| 儀表板連不到 API，或出現 CORS 錯誤 | 把儀表板的網址加進 `CORS_ORIGINS`，並確認 `NEXT_PUBLIC_API_URL`。 |
| 網站上沒有出現 widget | 打開瀏覽器主控台。`widget.js` 404：建置 widget。`403`：把網站加進金鑰的允許網域。混合內容錯誤：用 https 提供 API。 |
| 看不到「使用 Google 繼續」 | 設定 `GOOGLE_CLIENT_ID` 和 `GOOGLE_CLIENT_SECRET`。 |
| 每個問題都被拒答 | 還沒有索引任何內容，或信心門檻對你的內容來說太嚴格。先看檢索軌跡，再到「設定」調低門檻。 |

---

## 使用 SDK

```bash
npm install @embaid/sdk-js
```

串流一個有依據的回答。`apiKey` 與 `projectId` 都是必填，金鑰類型會從前綴自動判斷：

```ts
import { EmbAId } from "@embaid/sdk-js";

const client = new EmbAId({
  apiKey: process.env.EMBAID_KEY!,          // pub_… 或 sbx_…
  projectId: process.env.EMBAID_PROJECT_ID!,
});

for await (const event of client.chat.stream({ message: "退款期限是多久？" })) {
  if (event.type === "token") process.stdout.write(event.text);
  if (event.type === "citations") console.log("\n來源：", event.citations.map((c) => c.title));
  if (event.type === "done" && event.flagged) {
    console.log("\n已婉拒，並記錄為知識缺口。");
  }
}
```

串流是一個型別化的 `AsyncGenerator`，事件型別包括 `conversation`、`status`、`token`、`quick_replies`、
`citations`、`trace`、`done`、`error`，以及一個 `unknown` 型別，讓伺服器未來新增的事件不會讓既有用戶端出錯。
`done` 帶有 `answered`、`confidence` 與 `flagged`。需要完整結果而不是串流時，改用 `chat.send()`；除了回答與引用，
它還會回傳 `answered`、`flagged`、`quickReplies`、`confidenceScore` 與 `refusalReason`。

管理功能需要私密金鑰，而且必須在伺服器端執行：

```ts
const admin = new EmbAId({
  apiKey: process.env.EMBAID_SECRET_KEY!,   // sk_…
  projectId: process.env.EMBAID_PROJECT_ID!,
});

await admin.sources.create({
  type: "url_crawl",
  config: { url: "https://example.com/docs", max_pages: 50 },
});
```

專案層級的資源（`sources`、`documents`、`apiKeys`、`tags`、`knowledgeGaps`、`analytics`、`webhooks`）會從
建構子讀取專案，因此不需要再傳專案參數。若用非私密金鑰呼叫它們，會在呼叫當下拋出 `EmbAIdPermissionError`，
而不是送出一個伺服器一定會拒絕的請求，用戶端拒絕透過瀏覽器安全的金鑰洩漏管理操作。

SDK 提供 ESM、CJS 與型別宣告，沒有執行期相依。

---

## API 參考

互動式文件位於 `/docs`（Swagger）與 `/redoc`；正式環境預設關閉，設定 `API_DOCS_ENABLED=true` 才會開啟。所有錯誤都使用相同的格式：
`{"detail": {"code": "...", "message": "..."}}`。完整端點清單請見[英文版 README](README.md#api-reference)，
以下列出最常用的部分：

| 方法 | 路徑 | 驗證 | 用途 |
| --- | --- | --- | --- |
| `POST` | `/auth/signup`、`/auth/login` | 無 | 註冊與登入 |
| `POST` `GET` | `/v1/projects` | JWT | 建立與列出專案 |
| `POST` | `/v1/projects/{id}/documents/upload` | JWT | 上傳檔案 |
| `POST` `GET` | `/v1/projects/{id}/api-keys` | JWT | 建立與列出金鑰 |
| `POST` | `/v1/chat` | API 金鑰 | 提問，以 SSE 串流回傳推理步驟與回答 |
| `GET` | `/v1/widget-config` | 發佈用金鑰 | Widget 啟動設定 |
| `GET` | `/v1/system/status` | JWT | 已設定的供應商、搜尋後端與向量維度檢查 |
| `GET` | `/v1/conversations` | JWT | 瀏覽對話（可依 `channel` 篩選：`widget`、`dashboard`、`api`） |
| `GET` | `/v1/messages/{id}/trace` | JWT | 完整檢索軌跡 |
| `GET` | `/v1/projects/{id}/analytics` | JWT | 數據分析，含每日回答與婉拒、信心分布、來源管道與上期比較 |
| `GET` | `/v1/projects/{id}/knowledge-gaps` | JWT | 依頻率排序的未回答問題 |

---

## 安全模型

### 三種金鑰

| 類型 | 前綴 | 放在哪裡 | 能做什麼 |
| --- | --- | --- | --- |
| **發佈用** | `pub_` | 瀏覽器、公開 HTML | 只能使用對話端點、只限一個專案，並受允許網域限制 |
| **私密** | `sk_` | 只能放在你的後端 | 完整管理權限 |
| **沙盒** | `sbx_` | 測試 | 與發佈用相同，但對話會標記為測試 |

金鑰在伺服器端產生，只以 SHA-256 雜湊值加上簡短的顯示前綴儲存。明文只會在建立時回傳一次，遺失後無法找回，
只能撤銷並換一把新的。因此即使資料庫外洩，拿到的也只是雜湊值，而不是可用的憑證。

### 為什麼把發佈用金鑰放在公開 HTML 裡是安全的

道理與 Stripe 的 publishable key 或 Google Maps 的瀏覽器金鑰相同：

1. 它只能使用對話端點，而且只限建立它的那個專案。它無法讀取原始文件，也無法修改任何設定。
2. 它受允許網域限制。被複製到其他網站使用時，請求會被以 `403` 拒絕。
3. 它有獨立於伺服器端金鑰的每分鐘速率限制。

最壞的情況，是有人從你已經核准的網域，以受限的頻率送出對話訊息。真正能改變設定的 `sk_` 金鑰永遠不會出現在
瀏覽器中。

### 其他控制

- argon2id 密碼雜湊；短效的 JWT access token 搭配輪替的 refresh token。不論信箱是否存在，登入花費的時間都一樣。
- Google 登入只接受已驗證的 Google 信箱，並把 token 放在 URL fragment 交給儀表板；fragment 不會送到伺服器，
  也不會寫進存取紀錄。
- 對外請求會先檢查。爬取來源、sitemap 項目與 webhook 網址不能指向 loopback、私有、link-local 或雲端 metadata
  位址；儲存網址時檢查一次，每次請求與每一次轉址再檢查一次。設定 `ALLOW_PRIVATE_NETWORK_TARGETS=true` 可解除。
  每條連線都連到通過檢查的那個位址，所以檢查之後才改變的 DNS 回應（DNS rebinding）無法把連線導走；`Host` 標頭與
  TLS 驗證仍使用原本的主機名稱。使用無頭瀏覽器渲染時，瀏覽器的所有流量都經過一個本機代理：代理解析每個主機、
  檢查後連到已檢查的位址，瀏覽器自己不解析任何主機，所以頁面、頁面的腳本與所有子資源都綁定了位址。
- 限流分三層：每把金鑰（各自的 `rate_limit_per_minute`）、每個用戶端位址、以及登入端點。設定
  `RATE_LIMIT_BACKEND=redis` 時，計數放在 Redis，所有 API 副本共用；Redis 連不上時，API 會改在記憶體內計數，
  直到 Redis 恢復。預設值 `memory` 是每個行程各自計數。
- Docker 映像以非特權使用者執行，compose 檔只把 Postgres、Redis、Qdrant 與 Ollama 發佈在 `127.0.0.1`。
- 每個回應都帶安全標頭：`default-src 'none'` 的內容安全政策、`Permissions-Policy`、`X-Frame-Options`、`nosniff`，
  正式環境加上 HSTS。CORS 嚴格；非開發環境不接受萬用字元來源。
- `/health` 不透露任何部署資訊；設定細節需要登入才看得到。
- Webhook 內容以 HMAC-SHA256 簽章，接收端可以驗證來源與完整性
- 爬蟲遵守 `robots.txt`，並以明確的 user agent 表明身分
- 上傳上限 25 MB，分段讀取，解析前先驗證格式。檔名會被簡化成單一安全的路徑片段，儲存的檔案無法離開儲存根目錄。
- 對話 CSV 匯出會處理試算表會當成公式執行的儲存格。
- Widget 設定會驗證：頭像網址必須是 http(s)、顏色必須是十六進位、允許的來源只能是 `scheme://host[:port]`，不接受萬用字元。
- 在查詢建構時強制租戶隔離，而不是靠慣例

---

## 可觀測性

**檢索軌跡。** 每則回答都會保存改寫後的查詢、各後端的命中與排名和分數、融合與加權後的分數、對照門檻的最終
信心、Agent 是否作答，以及各階段耗時（改寫、嵌入、搜尋、融合、重排序、載入、生成）。儀表板會以
軌跡檢視器呈現，所以「它為什麼這樣回答」會有具體的答案。

**數據分析。** 對話與訊息量、每日已回答與婉拒、信心分布與專案門檻的對照、對話來源、以讚與倒讚計算的滿意度、
過期文件數與 Token 用量，每個專案可選擇時間區間，並與上一期比較。

**知識缺口。** 被婉拒的問題會正規化、去重並計數。高頻缺口排在最前面，可以由模型草擬回答給人審核，核准後
直接寫回知識庫。

**Webhook。** 訂閱 `document.indexed`、`knowledge_gap.created` 等事件來驅動你自己的自動化。傳送會簽章、
以退避策略重試，並記錄回應碼。

---

## 部署

API 無狀態且可水平擴充；狀態存在 Postgres、搜尋索引、物件儲存與 Redis 中。

接近正式環境的設定：

```bash
ENVIRONMENT=production
DATABASE_URL=postgresql+asyncpg://user:pass@host/embaid
SEARCH_BACKEND=postgres           # pgvector + tsvector
QUEUE_ENABLED=true                # 另外執行 worker
REDIS_URL=redis://host:6379
STORAGE_ENDPOINT_URL=https://s3.example.com   # 也可以省略，上傳檔案改存在共用 volume
JWT_SECRET=<32 位元組以上的隨機值>
CORS_ORIGINS=https://console.example.com
```

至少在 API 旁邊執行一個 worker，讓匯入工作不會和請求處理搶資源：

```bash
uv run arq src.tasks.worker.WorkerSettings
```

`docker/docker-compose.yml` 會啟動整個堆疊（API、worker、儀表板、含 pgvector 的 Postgres 與 Redis），適合作為
單機部署的起點。記得備份 `postgres_data` 和 `app_data` 這兩個 volume，所有資料都在裡面。

官網是純靜態網站，可以直接部署到 Vercel 等靜態主機：以 `LANDING_DASHBOARD_URL` 建置後，把
`apps/landing/dist` 發佈出去即可。

---

## 測試

從 repository 根目錄執行：

```bash
pnpm -r build
node apps/landing/build.mjs
pnpm -r lint
pnpm -r typecheck
pnpm -r test
```

從 `apps/api` 執行：

```bash
uv run --frozen ruff check .
uv run --frozen pytest -q
```

後端測試會隔離開發者 `.env` 與匯出的供應商設定；單元測試使用模型假物件及記憶體中的應用資料庫。
PostgreSQL 整合測試需要透過 `TEST_DATABASE_URL` 指定可清除測試資料的獨立資料庫，可選後端也需要對應 extras。
CI 會啟動 PostgreSQL 並安裝 Qdrant、Bedrock extras。執行條件與跳過項目的回報方式見
[CONTRIBUTING.md](CONTRIBUTING.md#checks-before-review)。真實模型品質評估與部署檢查是另外的工作。

---

## 參與貢獻

開始前請閱讀 [CONTRIBUTING.md](CONTRIBUTING.md)。透過 Issue 協調工作，從更新後的 `main` 建立聚焦分支，
並提早開 Draft PR。Commit 使用英文 Conventional Commits；PR 標題與說明使用英文，並採用參考 Apache Spark 的 PR 範本。
審查與合併責任見 [MAINTAINERS.md](MAINTAINERS.md)，參與討論請遵守[行為準則](CODE_OF_CONDUCT.md)。

---

## 授權

MIT，詳見 [LICENSE](LICENSE)。
