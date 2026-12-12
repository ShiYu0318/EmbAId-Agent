# Environment Doctor / 環境診斷工具

## English

### Scope and use

The currently supported diagnostic profiles are:

- **macOS Apple Silicon** (`Darwin`, `arm64`), Local deployment, and Ollama
- **Native Windows 10 / Windows 11 (64-bit x64)** (`Windows`, `release` `10` or `11`, `AMD64` / `x86_64`, 64-bit Python), Local deployment, and Ollama

Other platforms—including Linux, WSL (which reports `Linux` and is not treated as native Windows),
macOS Intel, Windows 7/8/8.1, Windows Server, 32-bit Windows/Python, and Windows on ARM
(`arm64`)—are detected as outside the supported scope. Linux CI tests validate platform-independent
code only and do not claim Linux support. Python 3.13 or newer is required.

Platform identification follows the `PlatformAdapter` contract in `setup_cli/core/interfaces.py`.
The selector uses `DarwinPlatformAdapter` on macOS, `WindowsPlatformAdapter` on native Windows, and
`UnsupportedPlatformAdapter` elsewhere. Adding another platform profile requires an adapter under
`setup_cli/platforms/` and an update to `setup_cli/platforms/__init__.py`.

On Windows, `tool.homebrew` is preserved as part of the 17 stable diagnostic check IDs and is
reported as `SKIPPED` (`required: false`) rather than `WARNING`, so it does not affect the exit
code.

The Python version check prefers the interpreter in `apps/api/.venv` (`bin/python` on Unix,
`Scripts/python.exe` on Windows), matching the API dependency probe. It falls back to `PATH` only
when the API virtual environment is absent (`python3` then `python` on Unix; `python`, `python3`,
then Windows Python Launcher `py` on Windows, skipping uninstalled Microsoft Store App Execution
Alias stubs when a real interpreter is available). An existing but unusable API environment is
reported as an error rather than masked by a different Python. Doctor does not search for or
download uv-managed Python installations.

The Node.js, Python, and pnpm checks retain prerelease suffixes in detected versions. Prerelease
builds do not satisfy the stable minimum or exact pnpm version requirement. Node.js version checks,
the pnpm version check, and frontend dependency probes run with the resolved repository root as
their working directory so project shims (including Windows `.cmd` wrappers resolved via `PATHEXT`)
use the target project context; Corepack network access remains disabled.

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

`--lang` accepts `en` or `zh-TW`; `--format` accepts `text` or `json`. Doctor itself does not
actively modify project files, install tools, sync dependencies, download models, or start/stop
services. The one-time `uv sync` is separate environment preparation and writes the isolated CLI
environment. Python startup and external executables may have their own side effects; Doctor is not
a system sandbox and cannot guarantee that the whole system remains unchanged.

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

The doctor reads `apps/api/.env` (supporting both LF/CRLF line endings and optional UTF-8 BOM) and
overlays the process environment using case-insensitive names.
It checks the model/provider defaults declared in `apps/api/src/config.py` without importing the
API or installing its dependencies. Its small read-only dotenv reader supports common `export`,
quoted values, comments, and `${NAME}` / `${NAME:-default}` expansion. As in the API's dotenv
parser, bare `$NAME` is left unchanged, and a defined empty variable remains empty rather than
selecting the fallback. For known API settings, a parsed value beginning with `#` maps to the
literal field default, matching the relevant `_clean_env_strings()` behavior without importing or
initializing API Settings. Doctor does not run the remaining Pydantic validators or promise
complete `python-dotenv` compatibility; API-specific type validation and all other settings are
outside this diagnostic subset. Secret values are never included in results.

Frontend dependency checks resolve representative local workspace packages without installing
anything. API dependency checks use `PathFinder` against the existing API virtual environment and
restrict Unix package discovery to the selected interpreter's Python major/minor site-packages (or
the Windows venv `Lib/site-packages` directory). They do not import package code, evaluate `.pth`
files, or prove transitive/runtime compatibility. They report missing dependencies only after a
completed probe confirms them; probe execution failures are reported as errors. The
Ollama URL must be HTTP(S) loopback; proxy use and redirects are disabled. Ollama tags confirm only
an exact normalized model name/tag match. `/health` is liveness only, and the dashboard/Ollama/API
checks do not establish full application readiness.

Use `-B` (or `PYTHONDONTWRITEBYTECODE=1`) for the doctor process and its API probe to prevent
`__pycache__` writes by those Python processes. This does not sandbox Python startup or external
executables. Running `uv sync` is separate environment preparation and creates the CLI virtual
environment.

Run tests with the prepared environment:

```sh
uv run --project tools/setup_cli --no-sync python -B -m unittest discover -s tools/setup_cli/tests -v
```

Linux CI exercises portable unit behavior only. WSL, Windows on ARM, Windows Server, 32-bit
Windows/Python, Docker, cloud providers, other Ollama compatibility checks, service lifecycle, model
inference, and complete RAG readiness are out of scope.

## 繁體中文

### 支援範圍與執行方式

目前正式支援的診斷範圍為：

- **macOS Apple Silicon**（`Darwin`、`arm64`）、本機部署與 Ollama
- **原生 Windows 10 / Windows 11（64 位元 x64）**（`Windows`、版本 `10` 或 `11`、`AMD64` / `x86_64`、64 位元 Python）、本機部署與 Ollama

其餘平台——包含 Linux、WSL（在 WSL 中回報為 `Linux`，不視為原生 Windows）、macOS Intel、
Windows 7/8/8.1、Windows Server、32 位元 Windows/Python 與 Windows on ARM（`arm64`）——皆會
被辨識為不在支援範圍內。Linux CI 僅驗證可攜的程式邏輯，不代表 Linux 平台支援。需要 Python 3.13 以上。

平台辨識使用 `setup_cli/core/interfaces.py` 中的 `PlatformAdapter` 契約。目前選擇器在 macOS
使用 `DarwinPlatformAdapter`，在原生 Windows 使用 `WindowsPlatformAdapter`，其他系統則使用
`UnsupportedPlatformAdapter`。新增其他平台設定時，需在 `setup_cli/platforms/` 新增 adapter 並
更新 `setup_cli/platforms/__init__.py`。

在 Windows 上，`tool.homebrew` 會保留在既有的 17 個穩定 Check ID 中，並回報為 `SKIPPED`
（`required: false`）而非 `WARNING`，不影響 Exit Code。

Python 版本檢查會優先使用 `apps/api/.venv` 內的解譯器（Unix 為 `bin/python`、Windows 為
`Scripts/python.exe`），與 API 依賴探測使用相同環境。只有 API 虛擬環境不存在時，才回退到
PATH（Unix 為 `python3` / `python`；Windows 依序為 `python`、`python3`、Windows Python
Launcher `py`，並在有可用解譯器時避開未安裝的 Microsoft Store App Execution Alias 佔位檔）。
若虛擬環境存在但無法使用，Doctor 會回報錯誤，不會用其他 Python 掩蓋問題。Doctor 不搜尋或下載
uv 管理的 Python 安裝。

Node.js、Python 與 pnpm 診斷會保留偵測版本中的 prerelease 後綴；prerelease 不符合正式版最低
需求或 pnpm 的精確版本要求。Node.js 版本、pnpm 版本及前端依賴探測會以解析後的 repository root
作為工作目錄，使專案 shim（包含 Windows 透過 `PATHEXT` 解析的 `.cmd` 包裝器）依目標專案環境執
行；Corepack 網路存取仍維持停用。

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

`--lang` 支援 `en`、`zh-TW`；`--format` 支援 `text`、`json`。Doctor 本身不會主動修改專案檔案、安裝工具、同步依賴、下載模型或啟停服務，也不會修改 `.env`。第一次執行的 `uv sync` 是獨立環境準備步驟，會建立 CLI 虛擬環境。Python 啟動環境與外部執行檔可能有自身副作用；Doctor 不是系統沙盒，無法保證整個系統完全沒有副作用。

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

Doctor 讀取 `apps/api/.env`（相容 LF/CRLF 換行與選用的 UTF-8 BOM），並以不區分大小寫的環境變數覆寫檔案值。它參照
`apps/api/src/config.py` 中的模型與 provider 預設值，不匯入 API，也不安裝 API 依賴。唯讀 dotenv
解析器支援常見的 `export`、引號、註解與 `${NAME}`、`${NAME:-default}` 插值。與 API dotenv
解析器相同，單獨的 `$NAME` 不會展開；已定義但為空的變數也會維持空值，不套用 fallback。對已知 API
設定，解析後以 `#` 開頭的值會採用欄位字面預設值，符合 `_clean_env_strings()` 的相關行為，但不匯入
或初始化 API Settings。Doctor 不執行其餘 Pydantic validators，也不宣稱完整相容 `python-dotenv`。
API 專屬型別驗證及其他設定不在此診斷子集；
敏感設定值不會加入診斷結果。

前端依賴檢查只解析代表性的本機 workspace 套件，不安裝依賴。API 依賴檢查以 `PathFinder` 在既有
API 虛擬環境中查找套件；Unix 僅搜尋所選解譯器相同 Python 主次版本的 site-packages，Windows 使用
venv 的 `Lib/site-packages`。它不匯入套件程式碼、不執行 `.pth` 檔，也不保證轉接依賴或執行階段相容性。
只有探測正常完成並確認套件缺失時才回報依賴缺失；探測執行失敗會回報錯誤。
Ollama URL 僅接受 HTTP(S) loopback，停用 proxy 並拒絕 redirect。模型檢查只比對 Ollama tags 的正規化
模型名稱與 tag。`/health` 僅代表存活狀態；服務檢查不代表應用程式完整就緒。

使用 `-B`（或 `PYTHONDONTWRITEBYTECODE=1`）執行 Doctor 與 API 探測，避免這些 Python 程序寫入
`__pycache__`。這不會將 Python 啟動環境或外部執行檔限制在沙盒中。`uv sync` 是另一個環境準備步驟，
會建立 CLI 虛擬環境。

使用已準備好的環境執行測試：

```sh
uv run --project tools/setup_cli --no-sync python -B -m unittest discover -s tools/setup_cli/tests -v
```

Linux CI 只驗證可攜的單元測試。WSL、Windows on ARM、Windows Server、32 位元 Windows/Python、
Docker、雲端 provider、完整 Ollama 相容性、服務生命週期、模型推論與完整 RAG 就緒狀態均不在本階段範圍。
