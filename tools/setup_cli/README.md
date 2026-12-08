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

The Python version check prefers the interpreter in `apps/api/.venv`, matching the API dependency
probe. It falls back to `python3` or `python` on `PATH` only when the API virtual environment is
absent. An existing but unusable API environment is reported as an error rather than masked by a
different Python. Doctor does not search for or download uv-managed Python installations.

The Node.js, Python, and pnpm checks retain prerelease suffixes in detected versions. Prerelease
builds do not satisfy the stable minimum or exact pnpm version requirement. Node.js version checks,
the pnpm version check, and frontend dependency probes run with the resolved repository root as
their working directory so project shims use the target project context; Corepack network access
remains disabled.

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

The doctor reads `apps/api/.env` and overlays the process environment using case-insensitive names.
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

Windows/Linux CI exercises portable unit behavior only. Docker, cloud providers, other Ollama
compatibility checks, service lifecycle, model inference, and complete RAG readiness are out of
scope.

### Setup architecture foundation

`setup_cli/installation/` contains UI-independent setup models, an `InstallerAdapter` contract, and
an `ExecutionContext`. The installer contract is separate from Doctor's read-only adapters and does
not accept arbitrary shell command strings. The context anchors relative paths at its repository
root and builds a fresh child-process environment with selected tools first; it does not mutate the
parent environment or working directory. `LocalDeployment` can receive this context so tool,
frontend, API-interpreter, and Ollama CLI probes inspect the same selected environment. Existing
Doctor CLI calls remain unchanged when no context is supplied.
An explicitly selected executable is guaranteed only for that direct invocation. PATH priority is
best effort for subprocesses launched by the selected tool and cannot guarantee which transitive
Node.js, pnpm, or other tool version it will select when versions conflict. Cross-tool conflict
management and isolated runtime PATHs are deferred to Phase 2.5.
Compared with the Phase 2.1 interface, `InstallerAdapter.execute()` also receives read-only results
from this run, an expiring per-action resource-registration callback, and progress/cancellation
contracts. Adapters must implement the current Protocol signature.

Bootstrap is expected to prepare the shared isolated `tools/setup_cli/.venv` for both Doctor and
Wizard before either is launched. It must not be triggered implicitly by Doctor. The API keeps its
separate `apps/api/.venv`. No `.setup/` runtime, cache, backup, or state directory is created by this
architecture foundation; future local runtime storage should be narrowly scoped there, and state
must not contain credentials. Installation Ready does not mean Runtime Ready.

The Wizard result model uses separate statuses (`SUCCESS`, `INCOMPLETE`, `FAILED`, `CANCELLED`) and
exit codes `0`, `2`, `1`, and `130`, respectively. Exit code `0` means required setup actions reached
Installation Ready; it does not assert that API or Dashboard services are running.
Executor status precedence is required-operation or cleanup failure (`FAILED`), then cancellation
(`CANCELLED`), then unsatisfied readiness conditions (`INCOMPLETE`), and finally verified readiness
(`SUCCESS`). An optional action failure alone does not fail Installation Ready if no required action
depends on it.
Action descriptions, message parameters, and known limitations are intended for non-sensitive,
user-facing display text only. Their types do not detect or redact secrets; callers must never put
credentials, raw `.env` contents, full subprocess output, or unfiltered exception text in them.
The Executor replaces adapter result text and exceptions with stable safe result keys. The current
models do not implement a general secret scrubber or persistent state store; future adapters and
serializers must still sanitize process output and logs before creating display metadata or saving it.

`ActionType.SKIP` means the plan intentionally omits an operation. `ActionStatus.SKIPPED` records an
operation that was considered but not run; a required skipped operation only satisfies readiness
when its associated checks are explicitly recorded as satisfied.
Actions that declare typed `verification_ids` require matching
`satisfied_verification_ids` on a successful result to satisfy readiness or a dependency. Typed
evidence on a skipped result does not replace a fresh successful verification or build.

### Installation planning foundation

`setup_cli.installation.planner.plan_installation(report, repo_root, options)` creates a typed plan
and structured `PlanIssue` values. It reads only repository version declarations (`package.json`,
optional `.nvmrc`, and `apps/api/pyproject.toml`); it does not read `.env`, run commands, or change
files or process state. It validates all 17 Doctor check IDs and emits no install operations for an
unsupported platform or malformed/ambiguous report. Confirmed non-secret facts are supplied through
`ConfigurationFacts`; unknown settings are not treated as valid. Quick mode plans missing required
tools but does not select Homebrew or authorize execution. Custom mode plans tool installation only
when `selected_installations` explicitly includes it. All actions still require plan approval;
sensitive operations also carry `ConfirmationType.INDIVIDUAL`.

Actions have stable IDs and deterministic topological order. A conditional Ollama download requires
a fresh successful `VERIFY` action whose model-specific outcome confirms absence; probe execution
success is separate from the model requirement being satisfied. `PlanningResult.is_executable` is a
derived gate that rejects empty, unsupported, or blocking plans, but it is not authorization. Every
mutation depends on platform and Bootstrap verification. The Executor checks this gate and
independently requires user approval. Temporary service cleanup is conditional on explicit ownership
evidence from this run and uses a completion dependency so later failure does not suppress cleanup.
These typed actions are consumed by the Executor; planning itself does not execute operations or
grant authorization. Bootstrap readiness is returned as typed evidence on its dedicated gate, so it
does not add a Doctor Check ID. Plans include Widget build/verification and final Installation Ready verification,
but do not claim Runtime Ready. The API and Dashboard services are optional and are never started.
When the caller confirms effective configuration is absent, the planner's defaults are chat model
`llama3`, embedding model `nomic-embed-text`, dimension `768` for that default embedding model, and
Ollama URL `http://localhost:11434`. A custom embedding selection does not inherit the default
dimension. Existing custom dimensions are retained; a dimension change needs an explicit target and
individual confirmation. Unknown configuration is never treated as missing. Existing settings and
model selections must be supplied as structured facts and are retained unless a separate explicit
configuration choice requests a change.
In Custom mode, creating missing configuration requires `configure_missing_settings=True`; otherwise
the plan remains previewable but blocked. Quick mode may propose that configuration step, still
requiring plan and individual operation confirmation. Ollama service and model verification actions
are tied to the effective loopback URL in configuration facts; an unknown endpoint blocks service and
model changes. Model and dimension verification precede temporary service cleanup, and final
verification relies on saved evidence rather than requiring the temporary service to remain online.

`setup_cli.installation.executor.execute_installation()` accepts a `PlanningResult`, a matching
`ExecutionContext`, an `InstallerAdapter`, and explicit `ExecutionAuthorization`. Plan approval is
bound to a deterministic fingerprint of that exact plan and its explicit selected tool paths and
PATH entries; changing those selections requires renewed approval. It is not a cryptographic
signature or proof of approver identity. A future installer may hand off a changed context only
through an explicit, separately approved flow; this phase does not implement that handoff. The
Executor validates the supported runtime platform, plan gates, dependencies, adapter capabilities,
and repository identity before calling an operation. It executes synchronously and does not parse
Doctor terminal output. Preflight checks required Doctor-check paths and typed Widget Bundle and
Embedding Dimension verification paths; a final action cannot substitute for omitted prerequisites.
Independent unsupported optional actions are reported as blocked without claiming they were met.
For this phase, Final Verification evidence sources use canonical action IDs
`ollama.service.verify`, `model.chat.final_verify`, `model.embedding.final_verify`,
`widget.build` or `widget.verify`, and `embedding.dimension.verify`. Preflight rejects ambiguous or
renamed required evidence sources before any operation runs. These IDs are an Executor contract,
not an authorization mechanism.

`InstallerAdapter.execute()` receives immutable `prior_results` from the current run only. Final
verification can use these safe historical results (for example, service/model verification before
temporary-service cleanup) without claiming that the stopped service is still online. Opaque
resource handles and prior-run evidence are not passed through this field.

An adapter must register an opaque handle immediately after this run acquires a temporary service,
before doing later fallible work. Cleanup receives only registered handles; a successful start result
alone does not establish ownership. Cancellation is cooperative. Callback failures stop further
progress reporting, and callback `KeyboardInterrupt` requests cancellation while allowing owned
cleanup to run. Cleanup receives an independent token so cancellation of ordinary work does not
cancel cleanup. Registration callbacks expire when the start action returns; if registration fails,
the adapter retains responsibility for the resource it has not transferred. Adapter exceptions and
display strings are replaced with stable safe result keys. A structured finalizer attempts cleanup
after ordinary exceptions and `KeyboardInterrupt`, but cannot guarantee cleanup after forced process
termination, a crash, or power loss.
This is not a system sandbox and this phase includes no real installer; future adapters remain
responsible for safe process execution, output handling, and promptly reporting resource ownership.

### Configuration manager foundation

`setup_cli.installation.configuration.ConfigurationManager` inspects only the context repository's
`apps/api/.env`, returns non-secret `ConfigurationFacts`, and creates a structured preview without
writing files or generating a JWT. It uses Doctor's parser for read-only interpretation, then
applies stricter editability checks before a write. The editable subset permits simple assignments,
comments, `export`, and safely closed quoted values. Malformed syntax, duplicate managed keys,
managed interpolation, and unsupported continuations block changes. Multiline values in unmanaged
fields may be preserved without being rewritten. A candidate edit is rejected if interpolation
changes any unmanaged effective value. This is intentionally narrower than full `python-dotenv`
compatibility.

API defaults in `apps/api/src/config.py` describe API behavior; Wizard defaults (`ollama`, `llama3`,
`nomic-embed-text`, 768 dimensions, and the loopback Ollama URL) apply only when preparing an
explicit new local Ollama profile. The manager does not treat API fallback providers as a user's
choice. Effective precedence is process environment, `.env`, then API defaults. The manager keeps a
private process-environment snapshot; if the live environment changes before an authorized action,
the action is blocked for reinspection. Environment values are never copied into the file. An
environment-provided JWT may satisfy the effective configuration but is not persisted.
The API enforces the 32-character JWT minimum at production startup; the Wizard uses that minimum
as a stronger setup safety requirement in every environment and also rejects the known placeholder.

Configuration writes are action handlers: an `InstallerAdapter` may call `execute_action()` only
after the Executor has authorized the matching plan, individual configuration action, and preview
snapshot binding. The manager retains a private canonical preview and target, so tampering with
public preview fields or reusing authorization from another snapshot cannot change the write.
BACKUP, CONFIGURE, and VERIFY are bound to their planned action identities; VERIFY compares the
effective settings with the authorized target rather than accepting generic validity.
Planner facts distinguish whether the `.env` file exists from whether its profile is complete.
Changes to an existing file include a dependent BACKUP action; a missing file does not receive a
synthetic backup, and a no-op does not create one. Model and dimension edits are represented by one
configuration change set followed by a configuration VERIFY and the separate typed dimension
verification. A model change requires an explicit dimension choice. An empty JWT is treated as
missing; an invalid JWT supplied by the process environment blocks repair because it would shadow
the file value.

The first configuration target is the local Ollama profile. Valid existing providers, models,
dimensions, endpoint and JWT are preserved; unsupported, invalid or ambiguous settings are blocked
instead of rewritten. A missing JWT is generated only during an authorized write with
`secrets.token_hex(32)`. Previews and results contain stable codes and safe field metadata, never
secret values or a whole-file diff. Replacing an invalid JWT requires an explicit preview and
individual action authorization. Embedding model or dimension changes carry index compatibility
warnings and do not trigger index deletion, migration, or model inference. A new custom embedding
model requires an explicit dimension; 768 applies only to the default `nomic-embed-text` pairing.
Configuration validation does not prove the model's real dimension.

For existing files, BACKUP creates a per-preview receipt tied to the repository, source snapshot,
BACKUP action and CONFIGURE action. CONFIGURE rechecks the backup path, type, mode, identity and
contents. Backups use random names under `.setup/backups/`; on POSIX the directories are 0700 and
files 0600, and existing directories are not chmodded. Git ignores backups and same-directory
`.env.setup-*` temporary files. A new config file is created without overwriting one that appeared
concurrently. Existing files use a same-directory temporary file and atomic replace, preserving or
tightening permissions. Failures before replace leave the original in place; a post-replace
verification failure reports that the file may already have changed and requires fresh inspection.
Snapshots and atomic replace reduce ordinary race hazards but cannot eliminate the final
check-to-replace race, guarantee power-loss durability, or defend against every hostile concurrent
filesystem operation. This is not a filesystem sandbox. Backups are retained, not automatically
removed.

Filesystem checks reject symlinked configuration/backup paths, non-regular configuration files and
hard-linked `.env` files, and compare a private file snapshot before backup and replacement. They
reduce accidental and common race hazards but are not a system sandbox or a guarantee against a
malicious concurrent writer, process crash, or power loss. This phase does not validate provider
credentials, probe actual model dimensions, migrate vector indexes, or provide full rollback.
Process environment values remain higher priority and are never copied as secrets into `.env`.

## 繁體中文

### 支援範圍與執行方式

目前診斷設定為 macOS Apple Silicon、本機部署與 Ollama。其他平台會被辨識為尚未支援；CI
在 Windows 與 Linux 執行測試只驗證可攜的程式邏輯，不代表完整平台支援。需要 Python 3.13 以上。

平台辨識使用 `setup_cli/core/interfaces.py` 中的 `PlatformAdapter` 契約。目前選擇器在 macOS
使用 Darwin adapter，其他系統則使用明確標示不支援的平台 adapter。新增平台設定時，需在
`setup_cli/platforms/` 新增 adapter，並更新 `setup_cli/platforms/__init__.py` 的選擇器；這個擴充點
本身不代表已支援 Windows、Linux 或 macOS Intel。工具命令與環境路徑仍需逐平台驗證。

Python 版本檢查會優先使用 `apps/api/.venv` 內的解譯器，與 API 依賴探測使用相同環境。只有 API
虛擬環境不存在時，才回退到 PATH 中的 `python3` 或 `python`。若虛擬環境存在但無法使用，Doctor
會回報錯誤，不會用其他 Python 掩蓋問題。Doctor 不搜尋或下載 uv 管理的 Python 安裝。

Node.js、Python 與 pnpm 診斷會保留偵測版本中的 prerelease 後綴；prerelease 不符合正式版最低
需求或 pnpm 的精確版本要求。Node.js 版本、pnpm 版本及前端依賴探測會以解析後的 repository root
作為工作目錄，使專案 shim 依目標專案環境執行；Corepack 網路存取仍維持停用。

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

Doctor 讀取 `apps/api/.env`，並以不區分大小寫的環境變數覆寫檔案值。它參照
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

Windows/Linux CI 只驗證可攜的單元測試。Docker、雲端 provider、完整 Ollama 相容性、服務生命週期、
模型推論與完整 RAG 就緒狀態均不在本階段範圍。

### Setup 架構基礎

`setup_cli/installation/` 提供與 UI 無關的安裝資料模型、`InstallerAdapter` 契約及
`ExecutionContext`。安裝介面與 Doctor 的唯讀 adapter 分離，也不接受任意 Shell 指令字串。
執行環境會以 repository root 錨定相對路徑，並建立新的子程序環境 mapping，讓選定工具優先；不會
修改父程序環境或工作目錄。`LocalDeployment` 可選擇注入此 context，讓工具、前端、API 解譯器與
Ollama CLI 探測使用同一組選定環境。未提供 context 時，既有 Doctor 呼叫方式維持不變。
明確選定的執行檔只保證直接呼叫該路徑；選定工具再透過 PATH 呼叫其他工具時，PATH 優先順序僅是盡力設定，
無法保證間接選到預期的 Node.js、pnpm 或其他版本。跨工具版本衝突及隔離 runtime PATH 管理留待 Phase 2.5。
相較 Phase 2.1，`InstallerAdapter.execute()` 也會接收本次執行的唯讀結果、會失效的逐操作資源登記 callback，
以及進度與取消契約；Adapter 必須實作目前 Protocol 簽章。

Bootstrap 預期先準備共用且隔離的 `tools/setup_cli/.venv`，供 Doctor 與 Wizard 使用；Doctor 不會
隱式觸發 Bootstrap。API 繼續使用獨立的 `apps/api/.venv`。本架構不會建立 `.setup/` runtime、cache、
backup 或 state 目錄；未來若需要本機 runtime 儲存，應限制在該範圍內，且狀態資料不得包含憑證。
Installation Ready 不代表 Runtime Ready。

Wizard 使用獨立的 `SUCCESS`、`INCOMPLETE`、`FAILED`、`CANCELLED` 狀態，對應 Exit Code 分別為
`0`、`2`、`1`、`130`。Exit Code `0` 表示必要安裝操作已達 Installation Ready，不代表 API 或 Dashboard
服務已啟動。
Executor 整體狀態優先順序為必要操作或清理失敗（`FAILED`）、取消（`CANCELLED`）、必要條件仍未滿足（`INCOMPLETE`），
最後才是驗證完成（`SUCCESS`）。單一非必要操作失敗不會自動使 Installation Ready 失敗；但若必要操作依賴它，後續操作會被阻擋。
操作說明、訊息參數及已知限制僅供存放非敏感、面向使用者的文字。型別本身不會偵測或遮蔽秘密；呼叫端不得
放入憑證、原始 `.env` 內容、完整子程序輸出或未篩選的例外文字。Executor 會將 Adapter 結果文字與例外轉為穩定的
安全結果鍵。目前資料模型不提供通用秘密清理器或持久化狀態儲存；未來 Adapter 與序列化程式仍須在建立顯示資料或保存前清理程序輸出與日誌。

`ActionType.SKIP` 表示計畫刻意省略某項操作。`ActionStatus.SKIPPED` 表示已考慮但沒有執行的操作；必要操作若被略過，
只有在其關聯檢查明確記錄為已滿足時，才可符合 Installation Ready 條件。
宣告 typed `verification_ids` 的操作，必須在成功結果提供相符的 `satisfied_verification_ids`，才能滿足必要條件或依賴；
SKIPPED 上的 typed evidence 不會取代新鮮成功的驗證或建置。

### 安裝計畫核心

`setup_cli.installation.planner.plan_installation(report, repo_root, options)` 會產生結構化計畫與
`PlanIssue`。它只讀取 repository 版本宣告（`package.json`、選用的 `.nvmrc`、
`apps/api/pyproject.toml`），不讀取 `.env`、不執行命令，也不修改檔案或程序狀態。Planner
會驗證 Doctor 的 17 個 Check ID；平台不支援或診斷資料缺漏、矛盾時，不會產生安裝操作。已確認的
非秘密設定資訊由 `ConfigurationFacts` 傳入；未知設定不會被當成有效。Quick 模式會規劃缺少的必要工具，
但不會自行選擇 Homebrew，也不代表已授權執行。Custom 模式只會在 `selected_installations` 明確包含工具時
規劃安裝。所有操作仍須經計畫確認；敏感操作另需 `ConfirmationType.INDIVIDUAL`。

操作使用穩定 ID，並依依賴關係產生確定順序。Ollama 模型下載必須依賴成功完成、針對相同模型的新鮮
`VERIFY` 探測，且證據明確指出模型不存在；探測成功與模型條件已滿足是不同語意。`PlanningResult.is_executable`
是衍生閘門，空計畫、不支援平台或有阻擋問題時會拒絕執行，但不代表已取得授權。每個變更操作都依賴
平台與 Bootstrap 驗證。Executor 會檢查此閘門，並另外要求使用者確認。暫時服務清理必須有本次流程
取得服務所有權的明確證據，並採用「依賴操作完成即可」的語意，避免後續失敗阻止清理。
這些型別操作由 Executor 消費；Planner 本身不會執行操作或授予執行權限。Bootstrap 就緒狀態由專屬閘門以
型別化證據回報，不會增加 Doctor Check ID。計畫包含 Widget 建置／驗證及
Installation Ready 最終驗證，但不宣稱 Runtime Ready。API 與 Dashboard 屬選用服務，規劃階段不會啟動。
呼叫端明確確認有效設定不存在時，預設聊天模型為 `llama3`、嵌入模型為 `nomic-embed-text`，該預設嵌入模型的
預設維度為 `768`，Ollama URL 為 `http://localhost:11434`。自訂嵌入模型不會套用預設維度；既有自訂維度會保留。
修改維度必須提供明確目標並要求個別確認。未知設定不會被視為缺失。既有設定及模型選擇須以結構化資訊傳入；
除非另外明確選擇修改設定，否則會保留原值。
Custom 模式只有在 `configure_missing_settings=True` 時才會規劃建立缺少的設定；否則保留預覽計畫並加入阻擋問題。
Quick 模式可以提出設定建立步驟，但仍須經計畫及個別操作確認。Ollama 服務與模型驗證會綁定設定中的有效 loopback URL；
端點未知時會阻止服務及模型變更。模型與維度驗證會排在暫時服務清理之前；最終驗證使用先前取得的證據，不要求暫時服務持續在線。

`setup_cli.installation.executor.execute_installation()` 接收 `PlanningResult`、Repository 相符的
`ExecutionContext`、`InstallerAdapter` 與明確的 `ExecutionAuthorization`。計畫授權綁定該份計畫及明確選定工具路徑、
PATH 項目的確定性指紋；替換選定路徑須重新取得授權。這不是密碼學簽章，也不證明核准者身分。未來 Installer
若要交接變更後的 context，必須採用明確且另行確認的流程；本階段尚未實作交接。Executor 會在呼叫操作前驗證
執行平台、必要 Doctor 檢查的操作路徑、Widget Bundle 與 Embedding Dimension 型別化驗證路徑、計畫閘門、依賴、
Adapter 能力及 Repository 身分，並以同步方式執行，不解析 Doctor 終端文字。獨立且不支援的非必要操作會明確標記阻擋，
不會被當成已滿足。

`InstallerAdapter.execute()` 可取得本次執行先前完成的唯讀 `prior_results`，供最終驗證使用清理前的服務／模型證據；
此欄位不包含不透明資源 handle 或前次執行的證據，也不能表示已停止的服務目前仍在線。
目前最終驗證使用標準 Action ID：`ollama.service.verify`、`model.chat.final_verify`、
`model.embedding.final_verify`、`widget.build` 或 `widget.verify`，以及 `embedding.dimension.verify`。
Preflight 會在任何操作前拒絕含糊或改名的必要證據來源。這是 Executor 契約，不是授權機制。

Adapter 在本次流程取得暫時服務後，必須立即登記不透明資源 handle，再執行其他可能失敗的工作。清理只會收到已登記的
handle；啟動操作回報成功本身不代表本次流程擁有服務。登記 callback 會在啟動操作返回時失效；若登記失敗，尚未移交的資源
仍由 Adapter 負責。一般操作取消不會取消使用獨立 token 的必要清理。進度 callback 發生錯誤後會停止後續回報；
callback 的 `KeyboardInterrupt` 會要求取消，同時仍會嘗試清理已擁有資源。Adapter 例外及顯示文字會轉為穩定且安全的結果鍵。
Executor 會在一般例外與 `KeyboardInterrupt` 後透過結構化清理嘗試釋放資源；程序強制終止、崩潰或斷電不在保證範圍內。
本階段不提供系統沙盒或真實安裝器；後續 Adapter 仍須負責安全執行程序、處理輸出並即時回報資源所有權。


### 設定管理器基礎

`setup_cli.installation.configuration.ConfigurationManager` 只檢查執行環境所指 Repository 的
`apps/api/.env`，回傳不含秘密的 `ConfigurationFacts`，並建立不寫檔、不生成 JWT 的結構化預覽。
唯讀解讀沿用 Doctor dotenv parser；寫入另採較嚴格子集：簡單指定、註解、`export` 與安全閉合的引號值。
格式錯誤、重複受管理欄位、受管理欄位插值與不支援的續行會阻擋修改。未受管理的多行值可保留但不重寫；若編輯改變
未受管理欄位的插值結果，也會阻擋。這不是完整 `python-dotenv` 相容實作。

`apps/api/src/config.py` 的 API 預設值描述 API 行為；Wizard 預設值（Ollama、`llama3`、`nomic-embed-text`、768 維及
loopback URL）只用於明確建立本機 Ollama profile，不會把 API fallback provider 當成使用者選擇。有效值優先順序為程序環境、
`.env`、API 預設值。管理器保存私有程序環境快照；授權操作前環境若改變，會要求重新檢查。程序環境值不會複製進檔案，
環境提供的 JWT 可滿足有效設定，但不會持久化。
API 只在 production 啟動時強制 JWT 至少 32 字元；Wizard 將此長度要求套用到所有環境，並額外拒絕已知佔位值，屬於較嚴格的安裝安全政策。

`InstallerAdapter` 只能在 Executor 核准相符計畫、個別設定操作及 Preview snapshot binding 後呼叫 `execute_action()`。
管理器保存私有 canonical Preview 與目標，公開 Preview 被竄改或重用其他 snapshot 的授權都不能改變寫入內容。
BACKUP、CONFIGURE、VERIFY 綁定計畫中的 Action 身分；VERIFY 會比對有效設定與授權目標，而不只看設定是否一般性有效。
Planner facts 會分別表示 `.env` 是否存在及設定是否完整。修改既有檔案時，計畫會加入依賴 CONFIGURE 的 BACKUP；檔案不存在時不建立虛假備份，No-op 也不建立備份。模型與維度變更會整合為單一設定變更組，後接設定 VERIFY 及獨立的 typed dimension VERIFY。變更嵌入模型必須明確選擇維度。空 JWT 視為缺少；若無效 JWT 由程序環境提供則阻擋修復，因為它會遮蔽檔案值。

首版設定目標為本機 Ollama。有效既有 Provider、模型、維度、端點及 JWT 會保留；不支援、無效或含糊的設定會被阻擋，
不會直接重寫。缺少 JWT 時只會在已授權寫入時使用 `secrets.token_hex(32)` 生成。預覽與結果只含穩定代碼及安全欄位摘要，
不含秘密或整檔 diff。替換無效 JWT 需要明確預覽與個別授權。Embedding 模型或維度變更會顯示索引相容性警告，不會刪除、遷移索引或執行模型推論。
新自訂模型須明確選擇維度；768 僅適用預設 `nomic-embed-text` 組合，設定驗證不代表真實模型維度已驗證。

修改既有檔案前，BACKUP 建立綁定 Repository、來源 snapshot、BACKUP 與 CONFIGURE Action 的 per-preview receipt；CONFIGURE 會重新確認備份路徑、類型、權限、身分及內容。
備份使用 `.setup/backups/` 下隨機檔名；POSIX 目錄權限 0700、檔案 0600，不任意 chmod 既有目錄。Git 忽略備份及同目錄 `.env.setup-*` 暫存檔。
新檔以不覆蓋同時建立檔案的方式建立；既有檔案使用同目錄暫存檔及原子替換，保留或收緊權限。替換前失敗保留原檔；替換後驗證失敗會明確表示檔案可能已變更並要求重新檢查。
快照與原子替換可降低一般競爭風險，但無法消除最後檢查與替換間的競爭、不保證斷電耐久性，也不是檔案系統沙盒。備份會保留，不自動刪除。

檔案檢查會拒絕設定檔或備份路徑的 symlink、非一般設定檔及 hard link，並在備份與替換前比對私有檔案快照。
這些檢查可降低常見意外與競爭風險，但不是系統沙盒，也不能保證抵抗惡意並行寫入、程序崩潰或斷電。
本階段不驗證 Provider 憑證、不探測實際模型維度、不遷移向量索引，也不提供完整回復機制。程序環境仍優先於 `.env`，
且其中的秘密不會複製到設定檔。
