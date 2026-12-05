# Environment Doctor / 環境診斷工具

## English

### Scope and use

The current diagnostic profile is macOS Apple Silicon, Local deployment, and Ollama. Other
platforms are detected as outside the supported scope; CI tests on Windows and Linux validate
platform-independent code only and do not claim support there. Python 3.13 or newer is required.

Platform identification follows the `PlatformAdapter` contract in `setup_cli/core/interfaces.py`.
The current selector uses the Darwin adapter on macOS and an explicit unsupported-platform adapter
elsewhere. Adding a platform profile requires an adapter under `setup_cli/platforms/` and an update
to `setup_cli/platforms/__init__.py`; this extension point does not itself provide Windows, Linux,
or macOS Intel support. Tool commands and environment paths still need platform-specific validation.

Prepare this standalone environment once from the repository root. It does not use the API virtual
environment:

```sh
uv sync --project tools/setup_cli --locked
```

Run the doctor in read-only mode (the `-B` flag prevents Python bytecode files during this run):

```sh
uv run --project tools/setup_cli --no-sync python -B -m setup_cli.doctor --lang en
uv run --project tools/setup_cli --no-sync python -B -m setup_cli.doctor --lang zh-TW
uv run --project tools/setup_cli --no-sync python -B -m setup_cli.doctor --format json
uv run --project tools/setup_cli --no-sync python -B -m setup_cli.doctor --lang zh-TW --format json
uv run --project tools/setup_cli --no-sync python -B -m setup_cli.doctor --help
```

`--lang` accepts `en` or `zh-TW`; `--format` accepts `text` or `json`. Doctor does not sync
dependencies, install tools, start/stop services, download models, infer with models, or change
`.env`. The one-time `uv sync` is environment preparation and writes the isolated CLI environment.

### Status and exit codes

`PASS`, `WARNING`, `FAIL`, `SKIPPED`, and `ERROR` describe each check. Unavailable optional services
are warnings. A required check that cannot be confirmed (for example, a required model while
Ollama is stopped) is `SKIPPED` and produces exit code 3.

| Code | Meaning |
| --- | --- |
| 0 | Every required check passed |
| 1 | A required item is confirmed missing or incompatible |
| 2 | A diagnostic execution error occurred |
| 3 | A required item remains unverified |

Priority is `2 > 1 > 3 > 0`. Optional warnings and skipped checks do not change the exit code.

### JSON schema 1.0

The JSON document contains `schema_version`, `platform`, `checks`, `summary`, and the computed
`exit_code`. `platform.supported`
is a Boolean. Check objects keep stable `check_id` values and contain `category`, `status`,
`detected_version`, `required_version`, `model_name`, `message_key`, `message_params`, `message`,
`recommendation`, and `required`.
`model_name` is always present and is `null` for non-model checks. Version requirements use a
consistent constraint (`>=20`, `==10.33.0`, and so on); unavailable detections are `null`.
The JSON contains no terminal color markup. Do not treat model-name presence as proof of chat,
embedding, or tool-calling capability.

Example:

```json
{
  "schema_version": "1.0",
  "platform": {"operating_system": "Darwin", "architecture": "arm64", "supported": true},
  "exit_code": 0,
  "checks": [{
    "check_id": "ollama.chat_model",
    "category": "provider",
    "status": "PASS",
    "detected_version": null,
    "required_version": null,
    "model_name": "llama3:latest",
    "message_key": "ollama.model.present",
    "message_params": {},
    "message": "Configured model name is present.",
    "recommendation": "",
    "required": true
  }],
  "summary": {"pass": 1, "warning": 0, "fail": 0, "skipped": 0, "error": 0}
}
```

### Settings and known limits

The doctor reads `apps/api/.env` and overlays the process environment using case-insensitive names.
It checks the model/provider defaults declared in `apps/api/src/config.py` without importing the
API or installing its dependencies. Its small read-only dotenv reader supports common `export`,
quoted values, comments, and `${NAME}` / `${NAME:-default}` expansion. As in the API's dotenv
parser, bare `$NAME` is left unchanged, and a defined empty variable remains empty rather than
selecting the fallback. It does not run
Pydantic validators or promise complete `python-dotenv` compatibility; API-specific type validation
and all other settings are outside this diagnostic subset. Secret values are never included in
results.

Frontend dependency checks resolve representative local workspace packages without installing
anything. API dependency checks use `PathFinder` against the existing API virtual environment and
do not import package code, evaluate `.pth` files, or prove transitive/runtime compatibility. The
Ollama URL must be HTTP(S) loopback; proxy use and redirects are disabled. Ollama tags confirm only
an exact normalized model name/tag match. `/health` is liveness only, and the dashboard/Ollama/API
checks do not establish full application readiness.

Use `-B` (or `PYTHONDONTWRITEBYTECODE=1`) for the doctor process and its API probe to prevent
`__pycache__` writes. Running `uv sync` is separate environment preparation and creates the CLI
virtual environment. The doctor does not remove or modify existing files.

Run tests with the prepared environment:

```sh
uv run --project tools/setup_cli --no-sync python -B -m unittest discover -s tools/setup_cli/tests -v
```

Windows/Linux CI exercises portable unit behavior only. Docker, cloud providers, other Ollama
compatibility checks, service lifecycle, model inference, and complete RAG readiness are out of
scope.

## 繁體中文

### 支援範圍與執行方式

目前診斷設定為 macOS Apple Silicon、本機部署與 Ollama。其他平台會被辨識為尚未支援；CI
在 Windows 與 Linux 執行測試只驗證可攜的程式邏輯，不代表完整平台支援。需要 Python 3.13 以上。

平台辨識使用 `setup_cli/core/interfaces.py` 中的 `PlatformAdapter` 契約。目前選擇器在 macOS
使用 Darwin adapter，其他系統則使用明確標示不支援的平台 adapter。新增平台設定時，需在
`setup_cli/platforms/` 新增 adapter，並更新 `setup_cli/platforms/__init__.py` 的選擇器；這個擴充點
本身不代表已支援 Windows、Linux 或 macOS Intel。工具命令與環境路徑仍需逐平台驗證。

在 repository 根目錄建立獨立的 Doctor 環境；它不會使用 API 虛擬環境：

```sh
uv sync --project tools/setup_cli --locked
```

以下指令以唯讀方式執行；`-B` 會避免本次執行寫入 Python bytecode：

```sh
uv run --project tools/setup_cli --no-sync python -B -m setup_cli.doctor --lang en
uv run --project tools/setup_cli --no-sync python -B -m setup_cli.doctor --lang zh-TW
uv run --project tools/setup_cli --no-sync python -B -m setup_cli.doctor --format json
uv run --project tools/setup_cli --no-sync python -B -m setup_cli.doctor --lang zh-TW --format json
uv run --project tools/setup_cli --no-sync python -B -m setup_cli.doctor --help
```

`--lang` 支援 `en`、`zh-TW`；`--format` 支援 `text`、`json`。Doctor 不會同步依賴、安裝工具、啟停服務、下載或推論模型，也不會修改 `.env`。第一次執行的 `uv sync` 是獨立環境準備步驟，會建立 CLI 虛擬環境。

### 診斷狀態與 Exit Code

診斷狀態為 `PASS`、`WARNING`、`FAIL`、`SKIPPED`、`ERROR`。未啟動的選用服務會顯示警告；必要項目無法確認時（例如 Ollama 未啟動，因而無法確認必要模型）會標示 `SKIPPED`，並回傳 Exit Code 3。

| Code | 意義 |
| --- | --- |
| 0 | 所有必要檢查均通過 |
| 1 | 已確認必要項目缺失或不相容 |
| 2 | 診斷執行發生錯誤 |
| 3 | 必要項目仍未完成驗證 |

判定優先順序為 `2 > 1 > 3 > 0`。選用項目的警告與略過不會單獨改變 Exit Code。

### JSON Schema 1.0

JSON 包含 `schema_version`、`platform`、`checks`、`summary` 與計算後的 `exit_code`。
`platform.supported` 是 Boolean。
診斷項目保留穩定的 `check_id`，包含 `category`、`status`、`detected_version`、
`required_version`、`model_name`、`message_key`、`message_params`、`message`、
`recommendation` 與 `required`。每項都會輸出
`model_name`；非模型檢查為 `null`。需求版本使用一致的條件格式（如 `>=20`、`==10.33.0`），
未能偵測的版本為 `null`。JSON 不含終端色彩標記。模型名稱存在不代表已驗證聊天、嵌入或工具呼叫能力。

範例：

```json
{
  "schema_version": "1.0",
  "platform": {"operating_system": "Darwin", "architecture": "arm64", "supported": true},
  "exit_code": 0,
  "checks": [{
    "check_id": "ollama.chat_model",
    "category": "provider",
    "status": "PASS",
    "detected_version": null,
    "required_version": null,
    "model_name": "llama3:latest",
    "message_key": "ollama.model.present",
    "message_params": {},
    "message": "設定的模型名稱存在。",
    "recommendation": "",
    "required": true
  }],
  "summary": {"pass": 1, "warning": 0, "fail": 0, "skipped": 0, "error": 0}
}
```

### 設定解析與已知限制

Doctor 讀取 `apps/api/.env`，並以不區分大小寫的環境變數覆寫檔案值。它參照
`apps/api/src/config.py` 中的模型與 provider 預設值，不匯入 API，也不安裝 API 依賴。唯讀 dotenv
解析器支援常見的 `export`、引號、註解與 `${NAME}`、`${NAME:-default}` 插值。與 API dotenv
解析器相同，單獨的 `$NAME` 不會展開；已定義但為空的變數也會維持空值，不套用 fallback。它不執行
Pydantic validators，也不宣稱完整相容 `python-dotenv`。API 專屬型別驗證及其他設定不在此診斷子集；
敏感設定值不會加入診斷結果。

前端依賴檢查只解析代表性的本機 workspace 套件，不安裝依賴。API 依賴檢查以 `PathFinder` 在既有
API 虛擬環境中查找套件，不匯入套件程式碼、不執行 `.pth` 檔，也不保證轉接依賴或執行階段相容性。
Ollama URL 僅接受 HTTP(S) loopback，停用 proxy 並拒絕 redirect。模型檢查只比對 Ollama tags 的正規化
模型名稱與 tag。`/health` 僅代表存活狀態；服務檢查不代表應用程式完整就緒。

使用 `-B`（或 `PYTHONDONTWRITEBYTECODE=1`）執行 Doctor 與 API 探測，避免產生 `__pycache__`。
`uv sync` 是另一個環境準備步驟，會建立 CLI 虛擬環境。Doctor 不會刪除或修改既有檔案。

使用已準備好的環境執行測試：

```sh
uv run --project tools/setup_cli --no-sync python -B -m unittest discover -s tools/setup_cli/tests -v
```

Windows/Linux CI 只驗證可攜的單元測試。Docker、雲端 provider、完整 Ollama 相容性、服務生命週期、
模型推論與完整 RAG 就緒狀態均不在本階段範圍。
