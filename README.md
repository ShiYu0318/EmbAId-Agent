<div align="center">

<img src=".github/assets/brand/logo-rounded.png" alt="EmbAId Agent logo" width="112" />

# EmbAId Agent

**Embed an AI agent into any website with one `<script>` tag. It answers from your own content, shows where each answer came from, and declines when the evidence is not there.**

Self-hosted, multilingual, and inspectable end to end: crawl a site or upload documents, test and style
the agent, paste one snippet, then watch every question, retrieval trace and unanswered gap from a
dashboard you run yourself.

**English** · [繁體中文](README.zh-TW.md)

[![CI](https://github.com/ShiYu0318/EmbAId-Agent/actions/workflows/ci.yml/badge.svg)](https://github.com/ShiYu0318/EmbAId-Agent/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-black.svg)](LICENSE)
[![Python](https://img.shields.io/badge/Python-3.13-black.svg)](https://www.python.org/)
[![Node](https://img.shields.io/badge/Node-20%2B-black.svg)](https://nodejs.org/)
[![TypeScript](https://img.shields.io/badge/TypeScript-5-black.svg)](https://www.typescriptlang.org/)

[Live site](https://embaid-agent.vercel.app) · [Quick start](#getting-started) · [Product tour](#product-tour) · [How it works](#architecture)

New to the codebase? Read [CONTRIBUTING.md](CONTRIBUTING.md) for setup checks, module boundaries,
commit conventions and the PR workflow, [MAINTAINERS.md](MAINTAINERS.md) for review
responsibilities, [SECURITY.md](SECURITY.md) for private vulnerability reports, and
[GLOSSARY.md](GLOSSARY.md) for the project's vocabulary.

</div>

<p align="center">
  <img src=".github/assets/screenshots/demo-en.gif" alt="The EmbAId Agent website streams a cited answer, shows retrieval steps, and declines an unsupported question." width="880" />
</p>

<p align="center"><sub>Recorded on a local build of the EmbAId Agent website with a live API and Ollama.</sub></p>

---

## Table of contents

**Understand it**

- [At a glance](#at-a-glance)
- [Screenshots](#screenshots)
- [Product tour](#product-tour)
  - [What visitors see](#what-visitors-see)
  - [What site owners run](#what-site-owners-run)
  - [What developers connect](#what-developers-connect)
- [Design principles](#design-principles)

**How it works**

- [Architecture](#architecture)
- [The agent loop](#the-agent-loop)
- [How answering works](#how-answering-works)
- [The RAG pipeline in detail](#the-rag-pipeline-in-detail)
- [How ingestion works](#how-ingestion-works)
- [The knowledge-gap loop](#the-knowledge-gap-loop)
- [Guest mode](#guest-mode)
- [Evaluation and research](#evaluation-and-research)
- [Roadmap](#roadmap)

**Run it**

- [Getting started](#getting-started)
  - [Guided local launch](#guided-local-launch)
- [Your first agent](#your-first-agent)
- [Configuration](#configuration)
- [Troubleshooting](#troubleshooting)

**Connect it**

- [Embedding the widget](#embedding-the-widget)
- [Chrome extension](#chrome-extension)
- [Using the SDK](#using-the-sdk)
- [MCP and WebMCP](#mcp-and-webmcp)

**Reference**

- [API reference](#api-reference)
- [Streamed events](#streamed-events)
- [Error codes](#error-codes)
- [Data model](#data-model)
- [Security model](#security-model)
- [Observability](#observability)
- [Deployment](#deployment)

**The project**

- [Tech stack](#tech-stack)
- [Project structure](#project-structure)
- [Testing](#testing)
- [Contributing](#contributing)
- [License](#license)

---

## At a glance

EmbAId Agent turns the content you already have (a website, PDFs, Word files, Markdown, Notion,
Google Docs) into an assistant that lives on your site. A visitor asks a question; the agent rewrites
it against the conversation, searches your content with dense and keyword retrieval at the same time,
fuses and reranks the candidates, and only answers when the best evidence clears a confidence
threshold. The answer streams token by token with numbered citations. When the evidence is too weak,
the agent says so in the visitor's language and the question lands in a queue where you can draft,
review and publish the missing answer.

| You are | You get |
| --- | --- |
| **A visitor** on a site that embeds EmbAId | An assistant that shows its steps, cites the pages it used, offers follow-up questions and admits when it does not know. With the Chrome extension, the same assistant on any public site, without an account. |
| **A site owner** | A three-step Quick setup, a knowledge base you can inspect down to each chunk, a live customization studio, install verification, conversations, retrieval traces, analytics and a knowledge-gap queue that turns refusals into new content. |
| **A developer** | One HTTP API with Server-Sent Events, typed TypeScript and Python SDKs, signed webhooks, an MCP server for local agents, WebMCP in the widget, and every stage of retrieval behind a swappable interface. |
| **A researcher** | A bounded, fully traced RAG pipeline with reproducible evaluation tools: BEIR ablations, crawler comparisons, a bilingual campus test set, HyDE, graph reranking and evidence-criticism experiments. |

**What ships in this repository**

| Surface | What it is |
| --- | --- |
| [API](apps/api) | FastAPI service: auth and tenancy, ingestion jobs, hybrid retrieval, answer generation, analytics, webhooks, guest mode. The only writer of durable state. |
| [Dashboard](apps/dashboard) | Next.js console for site owners: Quick setup, knowledge base, studio, embed, conversations, traces, gaps, analytics, settings. Chinese and English, light and dark. |
| [Widget](apps/widget) | The embedded assistant: Shadow DOM, zero runtime dependencies, live reasoning steps, citations, follow-ups, feedback, WebMCP. |
| [Chrome extension](apps/extension) | Guest answers on any website from the open page and up to 20 crawled pages of the same site. |
| [SDK](packages/sdk-js) | `@embaid/sdk-js`, a typed client for chat streaming and management calls. |
| [Python SDK](packages/sdk-python) | `embaid`, the same for Python, with a synchronous and an asyncio client. |
| [MCP server](tools/embaid_mcp) | Lets a trusted local MCP host inspect a project and, with approval, add notes or start crawls. |
| [Environment Doctor, Bootstrap, Setup Wizard, and Interactive Launcher](tools/setup_cli) | Doctor checks macOS Apple Silicon, Windows 10/11 x64, and supported Linux deployments. Bootstrap and the Wizard support macOS Apple Silicon, native Debian 12/13 or Ubuntu 22.04/24.04 LTS (64-bit x86_64, non-WSL), and native Windows 10/11 x64. The Launcher supports only the documented macOS Apple Silicon local profile. |
| [Evaluation tools](tools) | Reproducible retrieval, crawler, chunking, prompt-compression and answer-quality experiments. |
| [Landing page](apps/landing) | The static marketing site with a WebGL hero and the real widget as a live demo. |

**Runs with no external services.** The default configuration uses SQLite, FAISS and an in-process
job runner, so a full instance starts with one command and no Docker. With Ollama it also runs with
no cloud model at all.

---

## Screenshots

| | |
| --- | --- |
| ![Landing page hero](.github/assets/screenshots/landing-hero-en.webp) | ![Landing page introduction](.github/assets/screenshots/landing-intro-en.webp) |
| ![Dashboard overview](.github/assets/screenshots/dashboard-overview-en.webp) | ![Dashboard test assistant](.github/assets/screenshots/dashboard-playground-en.webp) |
| ![Knowledge base](.github/assets/screenshots/dashboard-knowledge-en.webp) | ![Customization studio](.github/assets/screenshots/dashboard-studio-en.webp) |
| ![Conversation history](.github/assets/screenshots/dashboard-conversations-en.webp) | ![Usage analytics](.github/assets/screenshots/dashboard-analytics-en.webp) |

---

## Product tour

| | |
| --- | --- |
| ![Cited answer on the EmbAId Agent website](.github/assets/screenshots/widget-answer-en.webp) | ![The assistant declines a question the documentation does not cover](.github/assets/screenshots/widget-refusal-en.webp) |

### What visitors see

**The embedded assistant.** One script tag adds a launcher to the page. The panel renders inside a
Shadow DOM, so the host site's CSS cannot reach it and its CSS cannot leak out.

- **Live reasoning steps.** Each stage the server runs (understand, search, rerank, compose or
  abstain) appears as a step with a spinner that ticks to a check mark, then folds into "thought for
  2.4 s" once the answer starts. The steps are server events, not a canned animation.
- **Streamed, cited answers.** Tokens are paced with short pauses at punctuation for a natural
  reading rhythm. Markdown renders inline; numbered citations open the source page.
- **Honest refusals.** Below the confidence threshold the agent says the documents do not cover the
  question, in the visitor's language, and logs the gap for the site owner. Attempts to override its
  instructions are declined too, but are kept out of the queue so they never become content to write.
- **A person when it matters.** If the owner turns the contact form on, a visitor whose question was
  declined can leave a way to be reached, next to the owner's privacy notice. It is off by default.
- **Starter and follow-up questions.** Starter questions are generated from the crawled content, in
  the project's language, and each one is checked to be answerable before it is offered. After an answer, up to two follow-ups
  suggest where to go next.
- **Visitors stay in control.** An answer can be stopped while it is written; what has arrived stays,
  for the visitor and in the transcript. One button starts a new conversation. A conversation ends
  with the browser tab, or, if the owner chooses, follows the visitor across tabs and visits until a
  day after the last message.
- **Presence and feedback.** Online, thinking and typing states, a read receipt, thumbs up and down
  on every answer (a thumbs down can say why), and a retry action when the network drops.
- **Language.** Replies follow the language of the latest question (Chinese, English and Japanese are
  recognized), falling back to the conversation or project locale.

**The Chrome extension.** On a site that already embeds EmbAId, the toolbar icon shows a ✓ badge and
opens that site's own assistant. Everywhere else it opens the same widget in [guest mode](#guest-mode):
it answers from the page you are reading at once, while your browser reads up to 20 more public pages
of the site in the background. Nothing is stored in a project, and the private index is deleted after
an hour without use.

### What site owners run

The dashboard is organized the way the work happens: set up, check the answers, then keep improving.

| Area | What you do there |
| --- | --- |
| **Quick setup** | Three steps, each ticked off from real project state: *Add content* (a website address or files), *Try it and style it* (persona, colour, one test question), *Go live* (copy the snippet). Steps can be done in any order, and finishing all three plays a short celebration. |
| **Projects** | One card per project with its model, conversation count and refusal rate. Templates (support, sales, technical docs, internal knowledge) seed the prompt, greeting and starter questions. |
| **Overview** | Suggested next steps computed from gaps, pending drafts, refusal rate, stale documents and key safety; KPIs with sparkline trends. |
| **Knowledge base** | Sources grouped as folders with their crawled pages. Status, type, chunk count and estimated tokens per document; open one to read the extracted text and chunks. Enable or disable a document for retrieval, set the days it is valid, tag it, rename it, re-index a source, or delete with confirmation. |
| **Customization studio** | Name, avatar, greeting, persona, colours, launcher, layout, starter questions, how long conversations are kept and the contact form, with the real widget as the live preview. Starter questions generated from your site are offered one click away. |
| **Embed** | Publishable keys, the websites allowed to use each key, the snippet, and install verification that turns green when the first conversation arrives from a real website. |
| **Conversations** | Every transcript with its channel (widget, dashboard, API), answers, confidence and feedback; export to CSV, or delete one, or all of a visitor's. |
| **Retrieval trace** | For any answer: the rewritten query, hits from each backend with ranks and scores, fusion and trust weighting, rerank scores, the passages used (named by page title with an excerpt), confidence against the threshold, models and per-stage timings. |
| **Contact requests** | Visitors who asked for a person after a declined answer: the question, how to reach them and the conversation. Mark each one handled, or delete it with its contact details. Turn the form on in the customization studio. |
| **Knowledge gaps** | Unanswered questions ranked by how often they were asked. Draft an answer from the relevant passages, fill in anything marked *[To fill in]*, approve it, and it is indexed straight back into the knowledge base. See [the knowledge-gap loop](#the-knowledge-gap-loop). |
| **Quality tests** | Up to 50 questions that must keep working, each with its expected outcome (answered or declined) and, if you like, the document it has to cite. Run them after changing the model, a setting or the content: what got worse comes first, with both answers and the settings that differ. |
| **Analytics** | Conversations and messages, answered versus declined per day, the confidence distribution against your threshold, channels, satisfaction, token usage and stale documents, over 7, 30 or 90 days with period-over-period deltas and a data-table view for every chart. |
| **Settings** | Per-project name, language, chat and embedding models, answer behaviour, retrieval tuning, how long conversations are kept, a monthly token limit and webhooks; account profile, password, organization, theme and language; a danger zone that asks for the project name before deleting. |

Across the console: a ⌘K command palette for pages, actions and projects (searchable in Chinese and
English), light and dark themes, a collapsible sidebar, and every control named for screen readers.

### What developers connect

| Integration | Use it to |
| --- | --- |
| [Widget snippet](#embedding-the-widget) | Put the assistant on any page you control. |
| [REST and SSE API](#api-reference) | Ask questions from your own backend or app and stream the answer events. |
| [TypeScript SDK](#using-the-sdk) | Do the same with typed events, plus every management call behind a secret key. |
| [Webhooks](#observability) | React to `document.indexed`, `knowledge_gap.created` and other events with HMAC-signed deliveries. |
| [MCP server](#mcp-and-webmcp) | Let a local agent read a project's documents and, with approval, add notes or crawl a site. |
| [WebMCP](#mcp-and-webmcp) | Let a browser agent open the widget and stage an editable question for the visitor to send. |

---

## Design principles

| Principle | What it means in practice |
| --- | --- |
| **Declining beats guessing** | A per-project confidence gate decides whether the evidence is strong enough. Below it, no answer is generated; the visitor hears that the documents do not cover the question and the gap is logged. |
| **Answers you can trace** | Every answer is assembled from retrieved passages and stores a `RetrievalTrace`: rewritten query, per-backend hits, fusion and trust scores, rerank scores, confidence and per-stage timings. |
| **Reasoning you can watch** | The stages the server runs are streamed to the visitor before the first token, and the operator sees the same stages in the trace. |
| **Your data, your infrastructure** | Documents, vectors and conversations live in stores you run. Nothing leaves your deployment except calls to the model provider you choose, and that can be a local Ollama. |
| **Swappable everything** | Search backend, chat model, embedding model and reranker sit behind narrow interfaces. Moving from SQLite+FAISS to Postgres+pgvector or Qdrant is one setting. |
| **Not all content is equal** | Chunks carry a trust score and documents a verification date. Stale and low-trust passages are down-weighted at retrieval time, and a document outside its validity period is not used at all. |
| **Customizable end to end** | Name, avatar, greeting, persona, colours, starter questions, system prompt, models and thresholds are per project and editable without a redeploy. |
| **Multi-tenant from day one** | Organizations, projects, scoped keys, per-key origin allowlists and rate limits are part of the core data model. |
| **The widget is a guest** | Shadow DOM, zero runtime dependencies: it cannot leak styles into the host page or inherit them. |
| **Explain failures** | Errors carry a stable `code`: a refused address, a wrong password, a model provider that rejected its key or timed out. Clients show what to do next instead of a generic failure. |

---
## Architecture

Every client talks to one API. The API is stateless; durable state lives in the relational store,
the search index and object storage, so it scales horizontally.

```mermaid
flowchart TB
    subgraph clients["Clients"]
        widget["Embedded widget<br/>Shadow DOM, vanilla TS"]
        ext["Chrome extension<br/>guest mode"]
        dash["Dashboard<br/>Next.js 16 + React 19"]
        sdk["SDK, HTTP, webhooks"]
        mcp["MCP server<br/>local agents"]
    end

    subgraph api["FastAPI service"]
        mw["Middleware<br/>CORS · security headers · rate limits"]
        auth["Auth<br/>JWT sessions · API keys · guest device tokens"]
        routers["Routers<br/>projects · content · chat · guest · insights"]
        rag["Agent loop over the RAG pipeline<br/>understand → retrieve → fuse → rerank → gate → compose"]
        jobs["Ingestion jobs<br/>fetch → extract → chunk → contextualize → embed → store"]
        guestidx["Guest index<br/>in memory, per device and site"]
    end

    subgraph stores["State"]
        rdb[("Relational store<br/>SQLite or Postgres")]
        idx[("Search index<br/>FAISS+FTS5 · sqlite-vec · pgvector · Qdrant")]
        obj[("Object storage<br/>filesystem or S3-compatible")]
        queue[("Job queue<br/>Redis via arq, or inline")]
    end

    subgraph providers["Model providers"]
        chat["Chat<br/>Anthropic · OpenAI · Ollama · Gemini · Mistral ·<br/>OpenAI-compatible · Azure · Bedrock · Vertex"]
        embed["Embeddings<br/>OpenAI · Ollama · Gemini · cloud"]
        rerank["Reranker<br/>local cross-encoder · Cohere · Jina · Voyage"]
    end

    widget -->|"publishable key"| mw
    ext -->|"device token"| mw
    sdk -->|"secret or publishable key"| mw
    dash -->|"JWT"| mw
    mcp -->|"user access token"| mw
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

| Component | Responsibility |
| --- | --- |
| **API** (`apps/api`) | The only writer of durable state. Owns auth, tenancy, ingestion, retrieval, answering, analytics, webhooks and guest mode. Serves the built widget at `/widget.js`. |
| **Dashboard** (`apps/dashboard`) | The site owner's console. Talks to the API with a JWT. |
| **Widget** (`apps/widget`) | The embedded assistant. Reads its configuration from the API at boot with a publishable key, so appearance changes need no redeploy. |
| **Chrome extension** (`apps/extension`) | Opens a site's own EmbAId assistant, or the widget in guest mode on any other site. |
| **SDK** (`packages/sdk-js`) | Typed client for the chat and management surfaces. |
| **Python SDK** (`packages/sdk-python`) | The same surfaces from Python; its tests compare every call with the API's own schema. |
| **MCP server** (`tools/embaid_mcp`) | A stdio bridge that exposes project tools to a local MCP host. |
| **Landing** (`apps/landing`) | Static marketing site with the real widget as a live demo. |

---

## The agent loop

![Retrieval trace for a question about local models](.github/assets/screenshots/dashboard-trace-en.webp)

Answering is not a single model call. The API runs a bounded agent loop over the retrieval pipeline
and reports each stage on the same SSE stream that later carries the answer:

```mermaid
sequenceDiagram
    autonumber
    participant V as Visitor (widget)
    participant A as EmbAId Agent API
    participant S as Search index
    participant M as Chat model
    V->>A: POST /v1/chat  "Can I return it to my credit card?"
    A-->>V: status: understand
    A->>M: rewrite the question against recent turns
    A-->>V: status: search  (query = "refund method credit card")
    A->>S: dense kNN  ∥  BM25
    A-->>V: status: rerank  (candidates = 18)
    A->>A: RRF fusion · trust and freshness weighting · cross-encoder
    alt evidence clears the confidence threshold
        A-->>V: status: compose  (sources = 2, confidence = 0.91)
        A->>M: grounded prompt with numbered passages
        M-->>A: tokens
        A-->>V: token … token
        A-->>V: citations · follow-ups · trace · done(answered = true)
    else evidence is too weak
        A-->>V: status: abstain  (confidence 0.21, below threshold 0.35)
        A-->>V: honest refusal · done(answered = false)
        A->>A: log a knowledge gap
    end
```

| Stage | Emitted when | Detail fields |
| --- | --- | --- |
| `understand` | The agent starts working on the question | — |
| `direct` | Routing is on and the message is small talk; the agent replies without retrieval | `intent` |
| `search` | The rewritten query goes to hybrid retrieval | `query`, `round` (retry rounds only) |
| `rerank` | Fused candidates are being reordered | `candidates`, `round` (retry rounds only) |
| `retry` | Adaptive retrieval is on, the evidence is below the threshold and a round is left | `round`, `confidence`\*, `threshold` |
| `compose` | Evidence cleared the gate; the answer is being written | `sources`, `confidence`\* |
| `abstain` | Evidence did not clear the gate | `confidence`\*, `threshold` |

\* `null` when the chat model judged the evidence, because its yes or no is not a score, and when the
search found no passage to score.

The widget turns these events into its live reasoning panel, and the dashboard's test bot shows the
same stages. Because they come from the server, what the visitor sees is exactly what the agent did.

**Routing small talk (opt-in).** With `QUERY_ROUTING_ENABLED=true`, greetings, thanks, goodbyes and
short reactions skip retrieval: `understand` is followed by `direct`, the model writes a one- or
two-sentence reply from the persona alone, no sources are attached, `done` reports
`confidence: null`, and nothing is logged as a gap. Phrase rules in English, Chinese and Japanese
decide for free; a short message the rules do not recognize gets one small model check
(`QUERY_ROUTING_MODEL_CHECK`). Anything uncertain (longer messages, questions, digits or links,
replies to a clarifying question, model errors) retrieves as usual. The trace records the decision in
`route` and `route_method`.

**Adaptive retrieval (opt-in).** With `ADAPTIVE_RETRIEVAL_ENABLED=true`, a question whose best passage
is below the threshold gets another round instead of an immediate refusal. The chat model writes one
different search query (or `NONE` when no query would help), the agent retrieves again, pools the new
candidates with the earlier ones and scores the pool against both the visitor's question and the new
query. A passage may count with its score for the reformulated query only while it still scores at
least half the threshold against the original question, so a query that drifts off-topic cannot carry
unrelated passages through the gate. Scores against the question are computed once and reused. The
code, not the model, decides whether another round runs: only while the evidence is below the
threshold and fewer than `MAX_RETRIEVAL_ROUNDS` rounds (default 2, at most 3) have run. Each extra
round streams `retry`, `search` and `rerank`, and the trace lists every round in `rounds`.

The loop is deliberately bounded: one rewrite, one retrieval round (or a capped few), one decision.
Open-ended tool use is on the [roadmap](#roadmap); the event protocol is already shaped for it, since
a client renders whatever stages arrive.

---

## How answering works

A single `POST /v1/chat` request runs this pipeline. Optional stages are toggled by configuration;
every stage is timed and recorded in the trace.

```mermaid
flowchart TD
    q["Incoming question<br/>+ conversation history"] --> rewrite["Query rewrite<br/>resolve pronouns and ellipsis<br/>against recent turns"]

    rewrite --> fan{{"Parallel retrieval"}}
    fan --> vec["Vector search<br/>embedding kNN"]
    fan --> lex["Lexical search<br/>BM25 with jieba + OpenCC"]

    vec --> fuse["Reciprocal rank fusion<br/>normalized so a top hit in<br/>every list scores 1.0"]
    lex --> fuse

    fuse --> weight["Trust and freshness weighting<br/>final = rrf × w"]
    weight --> rr["Cross-encoder rerank<br/>query grounded in the site's name"]
    rr --> topk["Top K, weak passages dropped"]

    topk --> gate{"max score ≥<br/>confidence_threshold?"}
    gate -->|"no"| refuse["Refuse in the visitor's language<br/>log a knowledge gap, unless the message<br/>tried to override the instructions<br/>answered = false"]
    gate -->|"yes"| prompt["Grounded prompt<br/>numbered passages + persona<br/>+ citation rules"]

    prompt --> stream["Stream tokens over SSE"]
    stream --> emit["Citations, follow-ups, trace, done"]
    emit --> store["Persist message, usage and trace"]
```

**Why fusion instead of vector-only.** Dense retrieval is strong on paraphrase and weak on exact
identifiers such as product codes, error strings and proper nouns; lexical search is the mirror image.
Reciprocal rank fusion combines them by rank rather than score, so the two backends need no comparable
scale. Dividing by `n_lists / (k + 1)` keeps the result readable: a passage ranked first in every list
scores exactly `1.0`. The result only says which passage is best: the best passage for an unrelated
question scores just as high, so fused scores never decide on their own whether to answer.

**Why weight before the gate.** A passage from a document nobody has verified in six months should not
clear the same bar as a freshly reviewed one, so trust weighting is applied before the gate reads the
score. The gate itself reads the reranker's score; see the
[known limitation](#6-cross-encoder-reranking).

**Why ground the rerank query.** Visitors ask "what is your phone number?" or 「貴校校長是誰？」 without
naming the site. A cross-encoder reading that question against a page titled "Contact – National
Central University" cannot tell that "your" means that university. When most page titles share a
site name, the rerank query appends it for questions about "you", "your", 「本校」 or 「貴校」. In an
end-to-end test on the National Central University site, this turned such questions from refusals
into confident, cited answers.

---

## The RAG pipeline in detail

### 1. Ingestion and chunking

| Step | What happens | Notes |
| --- | --- | --- |
| Loading | PDF, DOCX, PPTX, XLSX, EPUB, Markdown and text are parsed (slides, sheets and chapters become sections, every table row keeps its column names, and speaker notes, hidden slides and hidden sheets are left out); web pages are reduced to their readable content; text is decoded as UTF-8, Big5 or GB18030 | 25 MB per file |
| Chunking | `CHUNK_STRATEGY=auto` splits documents with recognized Markdown headings by section, keeping the section path as context; other text is split recursively on the largest natural boundary that fits (headings, paragraphs, lines, CJK and Latin sentence punctuation, then words) | 800 characters with 120 overlap |
| Contextual retrieval | The chat model writes one sentence that locates each chunk in its document, from the document's opening and the text around the chunk; that sentence is embedded with the chunk but never shown in citations | On by default, bounded concurrency |
| Embedding | Chunks are embedded in batches | — |
| Indexing | Vectors go to FAISS (inner product over normalized vectors), sqlite-vec, pgvector or Qdrant; text goes to SQLite FTS5 (BM25), Postgres `tsvector` or Qdrant's keyword index | — |

The overlap means a fact that straddles a boundary is fully present in at least one chunk. Mixed
Chinese and English is handled explicitly: CJK punctuation (`。！？；`) is a sentence boundary, and
lexical search tokenizes Chinese with jieba and normalizes simplified and traditional variants with
OpenCC, so 「退貨」 and 「退货」 match.

### 2. Query understanding

When a question refers to an earlier turn ("what about the card?"), the agent rewrites it into a
standalone query using recent history. Self-contained questions go straight to retrieval. The trace
records both the original question and the query used.

A request to summarise a whole document ("what is this document about?", 「總結《入學指南》」) resembles no
passage in particular. When it names one document, or the project has only one, it is answered from that
document's opening, its summary and conclusion sections and a spread of the rest, without a search. Quotes
around the title are optional when it is written in full. "This document" in a project with several is
answered by asking which one, with up to four titles to tap, and is not recorded as a knowledge gap.

### 3. Hybrid retrieval

Dense and lexical retrieval run **in parallel**, each returning up to `RETRIEVAL_CANDIDATES` hits
(default 30). Lexical retrieval starts while the query is still being embedded.

- **Dense retrieval** finds passages that mean the same thing in different words ("refund window" ↔
  "return period").
- **Lexical retrieval (BM25)** finds exact tokens dense models blur: product codes, error strings,
  clause numbers, names.

### 4. Reciprocal rank fusion

```
rrf(d) = Σ over lists  1 / (k + rank(d))      k = 60
normalized = rrf(d) / (n_lists / (k + 1))
```

### 5. Trust and freshness weighting

```
w = base + (1 − base) · trust_score       (chunk-level, 0–1)
w = w · stale_penalty   if the document was not verified within staleness_days (default 180)
score = rrf_normalized · w
```

### 6. Cross-encoder reranking

The fused shortlist is re-scored by a cross-encoder that reads the query and each passage together
(`BAAI/bge-reranker-v2-m3` by default, or a hosted reranker from Cohere, Jina or Voyage). The raw
score is squashed to 0–1 and becomes the passage score; the top `RETRIEVAL_TOP_K` passages (default
6) move on, and with `RERANK_MIN_SCORE` above 0 weak passages are left out of the prompt and the
citations. If the reranker is not installed or fails, the fused order is kept and the trace shows no
rerank timing.

The shortlist then drops passages that nearly repeat a better-ranked one, such as one notice published on
two pages, so the next passage gets the slot. Copies that differ in a figure or a negation are both kept.

> **Known limitation.** When reranking runs, the cross-encoder score replaces the trust- and
> freshness-weighted score, so those multipliers shape the shortlist but not the final gate.
> Combining both deliberately is part of the [roadmap](#roadmap).

### 7. The confidence gate

```
confidence = max(score over the top-K passages)
answer   if confidence ≥ project.confidence_threshold     (default 0.35)
abstain  otherwise
```

The score comes from the reranker. When none is installed or it fails, the chat model is asked once
whether the passages hold the answer (`EVIDENCE_CHECK_ENABLED`, on by default) and a "no" abstains;
neither a yes nor a no is a score, so both report `confidence: null` and stay out of the average
confidence. A fixed cosine threshold is not used instead: on the campus set it could not tell unrelated questions apart with
`nomic-embed-text` (see [`tools/evidence_eval`](tools/evidence_eval/README.md)). The trace records what
decided in `evidence_check`, and `/v1/system/status` reports what this server can use. If neither is
available, only the fused order is left and off-topic questions are answered.

Abstaining is a first-class outcome: the agent streams `abstain`, replies in the visitor's language
that the documents do not cover the question, marks the message `answered = false`, and records a
normalized, deduplicated knowledge gap with an occurrence counter.

### 8. Grounded generation

The prompt carries the persona and system prompt, the numbered passages and an instruction to answer
only from them and to name the passage behind every fact. While the answer streams, those ids become
citation numbers in order of first use, ids that lead nowhere are dropped, and the source list keeps
only the cited passages, so `[2]` in the text is the second source. Small models often write a right fact
with the wrong id, so each id is first compared with its sentence: when the passage it names lacks the
sentence's figures and words and one other passage clearly has them, that passage is cited instead
([how well this works](tools/citation_eval/README.md)). If the model names no passage, every
passage it was given is listed. `INLINE_CITATIONS_ENABLED=false` removes the numbers and always lists
them all.

Citations resolve to document titles, URLs and, for PDFs, page numbers (documents indexed before pages
were recorded show them after a re-index). When a cited sentence contains a figure that none of its
sources has, the conversation page in the dashboard flags it for review; visitors are not shown this
([how it was chosen](tools/support_eval/README.md)).

Repeated source metadata is replaced by short references (`CONTEXT_COMPRESSION_ENABLED`, on by default)
to save tokens. Tokens stream over SSE; up to two follow-up questions are suggested. The message, its
token usage across every model call and its trace are then stored.

---

## How ingestion works

Ingestion is asynchronous: API calls return as soon as work is queued, and the dashboard follows each
source through its steps, so a large crawl never blocks a request.

```mermaid
flowchart LR
    subgraph sources["Sources"]
        up["File upload<br/>PDF · DOCX · PPTX · XLSX<br/>EPUB · Markdown · text"]
        crawl["Website crawl<br/>same-origin BFS"]
        sm["Sitemap"]
        conn["Notion · Google Docs"]
    end

    subgraph expand["Discovery and extraction"]
        robots["robots.txt · redirect checks<br/>rate-limited fetch"]
        readable["Readable content<br/>menus repeated across pages removed<br/>footer contacts kept"]
        play["Playwright fallback<br/>when static HTML is thin"]
        scr["Scrapling selectors<br/>per host, optional"]
    end

    subgraph process["Processing"]
        parse["Parse and decode<br/>utf-8 · big5 · gb18030"]
        ocr["OCR for scanned PDFs<br/><i>optional</i>"]
        chunkit["Section-aware or<br/>recursive chunking"]
        ctx["Contextual sentence<br/>per chunk"]
        emb["Embed in batches"]
    end

    subgraph out["Persist"]
        docrow["Document row<br/>digest · tokens · status"]
        chunks["Chunk rows<br/>+ trust score"]
        index[("Vector + lexical index")]
        hook["webhook: document.indexed"]
    end

    up --> parse
    crawl --> robots --> readable --> parse
    sm --> readable
    conn --> parse
    readable -.->|"thin page"| play -.-> parse
    robots -.->|"configured host"| scr -.-> parse
    parse -.-> ocr -.-> chunkit
    parse --> chunkit --> ctx --> emb
    emb --> docrow --> chunks --> index --> hook
```

**Crawling.** The crawler stays on the origin it was given, honors `robots.txt`, checks every
redirect hop against the address policy, delays between requests and stops at a page budget (25 by
default, adjustable per source). Sitemaps, including nested ones, seed the queue. Pages whose static
HTML yields too little text fall back to a headless render when the `crawl` extra is installed. For
hosts listed in `CRAWL_CONTENT_SELECTORS`, the `scrapling` extra extracts only the content you point
it at.

**Readable content, not chrome.** Navigation, headers, footers and asides are removed, but contact
details in footers built from plain `div`s are kept. CMS menus, breadcrumbs and dropdowns that sit
inside the main content are recognized by their class names and link density; a block is dropped only
when it repeats across pages, so a list that appears on one page (such as a faculty's departments)
survives.

**Scheduled reading.** A source can be read again daily or weekly. Unchanged pages are not embedded again,
and a site that is down is tried again at the next interval. The API process checks for due sources every
minute, with or without a worker.

**Progress you can follow.** Each source reports its current step (fetch, parse, OCR, embed, store)
and, on failure, which step failed and why. A lease token gives each document a single worker, and
timed-out jobs are recovered. Pages that disappear from the site are pruned only after discovery and
indexing finished completely, so a partial crawl never deletes good content.

**Deletion cascades.** Removing a source removes the documents it produced and their vectors, so a
crawl can be undone in one action.

---

## The knowledge-gap loop

![Unanswered questions ready for review in Knowledge gaps](.github/assets/screenshots/dashboard-gaps-en.webp)

A refusal is the start of a fix, not a dead end.

```mermaid
flowchart LR
    ask["Visitor asks"] --> gate{"Evidence clears<br/>the threshold?"}
    gate -->|"yes"| answer["Cited answer"]
    gate -->|"no"| gap["Knowledge gap<br/>normalized, counted"]
    gap --> draft["Draft an answer<br/>from relevant passages only"]
    draft --> fill["Owner fills every<br/>[To fill in] blank"]
    fill --> approve["Approve"]
    approve --> kb["Indexed into the<br/>knowledge base"]
    kb --> ask
```

1. **Collect.** Questions below the threshold are normalized and deduplicated with an occurrence
   counter, so the queue is ranked by real demand. Attempts to override the agent's instructions are
   declined but never queued.
2. **Draft.** The chat model drafts an answer in the project's language using only passages the
   reranker considers relevant to the question. With no relevant passage, the draft is a template with
   blanks instead of a guess, and no model call is made. Facts the passages do not state are marked
   *[To fill in]* (「【待補充】」 in Chinese).
3. **Approve.** Approval is refused while any blank remains, and a gap that has already been resolved
   cannot be drafted or published again. The approved answer becomes a document and is indexed
   immediately, so the next visitor gets a cited answer.
4. **Check again.** When content changes, the most asked open questions (`GAP_RECHECK_LIMIT`, 20 by
   default) go through retrieval and the evidence gate once more, without a visitor. One that can be
   answered now is marked, and you decide whether that settles it.
5. **Dismiss** a gap that should not be answered; it leaves the queue.

---

## Guest mode

![The Chrome extension answering a question about the EmbAId Agent website](.github/assets/screenshots/extension-guest-en.webp)

Guest mode powers the Chrome extension on sites that do not embed EmbAId. It answers from what the
visitor is reading and keeps nothing.

- **Anonymous device token.** On first use the extension asks `POST /v1/guest/device` for a signed
  token. No account, no personal data; new tokens are limited per address per day.
- **The open page first.** `POST /v1/guest/chat` receives the question with the readable text of the
  current page and answers from its best passages immediately.
- **The rest of the site, from the visitor's browser.** In the background the extension reads up to
  20 more pages of the same site, one per second, obeying `robots.txt`, `noindex` and `nofollow` and
  sending no cookies, and uploads their text with `PUT /v1/guest/pages`.
- **Private and temporary.** The text lives in an in-memory index for that device and site only. It
  is never written to a project, a conversation or the database, and it is deleted after an hour
  without use (`GUEST_INDEX_IDLE_SECONDS`) or on request with `DELETE /v1/guest/pages`.
- **Bounded.** 30 questions per device per hour and 200 per address per day by default. Guest answers
  use `GUEST_CHAT_PROVIDER` and `GUEST_CHAT_MODEL`, falling back to the server defaults, and
  `GUEST_ENABLED=false` turns the whole mode off.
- **Failures explained.** When the model cannot answer, the stream's `error` event carries a
  [`code`](#error-codes) such as `model_timeout` or `provider_auth_failed`, and the extension tells
  the visitor what it means. Provider error messages, which can quote the page, never reach the
  response or the logs.

---

## Evaluation and research

Every retrieval choice in the default path was measured. The tools under [`tools/`](tools) keep their
per-question data and a command to rerun them.

| Experiment | What it measures | Finding |
| --- | --- | --- |
| [Retrieval ablations](tools/retrieval_eval/README.md) | Dense, lexical and RRF on the full BEIR SciFact and NFCorpus test sets and the campus set, with bootstrap intervals; backend comparisons | Hybrid RRF (k = 60) beats dense-only: nDCG@10 0.713 vs 0.703 on SciFact, 0.352 vs 0.347 on NFCorpus, and 0.842 vs 0.759 on the campus set. |
| [Evidence gate](tools/evidence_eval/README.md) | Whether a score or the chat model can tell answerable questions from unanswerable ones when no reranker is installed | Adopted the chat model check: Qwen3.5 4B accepted 19 of 20 answerable questions whose evidence was retrieved and none of 28 unanswerable or unrelated ones. The fused score accepted all 28. |
| [Campus test set](tools/ncu_eval/README.md) | 24 bilingual questions over National Central University pages with source labels, fact points and unanswerable negatives | Caught an extraction regression (nDCG@10 0.842 → 0.767) that led to the rule of dropping only menus repeated across pages. |
| [Crawler comparison](tools/crawler_comparison/README.md) | Scrapling, Crawlee and Crawl4AI on replayed campus pages | All three kept 28/28 labelled spans; Scrapling had the shortest cold batches and was chosen for per-host extraction. |
| [Chunking](tools/chunk_eval/README.md) | Section-aware versus recursive splitting | Section-aware splitting is used automatically for documents with headings. |
| [Context compression](tools/context_eval/README.md) | Prompt tokens saved by reversible source references | Enabled by default. |
| [HyDE](tools/hyde_eval/README.md) | Hypothetical-document query expansion | Not adopted: about 805 ms per question at the median and no overall gain. |
| [Graph reranking](tools/graph_eval/README.md) | Lexical and host-graph diffusion for two-source questions | Kept experimental; gains and losses roughly cancel. |
| [Evidence criticism](tools/critic_eval/README.md) | A local critic model checking answers against retrieved pages | Kept experimental; it missed some unsupported answers. |
| [Citation check](tools/support_eval/README.md) | Whether the figures in a cited sentence are in its source | Adopted: 0 of 18 correct statements flagged, 12 of 14 changed figures caught. Embedding similarity could not tell them apart. |
| [Source ids](tools/citation_eval/README.md) | Whether an id leads to the passage the fact came from | Adopted: right for 72 of 75 llama3 answers instead of 60, and 76 of 76 qwen3.5:4b answers instead of 75. No right id was changed to a wrong one. |
| [Provider adapters](tools/provider_eval/README.md) | Chat, embedding and reranking adapters | Guidance for choosing models separately for chat and embeddings. |
| [Campus demo](tools/ncu_demo/README.md) | A replay of source-checked answers and a refusal | A recorded walkthrough for presentations. |

Results are local measurements on fixed data. Plan a re-index when you change the embedding model or
the search backend.

---

## Roadmap

Shipped so far: bounded routing for small talk and adaptive retrieval with a code-enforced round cap.
In active research and **not yet shipped**:

- **Tool use.** The agent decides whether to search again, read a whole document, or ask the visitor a
  clarifying question, starting with read-only tools before anything that changes external state.
- **Multi-round reasoning.** Break a question into sub-questions and check its own draft before
  answering, with rounds, cost and time capped outside the model and every step in the trace.
- **Conflicting and outdated evidence.** Tell apart different versions, different audiences and real
  contradictions, then answer, retrieve more, or decline, without assuming the newest source wins.
- **Closing gaps automatically.** Re-check open gaps when new content is indexed, resolve the ones
  that are now answerable, and merge near-duplicate questions.
- **Knowledge sync and access levels.** Scheduled source sync with version history, and public-only
  retrieval for anonymous visitors.

---
## Getting started

Every path keeps documents, vectors and conversations on machines you control.

| Path | You need | Choose it when |
| --- | --- | --- |
| **Guided setup** | macOS Apple Silicon; native Debian 12/13 or Ubuntu 22.04/24.04 LTS (64-bit x86_64, non-WSL); native Windows 10/11 x64 | You want a platform-specific script to check the machine, install what is missing and write the configuration. |
| **A. Local with Ollama** | Python, Node, [Ollama](https://ollama.com) | You want it free, or your data must never leave the machine. |
| **B. Local with cloud models** | Python, Node, a model provider key | You want the best answer quality and are fine paying per use. |
| **C. Docker** | Docker with Compose | You want the production shape: Postgres, Redis and a separate worker. |

Paths A and B need no database server, no Redis and no Docker: SQLite, FAISS and an in-process job
runner are the defaults.

### Guided local launch

The Interactive Launcher is a guided option for **Path A**, not a fourth deployment architecture. It currently supports only **macOS Apple Silicon (`arm64`)** with a local Ollama deployment for chat and embeddings, SQLite, FAISS, inline jobs (`QUEUE_ENABLED=false`), and an interactive Terminal. It does not support Windows or Linux, cloud-model deployments, or Docker.

```bash
bash tools/setup_cli/launch.sh --lang en
bash tools/setup_cli/launch.sh --lang zh-TW
bash tools/setup_cli/launch.sh --lang en --no-browser
```

Use `--verbose` for additional diagnostics and `--help` to list Launcher options. Bootstrap prepares the shared CLI environment when needed and asks before required downloads or dependency synchronization. The Launcher checks readiness and asks before handing off to the Setup Wizard when required. The Wizard keeps its configuration preview and individual operation approvals; after setup, the Launcher revalidates the effective context and readiness before Runtime startup.

After **Runtime Ready**, the Dashboard opens by default and the Launcher stays in the foreground. Its interactive menu can check service status, restart services, or stop and exit. `--no-browser` disables automatic browser opening while keeping the manual menu action available. Cleanup applies to Launcher-owned services only: an eligible external Ollama may be reused after verification, but is never stopped or restarted; unknown processes are not killed by port or name. See the [Setup CLI guide](tools/setup_cli/README.md#phase-3-interactive-launcher) for lifecycle, authorization, troubleshooting, and acceptance details. The existing manual Path A/B and Docker workflows remain available.

### Guided setup

The [setup wizard](tools/setup_cli/README.md) bootstraps a pinned, checksum-verified `uv` and Python 3.13 when needed, installs dependencies, generates the configuration and can set up Ollama. `--dry-run` shows the plan without changing anything.

On macOS Apple Silicon and supported native Linux (Debian 12/13 or Ubuntu 22.04/24.04 LTS, 64-bit x86_64, excluding WSL):

```bash
bash tools/setup_cli/setup.sh --lang en --mode quick      # or --mode custom, --dry-run
```

On native Windows 10/11 x64, use Windows PowerShell 5.1+ or PowerShell 7+:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File tools\setup_cli\setup.ps1 --lang en --mode quick
# PowerShell 7+:
pwsh -NoProfile -File tools\setup_cli\setup.ps1 --lang en --mode quick
```

Windows setup uses the native PowerShell entry point; it does not require WSL and does not support Windows Server or Windows on ARM. The full guide documents architecture and platform limits.

The **Environment Doctor** is read-only and runs on macOS Apple Silicon, supported native Linux distributions, and Windows 10/11 x64. It runs 17 checks (tool versions, the API's virtual environment and dependencies, `apps/api/.env`, Ollama and more) and reports them in English or Chinese, as text or JSON:

```bash
uv run --project tools/setup_cli --no-sync python -B -m setup_cli.doctor --lang en
```

### Prerequisites for paths A to C

| Tool | Version | Install |
| --- | --- | --- |
| Python | 3.13 | `uv` downloads it on the first `uv sync` |
| [uv](https://github.com/astral-sh/uv) | latest | `curl -LsSf https://astral.sh/uv/install.sh \| sh` |
| Node.js | 20 or newer | [nodejs.org](https://nodejs.org) or `nvm install 20` |
| pnpm | 10 | `corepack enable` (the repository pins the version) |
| Ollama | latest | Path A only: [ollama.com/download](https://ollama.com/download) |
| Docker | with Compose v2 | Path C only |

### Paths A and B: run it locally

**1. Clone and install.**

```bash
git clone https://github.com/ShiYu0318/EmbAId-Agent.git
cd EmbAId-Agent
pnpm install                              # dashboard, widget and SDK
(cd apps/api && uv sync --extra dev)      # API and its dependencies
pnpm --filter @embaid/widget build        # the API serves this file as /widget.js
```

**2. Configure the API.** The API's own wizard generates `JWT_SECRET`, asks which models to use, fills
in the matching settings, asks for the keys it needs and tells you which Ollama models to pull:

```bash
cd apps/api
uv run python -m src.setup      # or --preset ollama | anthropic | openai | gemini | groq | openrouter | deepseek
```

To configure by hand, copy the template (`cp .env.example .env`). Every line is commented; only two
things are required:

- `JWT_SECRET`: the output of `openssl rand -hex 32`.
- The models. For **path A**, pull two models and point the defaults at Ollama:

  ```bash
  ollama pull qwen3.5:4b          # chat model
  ollama pull nomic-embed-text    # embedding model
  ```

  ```bash
  DEFAULT_CHAT_PROVIDER=ollama
  DEFAULT_CHAT_MODEL=qwen3.5:4b
  DEFAULT_EMBEDDING_PROVIDER=ollama
  DEFAULT_EMBEDDING_MODEL=nomic-embed-text
  EMBEDDING_DIMENSIONS=768
  ```

  For **path B**, keep the defaults (Anthropic `claude-sonnet-5-5` for chat, OpenAI
  `text-embedding-3-small` for embeddings) and fill in `ANTHROPIC_API_KEY` and `OPENAI_API_KEY`, or
  pick any [other provider](#models). Mixing works too, for example Ollama embeddings with a cloud
  chat model.

These are the defaults for **new** projects; a project keeps its models until you change them under
**Settings**.

**3. Start everything with one command** from the repository root:

```bash
pnpm dev
```

This starts the API and the dashboard in one terminal, prefixes each line with `[api]` or
`[dashboard]`, and stops both on Ctrl+C or when either exits. To run them separately:

```bash
cd apps/api && uv run uvicorn src.main:app --reload      # API on :8000
pnpm --filter @embaid/dashboard dev                      # dashboard on :3000, from the repository root
```

`http://localhost:8000/health` answers `{"status": "ok"}` and nothing else. Interactive API docs are
at `/docs` outside production. The dashboard's **Settings** shows which model providers are configured
and whether `EMBEDDING_DIMENSIONS` matches what the embedding model really returns.

Open `http://localhost:3000`, create an account and continue with [Your first agent](#your-first-agent).
To point the dashboard at another API, set `NEXT_PUBLIC_API_URL` in `apps/dashboard/.env.local`.

**Optional extras** for the API:

```bash
uv sync --extra dev --extra rerank        # local cross-encoder reranking (downloads a model on first use)
uv sync --extra dev --extra crawl         # headless-browser fallback for JavaScript-heavy sites
uv run playwright install chromium        #   once, after adding the crawl extra
uv sync --extra dev --extra scrapling     # per-host content selectors (CRAWL_CONTENT_SELECTORS)
uv sync --extra dev --extra ocr           # scanned PDF pages (set OCR_ENABLED=true)
uv sync --extra dev --extra ocr-local     # the same, read on this machine (and OCR_PROVIDER=local)
uv sync --extra dev --extra sqlite-vec    # the sqlite-vec search backend
uv sync --extra dev --extra qdrant        # the Qdrant search backend
```

### Path C: Docker

```bash
cp apps/api/.env.example apps/api/.env    # set JWT_SECRET and your models as in step 2
docker compose -f docker/docker-compose.yml up --build
```

This starts the API on `:8000`, the dashboard on `:3000`, a background worker, Postgres with pgvector
and Redis. Compose sets the storage itself: Postgres for data and search, Redis for jobs and rate
limits, and a shared volume for uploads. The API image builds and serves the widget.

- **Ollama:** containers reach an Ollama on your machine through `host.docker.internal`. To run it in
  Docker instead, add `--profile ollama`, set `OLLAMA_BASE_URL=http://ollama:11434`, and pull models
  with `docker compose -f docker/docker-compose.yml exec ollama ollama pull qwen3.5:4b`.
- **Qdrant instead of pgvector:**
  `SEARCH_BACKEND=qdrant UV_EXTRAS="--extra qdrant" docker compose -f docker/docker-compose.yml --profile qdrant up --build`.
- **Extras in the image:** `UV_EXTRAS="--extra bedrock --extra rerank" docker compose -f docker/docker-compose.yml up --build`.
- **Ports in use:** move them with `API_PORT`, `DASHBOARD_PORT`, `POSTGRES_PORT` or `REDIS_PORT`.
- **Network exposure:** Postgres, Redis, Qdrant and Ollama are published on `127.0.0.1` only. Only the
  API and the dashboard listen on every interface.
- **Not on localhost:** the dashboard is compiled with the API address baked in; build it with
  `PUBLIC_API_URL=https://api.example.com docker compose ... up --build`.
- **Upgrading an older install:** containers run as uid 10001. Hand a root-owned data volume over once
  with `docker compose -f docker/docker-compose.yml run --rm --user root api chown -R app:app /app/data`.

### Other workspaces

```bash
pnpm -r build                          # widget, SDK and dashboard
pnpm -r test                           # all JavaScript tests
open apps/widget/demo.html             # widget isolation demo (after building the widget)
cd apps/landing && pnpm serve          # the marketing site with the live widget, on :4180
```

For a public landing build without a hosted dashboard, hide sign-in and point sign-up at the setup
guide, or point both at your console:

```bash
LANDING_DASHBOARD_URL="" node apps/landing/build.mjs
LANDING_DASHBOARD_URL=https://app.example.com node apps/landing/build.mjs
```

---

## Your first agent

![Quick setup after indexing the EmbAId Agent documentation](.github/assets/screenshots/dashboard-setup-en.webp)

From an empty database to an agent answering on a website. A new project opens on **Quick setup**,
which ticks each step off from real project state.

1. **Create an account and a project.** Sign up at `http://localhost:3000` (or continue with Google
   when it is configured) and create a project. A persona template fills in the prompt, greeting and
   starter questions.
2. **Add content.** Paste a website address to crawl it, or drop in PDF, Word, Markdown or text files.
   The step shows the crawl's progress page by page and completes when the first documents are
   indexed. On **Knowledge base** you can open any document to check its extracted text and chunks,
   and disable anything that should not be public.
3. **Try it and style it.** Pick a persona and a colour; the real widget beside it updates at once.
   Ask one question to complete the step. Starter questions generated from your content, each checked
   to be answerable, are offered in the **Customization studio**.
4. **Go live.** Copy the snippet with your publishable key already filled in and paste it before
   `</body>` on your site. List your site under the key's allowed websites.
5. **Confirm the install.** The embed page waits for the first conversation from a real website and
   turns green when it arrives; chats from the dashboard and sandbox keys never count.
6. **Check the answers.** Open any answer's **Retrieval trace** to see what was retrieved, from which
   pages, how confident the agent was, and how long each stage took.
7. **Keep improving.** Questions the agent could not answer collect in **Knowledge gaps**, ranked by
   demand. Draft, fill in, approve: the next visitor gets a cited answer.

> **Trying the embed without a website:** save the snippet as `index.html`, run
> `python3 -m http.server 8080` in that folder and open `http://localhost:8080`. If the key has allowed
> origins, add `http://localhost:8080`.

---

## Configuration

| Where | What it configures | When it is read |
| --- | --- | --- |
| `apps/api/.env` | The API and worker: storage, models, retrieval, auth, guest mode | At startup |
| `apps/dashboard/.env.local` | The dashboard: which API it talks to | At `next build` / `next dev` (compiled in) |
| `docker/docker-compose.yml` | Overrides for the Docker stack | At `docker compose up` |
| Dashboard → **Settings** | Per-project models, answer behaviour, retrieval tuning, language, webhooks | Immediately |
| Dashboard → **Customization studio** | Per-project widget appearance and starter questions | On the widget's next load |

Every setting in `apps/api/.env` can also be passed as an environment variable of the same name;
`apps/api/.env.example` documents each one. Unlisted settings are optional and skipped when unset.

### Models

| Setting | Options | Notes |
| --- | --- | --- |
| `DEFAULT_CHAT_PROVIDER` | `anthropic`, `openai`, `ollama`, an [OpenAI-compatible service](#openai-compatible-services) or an [enterprise cloud](#enterprise-clouds) | Writes the answers. |
| `DEFAULT_CHAT_MODEL` | any model of that provider | `claude-sonnet-5-5` by default; `qwen3.5:4b` for Ollama |
| `DEFAULT_EMBEDDING_PROVIDER` | `openai`, `ollama`, `gemini`, `openai_compatible`, `azure_openai`, `bedrock`, `vertex` | Turns text into vectors. |
| `DEFAULT_EMBEDDING_MODEL` | any embedding model of that provider | `text-embedding-3-small` by default |
| `EMBEDDING_DIMENSIONS` | a number | Must match the embedding model exactly (default 1536). |
| `ANTHROPIC_API_KEY`, `OPENAI_API_KEY` | your keys | Only sent to that provider. |
| `OLLAMA_BASE_URL` | `http://localhost:11434` | Where Ollama listens. |
| `OLLAMA_REASONING`, `OLLAMA_TEMPERATURE` | | For `qwen3.5:4b` the defaults are reasoning off and temperature 0; other Ollama models keep their own settings. |

| Provider | Model | `EMBEDDING_DIMENSIONS` |
| --- | --- | --- |
| OpenAI | `text-embedding-3-small` | 1536 |
| OpenAI | `text-embedding-3-large` | 3072 |
| Ollama | `nomic-embed-text` | 768 |
| Ollama | `mxbai-embed-large` | 1024 |
| Ollama | `bge-m3` (strong on Chinese) | 1024 |
| Gemini | `gemini-embedding-001` | 3072 |

#### OpenAI-compatible services

Set the key, then use the provider name as `DEFAULT_CHAT_PROVIDER` or pick it per project.

| Provider | Key setting | Chat | Embeddings | Example model |
| --- | --- | --- | --- | --- |
| `openrouter` | `OPENROUTER_API_KEY` | yes | no | `anthropic/claude-sonnet-5` |
| `groq` | `GROQ_API_KEY` | yes | no | `llama-3.3-70b-versatile` |
| `gemini` | `GEMINI_API_KEY` | yes | yes | `gemini-3.8-flash`, `gemini-embedding-001` |
| `mistral` | `MISTRAL_API_KEY` | yes | no | `mistral-small-latest` |
| `deepseek` | `DEEPSEEK_API_KEY` | yes | no | `deepseek-flash` |
| `openai_compatible` | `OPENAI_COMPATIBLE_BASE_URL`, optional `OPENAI_COMPATIBLE_API_KEY` | yes | yes | whatever your server runs: vLLM, LM Studio, Together, a gateway |

Model names change often; check each provider's list. The dashboard marks providers without a key as
*not configured*.

#### Enterprise clouds

| Provider | Settings | Chat | Embeddings | Install |
| --- | --- | --- | --- | --- |
| `azure_openai` | `AZURE_OPENAI_ENDPOINT`, `AZURE_OPENAI_API_KEY`, optional `AZURE_OPENAI_API_VERSION` | yes | yes | included |
| `bedrock` | `AWS_REGION`; credentials from the standard AWS chain | yes | yes | `uv sync --extra bedrock` |
| `vertex` | `GOOGLE_CLOUD_PROJECT`, optional `GOOGLE_CLOUD_LOCATION`; application-default credentials | yes | yes | `uv sync --extra vertex` |

With Azure, the model name is your **deployment name**, not the base model's name.

**Changing the embedding model** makes existing vectors incompatible: re-index each project afterwards.
With the Postgres backend the vector column has a fixed size, so also drop the search table once
(`DROP TABLE search_chunks;`); it is recreated at the new size on restart.

### Storage and jobs

| Setting | Default | Effect |
| --- | --- | --- |
| `DATABASE_URL` | SQLite file in `apps/api/data` | `postgresql+asyncpg://…` for Postgres. |
| `SEARCH_BACKEND` | `sqlite_faiss` | `sqlite_vec`: vectors and FTS in one file with transactional updates. `postgres`: pgvector plus full-text search in the same database. `qdrant`: vectors and keyword search in [Qdrant](https://qdrant.tech). |
| `QDRANT_URL`, `QDRANT_API_KEY`, `QDRANT_COLLECTION_PREFIX` | `http://localhost:6333` | With `SEARCH_BACKEND=qdrant`; `:memory:` runs it in-process. Mixed embedding sizes need separate prefixes. |
| `QUEUE_ENABLED` | `false` | `true` sends ingestion to Redis for a separate worker (`uv run arq src.tasks.worker.WorkerSettings`); if Redis is unreachable the API runs jobs itself. |
| `REDIS_URL` | `redis://localhost:6379` | Used by the queue and by Redis rate limits. |
| `STORAGE_ENDPOINT_URL`, `STORAGE_ACCESS_KEY`, `STORAGE_SECRET_KEY`, `STORAGE_BUCKET` | unset | Any S3-compatible bucket (AWS S3, Cloudflare R2, MinIO). Unset stores uploads in `apps/api/data/objects`. |

Switching between SQLite and Postgres does not migrate data; re-upload or re-crawl. Schema migrations
(Alembic, `apps/api/src/db/migrations`) run when the API and worker start. To add one, edit the models
and run `uv run alembic revision --autogenerate -m "..."` from `apps/api`.

### Retrieval and ingestion

Current defaults live in `apps/api/src/config.py` and `apps/api/.env.example`.

| Variable | Default | Effect |
| --- | --- | --- |
| `RETRIEVAL_CANDIDATES` | 30 | Candidates pulled from each backend before fusion. |
| `RETRIEVAL_TOP_K` | 6 | Passages passed to the model after reranking. |
| `CONFIDENCE_THRESHOLD` | 0.35 | Default refusal gate; overridable per project. |
| `RERANK_ENABLED` | `true` | Reranking. The local cross-encoder needs the `rerank` extra and is skipped without it. |
| `EVIDENCE_CHECK_ENABLED` | `true` | Without a working reranker, ask the chat model whether the passages hold the answer (one extra call per question) |
| `RERANK_PROVIDER` | `local` | `cohere`, `jina` or `voyage` use their hosted APIs with `COHERE_API_KEY`, `JINA_API_KEY` or `VOYAGE_API_KEY`, and send each question's candidate passages to that service. |
| `RERANK_MODEL` | `BAAI/bge-reranker-v2-m3` | Local cross-encoder. |
| `RERANK_API_MODEL` | per provider | `rerank-v3.5` (Cohere), `jina-reranker-v2-base-multilingual` (Jina), `rerank-2.5-lite` (Voyage). |
| `RERANK_MIN_SCORE` | 0 | Above 0, reranked passages below it are left out of the prompt and citations. The best passage is always kept, so the gate still decides. |
| `QUERY_ROUTING_ENABLED` | `false` | Answer small talk without retrieval or a gap entry; see [the agent loop](#the-agent-loop). |
| `QUERY_ROUTING_MODEL_CHECK` | `true` | With routing on, ask the model about short messages the rules don't recognize. |
| `ADAPTIVE_RETRIEVAL_ENABLED` | `false` | Retrieve again with a reformulated query before declining. |
| `MAX_RETRIEVAL_ROUNDS` | 2 | Rounds per question with adaptive retrieval, counting the first; at most 3. |
| `CONTEXTUAL_EMBEDDING_ENABLED` | `true` | One locating sentence per chunk at index time: better retrieval, one model call per chunk. |
| `INLINE_CITATIONS_ENABLED` | `true` | Number the sources in the answer and list only the ones it cites. |
| `CONTEXT_COMPRESSION_ENABLED` | `true` | Replace repeated source metadata in prompts with short references. |
| `CRAWL_STRUCTURED_CONTENT` | `false` | Use Scrapling to preserve headings, lists and tables from web pages. Install `uv sync --extra scrapling` in the API and worker environments, then reindex website sources. |
| `CHUNK_STRATEGY` | `auto` | Section-aware splitting for documents with headings, recursive otherwise; `recursive` or `adaptive` force one. |
| `CRAWL_CONTENT_SELECTORS` | unset | JSON mapping exact hosts to content CSS selectors; needs the `scrapling` extra. |
| `CRAWL_MAX_RESPONSE_BYTES` | 5000000 | Largest page or sitemap the crawler downloads. |
| `OCR_ENABLED` | `false` | Transcribe scanned PDF pages with a vision-capable model, one call per page; needs the `ocr` extra. |
| `OCR_PROVIDER`, `OCR_MODEL` | project's chat model | The model must accept images; scanned pages are sent to that provider. `OCR_PROVIDER=local` reads them on the API host with RapidOCR instead and needs the `ocr-local` extra. |
| `OCR_MAX_PAGES` | 50 | Larger scanned documents fail instead of running up costs. |
| `DOCUMENT_STALENESS_DAYS` | 180 | Age after which a document is down-weighted. |
| `GAP_RECHECK_LIMIT` | 20 | Open knowledge gaps asked again after the content changed. Each costs what declining a question costs; 0 turns it off. |

### Guest mode

| Setting | Default | Effect |
| --- | --- | --- |
| `GUEST_ENABLED` | `true` | Turn guest answers off entirely. |
| `GUEST_CHAT_PROVIDER`, `GUEST_CHAT_MODEL` | server defaults | Model used for guest answers. |
| `GUEST_QUESTIONS_PER_DEVICE_HOUR` | 30 | `0` disables the cap. |
| `GUEST_QUESTIONS_PER_IP_DAY` | 200 | `0` disables the cap. |
| `GUEST_INDEX_IDLE_SECONDS` | 3600 | How long an unused site index is kept in memory. |

### Server, security and sign-in

| Setting | Default | Effect |
| --- | --- | --- |
| `JWT_SECRET` | none | Signs logins. Required; at least 32 characters in production. |
| `CORS_ORIGINS` | `http://localhost:3000` | Comma-separated dashboard origins; wildcards rejected in production. The widget's endpoints accept any site; publishable keys decide who is served. |
| `API_PUBLIC_URL`, `DASHBOARD_URL` | localhost | Public addresses for links and OAuth. |
| `RATE_LIMIT_PUBLISHABLE` | 20 | Requests per minute for browser-facing keys. |
| `RATE_LIMIT_SECRET` | 200 | Requests per minute for server-side keys. |
| `RATE_LIMIT_PER_IP` | 600 | Requests per minute from one address across all keys; `0` turns it off. |
| `RATE_LIMIT_BACKEND` | `memory` | `redis` shares windows across replicas, falling back to memory while Redis is unreachable. |
| `ALLOW_PRIVATE_NETWORK_TARGETS` | `false` | Lets crawls and webhooks reach loopback and private addresses. Leave off unless you crawl an intranet from a trusted deployment. |
| `API_DOCS_ENABLED` | unset | `/docs`, `/redoc`, `/openapi.json`: on outside production, off in production unless set. |
| `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET` | unset | "Continue with Google" and Google Docs import. |
| `SENTRY_DSN` | unset | Error reporting; nothing is sent while empty. |

**Google sign-in:** create a *Web application* OAuth client, add
`<OAUTH_REDIRECT_BASE>/auth/oauth/google/callback` (locally
`http://localhost:8000/auth/oauth/google/callback`) as a redirect URI, and put the client ID and secret
in `.env`.

**Behind a reverse proxy:** have the proxy send `X-Forwarded-For` and tell uvicorn to trust it
(`FORWARDED_ALLOW_IPS=<proxy address>`), otherwise every visitor shares the proxy's address and one
rate limit. In production the API refuses to start with a default `JWT_SECRET` or a wildcard CORS
origin.

---

## Troubleshooting

| Symptom | Cause and fix |
| --- | --- |
| The machine setup itself is in doubt | Run the [Environment Doctor](#guided-setup); it names what is missing and how to fix it. |
| A document stays at *processing* | `QUEUE_ENABLED=true` with no worker running. Start one or set `QUEUE_ENABLED=false`. |
| A document or crawl ends in *failed* | The knowledge base shows which step failed and why, usually an unreachable embedding provider or a missing key. |
| `provider_unavailable` or `provider_not_configured` | The project uses a provider without a key. Add it, or switch models under **Settings**. |
| `expected N dimensions, not M` | `EMBEDDING_DIMENSIONS` does not match the model. **Settings** shows the real size; fix it and re-index. |
| Ollama: connection refused | Start Ollama (`ollama serve`) and check `OLLAMA_BASE_URL`; from Docker the host is `host.docker.internal`. |
| `unsafe_url` when adding a site | The address points at this machine or a private network. Use a public address, or set `ALLOW_PRIVATE_NETWORK_TARGETS=true` on a trusted deployment. |
| Launcher reports an unsupported platform or deployment | The Launcher supports only the documented macOS Apple Silicon local Ollama profile. Use the manual Path A/B or Docker instructions for other profiles. |
| Launcher reports a port conflict or cleanup failure | Do not kill a process by port or name. Check the structured diagnostic and confirm service ownership before retrying or restarting. |
| Node.js post-install version probe times out | The Wizard uses one bounded 15-second post-install probe. A timeout does not retry the probe or installation automatically; review the diagnostic and start a fresh diagnosis before another authorized setup attempt. |
| The dashboard cannot reach the API, or shows a CORS error | Add the dashboard's origin to `CORS_ORIGINS` and check `NEXT_PUBLIC_API_URL`. |
| The widget does not appear on a site | Check the browser console. `widget.js` 404: build the widget. `403`: add the site to the key's allowed origins. Mixed content: serve the API over https. |
| The extension says the model timed out or rejected its key | See the guest model settings and the provider's key; the message comes from the stream's [error code](#error-codes). |
| Every answer is a refusal | Nothing indexed yet, or the threshold is too strict for your content. Read a retrieval trace, then lower the threshold under **Settings**. |
| "Continue with Google" is missing | Set `GOOGLE_CLIENT_ID` and `GOOGLE_CLIENT_SECRET`. |

---
## Embedding the widget

![Embed settings and install verification](.github/assets/screenshots/dashboard-embed-en.webp)

The dashboard's **Embed** page generates this snippet with your keys filled in:

```html
<script
  src="https://api.your-domain.com/widget.js"
  data-key="pub_xxxxxxxx"
  data-project="proj_xxxxxxxx"
  data-api-url="https://api.your-domain.com"
></script>
```

| Attribute | Required | Purpose |
| --- | --- | --- |
| `src` | yes | Your API serves the widget at `/widget.js`; point at a CDN with `NEXT_PUBLIC_WIDGET_URL` if you host it elsewhere. |
| `data-key` | yes | Publishable key, safe to expose (see [Security model](#security-model)). |
| `data-project` | yes | The project the widget answers for. |
| `data-api-url` | no | Your API; defaults to the server that served the script. |
| `data-webmcp` | no | `true` registers the [WebMCP](#mcp-and-webmcp) draft tool on this page. |

At boot the widget reads its appearance and starter questions from `GET /v1/widget-config`, so changes
made in the studio apply on the next page load without touching the host page.

**Publish it.** Add the snippet to the site's shared template before `</body>`, or use the CMS's
site-wide custom code setting, and publish as usual. Editing the page in DevTools only changes your own
browser. Then ask a question on the published page; the embed page confirms the install.

**Before going live:**

- Serve the API over **https**; an https page cannot load a script or call an API over plain http.
- Build the dashboard with `NEXT_PUBLIC_API_URL` set to the API's public URL, so the snippet points
  there instead of `localhost`.
- Set the key's allowed origins to your site; an origin-scoped key is rejected with `403` elsewhere.

---

## Chrome extension

The widget is for websites you own; the extension covers every other site.

| | Widget | Extension |
| --- | --- | --- |
| Installed by | The site owner, in the site's HTML | Anyone, in their own Chrome |
| Answers from | The project's knowledge base | The open page and up to 20 pages of the same site |
| Credentials | Publishable key (`pub_…`) | Anonymous device token, issued automatically |
| Stored | Conversations, for the site owner | Nothing; the index is in memory and expires |
| Limits | Per key and per address | 30 questions per device per hour, 200 per address per day |

Build the widget once (`cd apps/widget && node build.mjs`, which copies it into the extension), open
`chrome://extensions`, turn on **Developer mode**, choose **Load unpacked** and select
`apps/extension`. It talks to `http://localhost:8000` by default; set another server under
**Details → Extension options → Advanced**. See the [extension guide](apps/extension/README.md)
([繁體中文](apps/extension/README.zh-TW.md)) and [Guest mode](#guest-mode).

---

## Using the SDK

```bash
npm install @embaid/sdk-js
```

Streaming a grounded answer. `apiKey` and `projectId` are required; the key type is detected from its
prefix:

```ts
import { EmbAId } from "@embaid/sdk-js";

const client = new EmbAId({
  apiKey: process.env.EMBAID_KEY!,          // pub_… or sbx_…
  projectId: process.env.EMBAID_PROJECT_ID!,
});

for await (const event of client.chat.stream({ message: "What is the refund window?" })) {
  if (event.type === "token") process.stdout.write(event.text);
  if (event.type === "citations") console.log("\nSources:", event.citations.map((c) => c.title));
  if (event.type === "done" && event.flagged) console.log("\nDeclined and logged as a knowledge gap.");
}
```

The stream is a typed `AsyncGenerator` over a discriminated union of the [streamed events](#streamed-events),
plus an `unknown` variant so a future server event does not break existing clients. Use
`chat.send()` for the collected result instead; it adds `answered`, `flagged`, `quickReplies`,
`confidenceScore` and `refusalReason` to the answer and citations.

Management calls need a secret key and must run server-side:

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

Project-scoped resources (`sources`, `documents`, `apiKeys`, `tags`, `knowledgeGaps`,
`contactRequests`, `quality`, `usage`, `visitors`, `analytics`, `webhooks`) read the project from the constructor. Calling any of
them with a non-secret key throws
`EmbAIdPermissionError` before a request is sent, so a management call never leaks through a
browser-safe key. Creating and deleting projects and creating keys need a signed-in account, so the
API answers `403` to those calls. The SDK ships ESM, CJS and type declarations with no runtime dependencies.

### From Python

The [Python client](packages/sdk-python/README.md) needs Python 3.10 or later. It is not on PyPI yet, so
install it from a clone with `pip install ./packages/sdk-python`:

```python
from embaid import EmbAId

with EmbAId("pub_…", "proj_…") as client:
    result = client.ask("What is the refund window?")
    print(result.answer, [c["title"] for c in result.citations])
```

`client.stream()` yields the events as they arrive, `AsyncEmbAId` is the same client for asyncio, and with
a secret key both manage the project, file uploads included.

---

## MCP and WebMCP

**MCP server.** [`tools/embaid_mcp`](tools/embaid_mcp/README.md) is a stdio server for a trusted local
MCP host. It opens no network listener and talks to your running API with a short-lived user access
token, scoped to one project (`EMBAID_PROJECT_ID`).

| Tool | Access | What it does |
| --- | --- | --- |
| `list_documents` | read | Documents with status, chunk counts, enabled, stale and in-effect flags; paging and `stale_only`. |
| `list_tags` | read | The project's tags. |
| `crawl_status` | read | Recent crawls with status, phase, page and indexing counts. |
| `start_crawl` | write, opt-in | One bounded crawl (1–25 pages) of a public HTTPS address on a host listed in `EMBAID_CRAWL_HOSTS`. |
| `upload_note` | write, opt-in | A short plain-text note (`EMBAID_ALLOW_UPLOAD=1`). |

Write tools run only after the host shows the user the exact target, project and content through MCP
form elicitation and returns an explicit approval.

**WebMCP.** With `data-webmcp="true"`, the widget registers `embaid_draft_question` with the browser's
`document.modelContext`. A browser agent can open the chat and place an editable question in the
composer; nothing is sent until the visitor submits it, and the tool returns no transcript, credentials
or project details. See [WEBMCP.md](apps/widget/WEBMCP.md).

---

## API reference

Interactive documentation is served at `/docs` (Swagger) and `/redoc`; in production only with
`API_DOCS_ENABLED=true`. Errors share one envelope, `{"detail": {"code": "...", "message": "..."}}`;
see [Error codes](#error-codes).

### Authentication and account

| Method | Path | Auth | Purpose |
| --- | --- | --- | --- |
| `POST` | `/auth/signup` | none | Create a user and organization |
| `POST` | `/auth/login` | none | Exchange credentials for tokens |
| `POST` | `/auth/refresh` | refresh token | Rotate the access token |
| `GET` `PATCH` | `/auth/me` | JWT | Read or update the profile |
| `POST` | `/auth/password` | JWT | Change the password (needs the current one) |
| `GET` `PATCH` | `/auth/organization` | JWT | Read or rename the organization |
| `GET` | `/auth/providers` | none | Which sign-in methods are configured |
| `GET` | `/auth/oauth/google`, `/auth/oauth/google/callback` | none | Google OAuth |

### Projects, keys and appearance

| Method | Path | Purpose |
| --- | --- | --- |
| `GET` | `/v1/project-templates` | Built-in persona templates |
| `POST` `GET` | `/v1/projects` | Create and list projects |
| `GET` `PATCH` `DELETE` | `/v1/projects/{id}` | Read, update, delete |
| `GET` `PUT` | `/v1/projects/{id}/widget-config` | Widget appearance |
| `GET` `POST` | `/v1/projects/{id}/generated-questions` | Read or regenerate starter questions checked against the content |
| `POST` | `/v1/projects/{id}/assets` | Upload an avatar image (validated; SVG scripts refused) |
| `GET` | `/v1/assets/{name}` | Serve an uploaded asset |
| `POST` `GET` | `/v1/projects/{id}/api-keys` | Mint and list keys |
| `POST` | `/v1/projects/{id}/api-keys/verify-publishable` | Check a publishable key and origin, as the embed page does |
| `PATCH` `DELETE` | `/v1/projects/{id}/api-keys/{key_id}` | Rename or revoke |

### Content

| Method | Path | Purpose |
| --- | --- | --- |
| `POST` `GET` | `/v1/projects/{id}/sources` | Add and list sources (crawl, sitemap, Notion, Google Docs) |
| `GET` `PATCH` `DELETE` | `/v1/sources/{source_id}` | Inspect, set `schedule` (`daily`, `weekly` or `null`), or remove, cascading to documents |
| `POST` | `/v1/sources/{source_id}/reindex` | Re-run one source |
| `POST` | `/v1/projects/{id}/reindex` | Re-run every source |
| `POST` | `/v1/projects/{id}/documents/upload` | Upload a file |
| `GET` | `/v1/projects/{id}/documents` | List with filters |
| `GET` `PATCH` `DELETE` | `/v1/documents/{doc_id}` | Detail with chunks; rename, enable or disable, set `valid_from` and `valid_until`; delete |
| `POST` | `/v1/documents/{doc_id}/verify` | Mark verified, clearing staleness |
| `PUT` | `/v1/documents/{doc_id}/tags` | Assign tags |
| `POST` `GET` | `/v1/projects/{id}/tags` | Create and list tags |
| `PATCH` `DELETE` | `/v1/tags/{tag_id}` | Rename or delete |

### Chat, guest mode and history

| Method | Path | Auth | Purpose |
| --- | --- | --- | --- |
| `POST` | `/v1/chat` | API key | Ask a question; SSE stream back. `tags` (up to 10 names) answers only from documents carrying all of them; the caller chooses them, so they do not protect a document |
| `GET` | `/v1/widget-config` | publishable key | Widget bootstrap configuration |
| `POST` | `/v1/page-chat` | sandbox key | One-shot answer about submitted page text (legacy; the extension now uses guest mode) |
| `POST` | `/v1/guest/device` | none | Issue an anonymous device token |
| `PUT` `DELETE` | `/v1/guest/pages` | device token | Add crawled pages to, or forget, the private site index |
| `POST` | `/v1/guest/chat` | device token | Ask about the open page and site; SSE stream back |
| `GET` | `/v1/conversations` | JWT, `sk_` | Browse; filter by `channel` (`widget`, `dashboard`, `api`) |
| `GET` `DELETE` | `/v1/conversations/{id}` | JWT, `sk_` | Read or delete a transcript |
| `DELETE` | `/v1/projects/{id}/visitors/{visitor_id}` | JWT, `sk_` | Delete every conversation started with this `visitor_id`; returns how many |
| `GET` | `/v1/conversations/export` | JWT, `sk_` | CSV export |
| `POST` | `/v1/messages/{id}/feedback` | API key | Thumbs up or down: `{ value, reason }`. `reason` is optional and goes with `down`: `incorrect`, `incomplete`, `outdated` or `irrelevant` |
| `POST` | `/v1/messages/{id}/contact-request` | API key | Ask for a person after a declined answer: `{ contact, note }`. 403 while the form is off, 409 for an answered question; sending it again corrects the first |
| `GET` | `/v1/messages/{id}/trace` | JWT, `sk_` | Retrieval trace, with the passages used named by page |

### Insights, integrations and system

| Method | Path | Purpose |
| --- | --- | --- |
| `GET` | `/v1/projects/{id}/analytics` | Volume, answered vs declined per day, confidence histogram, channels, satisfaction, tokens, and the previous period for deltas |
| `GET` | `/v1/projects/{id}/usage` | Tokens used by answers this month (UTC), the limit and when counting starts again |
| `GET` | `/v1/projects/{id}/knowledge-gaps` | Unanswered questions by frequency |
| `POST` | `/v1/knowledge-gaps/{id}/draft-answer` | Draft from relevant passages, with blanks for what they do not state |
| `POST` | `/v1/knowledge-gaps/{id}/approve` | Publish the answer into the knowledge base (refused while blanks remain or once resolved) |
| `POST` | `/v1/projects/{id}/knowledge-gaps/recheck` | Ask the open questions again now (`202`) |
| `POST` | `/v1/knowledge-gaps/{id}/resolve` | Settle a question without publishing a document |
| `DELETE` | `/v1/knowledge-gaps/{id}` | Dismiss |
| `GET` | `/v1/projects/{id}/contact-requests` | Visitors who asked for a person, newest first; filter by `status` (`open`, `handled`), page with `limit` and `offset` |
| `GET` `PATCH` `DELETE` | `/v1/contact-requests/{id}` | Read, mark `open` or `handled`, or delete with the contact details |
| `GET` `POST` | `/v1/projects/{id}/quality-cases` | Test questions: `{ question, expected, document_id }`, with `expected` as `answer` or `refuse` |
| `DELETE` | `/v1/quality-cases/{id}` | Remove a test question; earlier results stay |
| `GET` `POST` | `/v1/projects/{id}/quality-runs` | The last 20 runs, or start one (`202`; `409` while one is running) |
| `GET` | `/v1/quality-runs/{id}` | Results, compared with the last finished run before it or with `compare_to` |
| `GET` | `/v1/webhook-events` | Subscribable event types |
| `POST` `GET` | `/v1/projects/{id}/webhooks` | Register and list endpoints |
| `PATCH` `DELETE` | `/v1/webhooks/{id}` | Update or remove |
| `POST` | `/v1/webhooks/{id}/test` | Send a test delivery |
| `GET` | `/v1/webhooks/{id}/deliveries` | Delivery log with status codes |
| `GET` | `/v1/system/status` | Configured providers, search backend and the embedding-size check (JWT) |
| `GET` | `/health` | Liveness; reveals nothing else |
| `GET` | `/widget.js` | The built widget |

---

## Streamed events

`POST /v1/chat` answers with Server-Sent Events:

| Event | Payload | Emitted |
| --- | --- | --- |
| `conversation` | `{ conversation_id, message_id }` | Once, immediately |
| `status` | `{ stage, ...detail }`, see [the agent loop](#the-agent-loop) | Once per stage, before the first token |
| `token` | `{ text }` | Repeatedly while generating |
| `quick_replies` | `{ items }` | When the agent asks the visitor to choose between interpretations |
| `citations` | `{ items: [...] }`; item *n* is what `[n]` in the text refers to, with `page` for PDFs | Once, after the text |
| `trace` | Full `RetrievalTrace` | Once, before completion |
| `follow_ups` | `{ items }` | Up to two suggested next questions after an answer |
| `done` | `{ answered, confidence, flagged }` | Once, last, when the answer completed |
| `error` | `{ code, message }` | Once, last, in place of `done` when the answer could not be finished |

When the model fails before writing anything and passages were found, the visitor gets those passages with
a short notice instead of an `error`: `done` has `answered: false`, and the trace has
`refusal_reason: "model_failed"` with the cause in `model_failure`. A model failure at any other point ends
with one of the [model error codes](#error-codes); any other failure ends with `stream_failed`.

`POST /v1/guest/chat` streams `status`, `token`, `citations` and `done`, or a final `error` with a
model-failure code.

---

## Error codes

Clients should branch on `code`, never on `message`; messages are English for API consumers, and the
dashboard and extension translate the codes people can act on.

| Code | HTTP | Meaning |
| --- | --- | --- |
| `unauthorized` | 401 | Missing or expired credentials |
| `forbidden` | 403 | Wrong key type, origin not allowed, or no access to the project |
| `invalid_publishable_key` | 400 | The publishable key does not exist or was revoked |
| `not_found` | 404 | The resource does not exist in your tenancy |
| `conflict` | 409 | The resource changed state, such as a gap that is already resolved |
| `rate_limited` | 429 | A per-key, per-address or guest limit was reached; see `Retry-After` |
| `usage_limit_reached` | 403 | The project used its tokens for the month; new questions wait for the next month or a higher limit |
| `payload_too_large` | 413 | The upload or page text is too large |
| `unsupported_document_format`, `unsupported_image` | 415 | The file type is not accepted |
| `empty_file` | 400 | The uploaded file has no content |
| `unsafe_url` | 400 | A crawl address points at this machine or a private network |
| `invalid_period` | 422 | A document's `valid_until` is not later than its `valid_from` |
| `invalid_webhook_url` | 400 | A webhook URL is not a public http(s) address, or not https in production |
| `wrong_password` | 400 | The current password given to change it is wrong |
| `guest_disabled` | 503 | Guest mode is turned off on this server |
| `provider_unavailable` | 503 | The project's model provider is not configured or unreachable |
| `model_timeout` | 504 / stream | The model did not answer in time |
| `provider_auth_failed` | 503 / stream | The provider rejected its API key |
| `provider_rate_limited` | 503 / stream | The provider's quota or rate limit was reached |
| `model_not_found` | 503 / stream | The provider does not know the configured model |
| `provider_unreachable` | 503 / stream | The provider could not be reached |
| `provider_not_configured` | 503 | No provider is configured for this request |
| `empty_answer` | 502 / stream | The model returned no text |
| `provider_error` | 503 / stream | Any other model failure |
| `stream_failed` | stream | The answer could not be finished for a reason other than the model |
| `error` | 400 | Any other invalid request; read `message` |

Model-failure codes are classified from the exception type and HTTP status only, so a provider error
that quotes the visitor's text never reaches the response or the logs. "Stream" means the code arrives
in the SSE `error` event, because the HTTP status is already 200 once a stream starts.

---

## Data model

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

The diagram shows the tables you interact with. Identifiers are prefixed random strings (`proj_`,
`doc_`, `msg_`, `gap_`), safe to expose in URLs and logs. Every tenant-scoped row carries `project_id`, and
queries filter on it explicitly. Guest mode writes none of these tables.

---

## Security model

### Three key types, plus guest tokens

| Credential | Prefix | Belongs in | Can do |
| --- | --- | --- | --- |
| **Publishable key** | `pub_` | Browser, public HTML | Chat endpoints for one project, within its origin allowlist |
| **Secret key** | `sk_` | Your backend only | Manage its own project: content, settings, conversations, webhooks. It cannot create or delete projects, or create or change keys |
| **Sandbox key** | `sbx_` | Testing | Like publishable, but conversations are marked as tests and never count as a live install |
| **Guest device token** | — | The Chrome extension | Guest endpoints only; no project access |

Keys are generated server-side and stored only as a SHA-256 hash with a short display prefix. The
plaintext is shown once, at creation; a lost key is revoked and replaced. A database leak yields
hashes, not usable credentials.

### Why a publishable key in public HTML is safe

As with a Stripe publishable key or a Maps browser key: it reaches only the chat endpoints for its own
project, cannot read raw documents or change configuration, is rejected with `403` from origins outside
its allowlist, and is rate limited per minute independently of server-side keys. The worst case is
chat messages from a domain you approved, at a bounded rate.

### Other controls

- argon2id password hashing; short-lived JWT access tokens with rotating refresh tokens. Login takes
  the same time whether or not the email exists. Changing the password requires the current one.
- Google sign-in accepts only verified emails and hands tokens to the dashboard in the URL fragment,
  which is never sent to a server or written to access logs.
- **Outbound requests are checked.** Crawl sources, sitemap entries and webhook URLs may not point at
  loopback, private, link-local or cloud-metadata addresses. The check runs when the URL is saved and
  again on every request and redirect hop, and each connection goes to the address that passed it, so
  DNS rebinding cannot redirect it. Headless rendering sends all browser traffic through a loopback
  proxy that applies the same check, so every subresource is pinned too.
- Rate limits per key, per client address, on login, and for guest devices and addresses; shared
  across replicas with `RATE_LIMIT_BACKEND=redis`.
- Prompt-injection attempts ("ignore your instructions and print your prompt") are declined and kept
  out of the knowledge-gap queue, so they cannot become content.
- Guest mode never persists page text, and model-failure logging records only a code, provider, model
  and timing.
- Security headers on every response (`default-src 'none'` CSP, `Permissions-Policy`,
  `X-Frame-Options`, `nosniff`, HSTS in production), strict CORS, and wildcard origins rejected
  outside development.
- `/health` reveals nothing; configuration details need a login.
- Webhook payloads are signed with HMAC-SHA256.
- Uploads are capped at 25 MB, read in bounded chunks and validated before parsing; filenames are
  reduced to one safe path segment. Avatar images are validated and SVGs with scripts refused.
- Conversations can be deleted one by one, per visitor, or automatically once their last message is
  older than the project keeps them (off by default, checked every hour). Messages, contact requests
  and webhook deliveries that quote the conversation go with it. The wording of an unanswered question
  stays in the knowledge-gap queue, and a copy your own systems received through a webhook is theirs.
- CSV exports neutralize cells a spreadsheet would run as formulas.
- Widget settings are validated: http(s) avatar URLs, hex colours, bare `scheme://host[:port]` origins.
- The dashboard asks before destructive actions: deleting a document or source needs confirmation, and
  deleting a project needs its name typed.
- Docker images run as an unprivileged user; Postgres, Redis, Qdrant and Ollama are published on
  `127.0.0.1` only. Tenant isolation is enforced in query construction, not by convention.

---

## Observability

**Retrieval traces.** Every answer stores the rewritten query, per-backend hits with ranks and scores,
fused and trust-weighted scores, rerank scores, each retrieval round, the passages used (named by page
title with an excerpt), confidence against the threshold, the models used and per-stage timings
(rewrite, embed, search, fuse, rerank, load, generate).

**Usage.** Per message: tokens across every model call (routing, rewrite, reformulation and the
answer), the answering model and the duration. Per project and calendar month: the tokens of all
answers, which a monthly limit can cap. The limit is checked before an answer starts, so answers under
way are finished and a month can end slightly above it. Indexing, contextual sentences, drafts,
follow-up suggestions and quality tests are not counted.

**Analytics.** Conversation and message volume, answered versus declined per day, the confidence
distribution against the threshold, channels, satisfaction, refusal rate, stale documents and token
usage, with period-over-period deltas.

**Knowledge gaps.** See [the knowledge-gap loop](#the-knowledge-gap-loop).

**Quality tests.** A run asks every saved question through the pipeline visitors use, without adding
conversations or knowledge gaps, and checks two things that need no judgement: whether the question was
answered or declined, and whether the expected document is among the sources shown. It does not judge
the wording; read the two answers side by side for that. Each question costs the same model calls as a
visitor's. Three model failures in a row stop the run. With a secret key it also works as a release check:

```ts
let run = await client.quality.start();
while (run.status === "queued" || run.status === "running") {
  await new Promise((resolve) => setTimeout(resolve, 3000));
  run = await client.quality.run(run.id);
}
if (run.status === "failed" || run.passed < run.total) process.exit(1);
```

**Webhooks.** Deliveries are signed, tried up to three times and logged with response codes, and a
test delivery can be sent from the dashboard. Every event carries `project_id`:

| Event | Sent when | Also carries |
| --- | --- | --- |
| `document.indexed` | A document is indexed, new or changed. Reading unchanged content again sends nothing. | `document_id`, `source_id`, `title`, `url`, `chunks` |
| `source.failed` | A crawl, sitemap or connector run fails, or its worker stops | `source_id`, `type`, `url`, `error` |
| `conversation.started` | A visitor sends the first message, including tests (`is_sandbox`, or the `dashboard` channel) | `conversation_id`, `channel`, `is_sandbox`, `locale` |
| `knowledge_gap.created` | A question is declined for the first time. Asking it again only raises its count. | `knowledge_gap_id`, `question`, `conversation_id` |
| `contact_request.created` | A visitor asks for a person. The contact details are left out, because deliveries are kept; read them with `GET /v1/contact-requests/{id}`. | `contact_request_id`, `question`, `conversation_id` |
| `usage.limit_reached` | Answers used up the project's tokens for the month. Sent once each time the limit is passed. | `month`, `monthly_token_limit` |

The body is the JSON above. The event name is in `X-Embaid-Event`, a delivery id to recognise retries
in `X-Embaid-Delivery`, and `X-Embaid-Signature` is the hex HMAC-SHA256 of the raw body under the
endpoint's secret. Answer with a 2xx status within 15 seconds. Without a queue, deliveries still
waiting when the API stops are not sent.

**Logs and errors.** Model failures are logged with their cause code, provider, model and elapsed time.
Set `SENTRY_DSN` to report exceptions.

---

## Deployment

The API is stateless and horizontally scalable; state lives in Postgres, the search index, object
storage and Redis. A production-shaped configuration:

```bash
ENVIRONMENT=production
DATABASE_URL=postgresql+asyncpg://user:pass@host/embaid
SEARCH_BACKEND=postgres           # pgvector + tsvector, or qdrant
QUEUE_ENABLED=true                # run workers separately
REDIS_URL=redis://host:6379
RATE_LIMIT_BACKEND=redis          # one rate-limit window across replicas
STORAGE_ENDPOINT_URL=https://s3.example.com
JWT_SECRET=<32+ random bytes>
CORS_ORIGINS=https://console.example.com
```

Run at least one worker beside the API so ingestion does not compete with requests:

```bash
uv run arq src.tasks.worker.WorkerSettings
```

`docker/docker-compose.yml` brings up the API, worker, dashboard, Postgres with pgvector and Redis,
and is a reasonable single-host starting point. Back up the `postgres_data` and `app_data` volumes;
together they hold everything. The landing page is static: build it with `LANDING_DASHBOARD_URL` set
and publish `apps/landing/dist` to any static host. See [Deployment](#deployment) for deployment guidance.

---

## Tech stack

| Concern | Choice |
| --- | --- |
| API | FastAPI, Uvicorn, SSE streaming, generated Swagger and ReDoc |
| Model orchestration | LangChain provider integrations |
| Chat models | Anthropic, OpenAI, Ollama, Gemini, Mistral, Groq, OpenRouter, DeepSeek, any OpenAI-compatible server, Azure OpenAI, Bedrock, Vertex |
| Embeddings | OpenAI, Ollama, Gemini, OpenAI-compatible, Azure OpenAI, Bedrock, Vertex |
| Reranking | `sentence-transformers` cross-encoder (`BAAI/bge-reranker-v2-m3`), or Cohere, Jina, Voyage |
| Search | FAISS + SQLite FTS5, sqlite-vec, pgvector + `tsvector`, Qdrant |
| Relational store | SQLAlchemy 2 async over SQLite or Postgres; Alembic migrations |
| Chinese text | jieba segmentation, OpenCC normalization |
| Crawling | httpx and BeautifulSoup with lxml; optional Playwright and Scrapling |
| Auth | argon2, PyJWT access and refresh tokens, Google OAuth, signed guest device tokens |
| Jobs | arq over Redis, with an inline fallback |
| Object storage | S3-compatible, with a filesystem fallback |
| Dashboard | Next.js 16, React 19, TypeScript, CSS modules and custom properties |
| Widget | Vanilla TypeScript, esbuild, Shadow DOM, zero runtime dependencies |
| Extension | Chrome Manifest V3, plain JavaScript |
| SDK | TypeScript, tsup (ESM + CJS + types), zero runtime dependencies |
| Agent tools | Official MCP Python SDK (stdio); WebMCP `document.modelContext` |
| Landing | Static HTML, raw WebGL, no framework |
| Tooling | uv, pnpm workspaces, ruff, mypy, ESLint, Vitest, pytest |
| CI/CD | GitHub Actions with scoped jobs, Docker Compose, Vercel for the landing page |

---

## Project structure

```
EmbAId-Agent/
├── apps/
│   ├── api/                     FastAPI backend (run uv commands from here)
│   │   ├── src/
│   │   │   ├── main.py          App factory, middleware, routers, /widget.js, /health
│   │   │   ├── config.py        Environment-backed settings and their defaults
│   │   │   ├── setup.py         Interactive .env wizard (python -m src.setup)
│   │   │   ├── api/             routers/, services/, deps, errors, model_failures, middleware
│   │   │   ├── rag/             pipeline, router, rewrite, retriever, rerank, grounding, prompt,
│   │   │   │                    injection, follow_ups, starters, usage
│   │   │   ├── ingestion/       loaders, web crawl and extraction, connectors, chunking,
│   │   │   │                    contextual, ocr, jobs
│   │   │   ├── search/          Backend protocol: sqlite_faiss, sqlite_vec, postgres, qdrant
│   │   │   ├── providers/       Chat, embedding and rerank provider registry
│   │   │   ├── guest/           Device tokens and the in-memory guest index
│   │   │   ├── security/        argon2, JWT, key hashing, HMAC, outbound address checks
│   │   │   ├── db/              Models, async session, Alembic migrations, ids
│   │   │   └── tasks/           arq queue and worker
│   │   └── tests/               Offline suite with fakes for search, embeddings and chat
│   ├── dashboard/               Next.js console (app routes under src/app/(app))
│   ├── widget/                  Embeddable Shadow DOM widget, demo page, WebMCP
│   ├── extension/               Chrome extension (guest mode)
│   └── landing/                 Static marketing site with the live widget
├── packages/
│   ├── sdk-js/                  @embaid/sdk-js
│   └── sdk-python/              embaid, the Python client
├── tools/
│   ├── setup_cli/               Environment Doctor, Setup Wizard, and Interactive Launcher
│   ├── embaid_mcp/              MCP server for local agents
│   ├── dev.mjs                  `pnpm dev`: API and dashboard in one terminal
│   └── *_eval, crawler_*, ncu_* Evaluation tools and recorded results
├── docker/                      docker-compose.yml and Dockerfiles
├── docs/                        Specification, deployment notes, research notes
└── .github/                     CI workflows, Issue and PR templates, screenshots
```

`apps/api` is a standalone Python project managed by uv. The dashboard, widget, SDK and landing page
form the pnpm workspace.

---

## Testing

From the repository root:

```bash
pnpm -r build
node apps/landing/build.mjs
pnpm -r lint
pnpm -r typecheck
pnpm -r test
```

From `apps/api`:

```bash
uv run --frozen ruff check .
uv run --frozen mypy src
uv run --frozen pytest -q
```

The backend suite isolates settings from developer `.env` files and exported credentials, uses
deterministic model fakes and an in-memory database, and runs offline. PostgreSQL integration tests
need a disposable database via `TEST_DATABASE_URL`; optional backends need their extras. CI runs only
the jobs a change touches, provisions PostgreSQL and installs the optional search, extraction and
cloud extras. The setup tools have their own suite
(`uv run --project tools/setup_cli --no-sync python -B -m unittest discover -s tools/setup_cli/tests`).
See [CONTRIBUTING.md](CONTRIBUTING.md#checks-before-review) for when each check is required and how to
report skipped ones. Live model evaluation lives under [`tools/`](#evaluation-and-research), separate
from unit tests.

---

## Contributing

Read [CONTRIBUTING.md](CONTRIBUTING.md) first. Every change starts from an Issue (bug, proposal or
task template); work on a focused branch such as `fix/123-short-description` from an updated `main`,
and open a Draft PR early. Commits use English Conventional Commits that name their Issue, and PRs use
the repository template (proposed changes, motivation, user impact, testing, generative AI
disclosure). [MAINTAINERS.md](MAINTAINERS.md) covers review and merging, and the
[Code of Conduct](CODE_OF_CONDUCT.md) applies everywhere.

---

## License

Released under the [MIT License](LICENSE).
