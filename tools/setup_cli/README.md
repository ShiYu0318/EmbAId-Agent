# Environment Doctor, Setup Wizard & Interactive Launcher / 環境診斷、安裝精靈與互動式 Launcher

## English

### Scope and use

The currently supported diagnostic profiles are:

- **macOS Apple Silicon** (`Darwin`, `arm64`), Local deployment, and Ollama
- **Native Windows 10 / Windows 11 (64-bit x64)** (`Windows`, `release` `10` or `11`, `AMD64` / `x86_64`, 64-bit Python), Local deployment, and Ollama
- **Native Debian 12 / 13 and Ubuntu 22.04 / 24.04 LTS (64-bit x86_64)** (`Linux`, `os-release` `ID` `debian` with `VERSION_ID` `12`/`13` or `ubuntu` with `VERSION_ID` `22.04`/`24.04`, `x86_64` / `amd64`, 64-bit Python, excluding WSL), Local deployment, and Ollama

Other platforms—including WSL (detected via kernel release, WSL environment variables, or
`/proc/version`, and treated as unsupported rather than native Linux or Windows), other Linux
distributions or releases (such as non-LTS Ubuntu, older Debian/Ubuntu, Debian testing/sid, Fedora,
Arch, Alpine, or derivatives), Linux ARM (`aarch64`), 32-bit Linux/Python, macOS Intel, Windows
7/8/8.1, Windows Server, 32-bit Windows/Python, and Windows on ARM (`arm64`)—are detected as outside
the supported scope. Python 3.13 or newer is required.

Platform identification follows the `PlatformAdapter` contract in `setup_cli/core/interfaces.py`.
The selector uses `DarwinPlatformAdapter` on macOS, `WindowsPlatformAdapter` on native Windows,
`LinuxPlatformAdapter` on Linux, and `UnsupportedPlatformAdapter` elsewhere. Adding another platform
profile requires an adapter under `setup_cli/platforms/` and an update to
`setup_cli/platforms/__init__.py`.

Environment Doctor and Setup Wizard have distinct support scopes:
- **Environment Doctor** supports macOS Apple Silicon, native Windows 10/11 (64-bit x64), and native Debian 12/13 or Ubuntu 22.04/24.04 LTS (64-bit x86_64).
- **Bootstrap & Setup Wizard** support **macOS Apple Silicon** (`MacOSInstallerAdapter`), **native Debian 12/13 or Ubuntu 22.04/24.04 LTS (64-bit x86_64, non-WSL)** (`LinuxInstallerAdapter`), and **native Windows 10/11 (64-bit x64, non-WSL)** (`WindowsInstallerAdapter`), selected through `setup_cli.installation.factory.default_installer_adapter`. Other platforms—including WSL, Windows Server, Windows on ARM (`arm64`), 32-bit Windows/Python, unsupported Linux distributions/architectures, and macOS Intel—are blocked by the Planner, Executor, and `UnsupportedInstallerAdapter`.

On Windows and Linux, `tool.homebrew` is preserved as part of the 17 stable diagnostic check IDs and
is reported as `SKIPPED` (`required: false`) rather than `WARNING`, so it does not affect the exit
code.

The Python version check prefers the interpreter in `apps/api/.venv` (`bin/python` or `bin/python3`
on Unix, `Scripts/python.exe` on Windows), matching the API dependency probe. It falls back to
`PATH` only when the API virtual environment is absent (`python3` then `python` on Unix; `python`,
`python3`, then Windows Python Launcher `py` on Windows, skipping uninstalled Microsoft Store App
Execution Alias stubs when a real interpreter is available). An existing but unusable API
environment (including a broken symlink) is reported as an error rather than masked by a different
Python. Before executing an API venv interpreter on macOS, Doctor checks whether its resolved target
is Apple's `/usr/bin/python3` developer-tools shim; missing or unknown developer-tool readiness
blocks the probe without invoking that interpreter. Doctor does not search for or download
uv-managed Python installations.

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
restrict discovery to the venv `site-packages` directories the selected interpreter uses by default.
That layout can include `lib` / `lib64` on Unix or `Lib/site-packages` on Windows. Symlinked
directories are deduplicated. The checks do not import package code, evaluate `.pth`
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

WSL, unsupported Linux distributions/architectures, Windows on ARM, Windows Server, 32-bit
Linux/Windows/Python, Docker, cloud providers, other Ollama compatibility checks, service lifecycle,
model inference, and complete RAG readiness are out of scope. On Linux, real-host verification has
been performed on Ubuntu 24.04 LTS (`x86_64`); Debian 12/13 and Ubuntu 22.04 LTS detection is
validated through unit tests.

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
`qwen3.5:4b`, embedding model `nomic-embed-text`, dimension `768` for that default embedding model, and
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
signature or proof of approver identity. Phase 2.5 supports action-scoped context updates after a
successful install or API sync; updates are limited to the tool produced by that action and do not
replace the original plan authorization. The Executor validates the supported runtime platform,
plan gates, dependencies, adapter capabilities,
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
This is not a system sandbox. The Phase 2.5 macOS adapter is limited to the documented tool,
dependency, Widget, and configuration actions; later adapters remain responsible for safe process
execution, output handling, and promptly reporting resource ownership.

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

API defaults in `apps/api/src/config.py` describe API behavior; Wizard defaults (`ollama`, `qwen3.5:4b`,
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

### macOS installer adapter (Phase 2.5)

`setup_cli.installation.macos.MacOSInstallerAdapter` is a UI-independent `InstallerAdapter` for the
macOS Apple Silicon local setup profile. `InstallationCommandRunner` uses fixed argument vectors
with `shell=False`, confines working directories to the repository, creates a curated child
environment, and uses non-blocking POSIX pipe readers with a 64 KiB capture cap per stream while
continuing to drain excess output. On timeout or cooperative cancellation it sends bounded TERM,
then KILL if the invocation's process group remains. Its runtime deadline begins immediately before
process creation; tool install and dependency sync actions use a two-hour limit, Widget build uses
30 minutes, and the Homebrew prefix query uses 15 seconds. Long operations emit elapsed-time
heartbeats only; transfer amount, speed and ETA stay unknown. It does not expose raw command output
or exception strings in results. Descendants that escape the created session cannot be guaranteed
to stop, and process-group checks cannot eliminate every PID/PGID reuse race. This is not a system
sandbox.

Supported action families are platform and shared CLI Bootstrap verification; tool reuse,
verification, and selected installation routes for Node.js, pnpm, uv, and API Python; frozen
frontend/API dependency sync and verification; the Widget-only build and artifact verification;
and authorized Configuration Manager reuse, backup, configure, and verify actions. Frontend sync
runs `pnpm install --frozen-lockfile` at the repository root. API sync runs
`uv sync --frozen --extra dev` in `apps/api`, then validates the API venv and dependencies. Widget
build runs only `pnpm --filter @embaid/widget build` and requires a non-empty regular
`apps/widget/dist/widget.js`, the artifact consumed by the API.

Homebrew is optional and is never bootstrapped by this adapter. Node.js, uv, and API Python installs
use an already available Homebrew formula route, which changes the existing Homebrew prefix and is
reachable only through the separately authorized install action. A `brew install` may also add or
upgrade formula dependencies inside that prefix. The adapter does not install
Command Line Tools, invoke `sudo`, or edit shell profiles. If Homebrew is unavailable, these
install routes fail closed. pnpm is installed at the exact repository `packageManager` pin into the
ignored `.setup/runtimes/pnpm` directory using the selected Node.js runtime and the pinned package
version. Existing compatible tools are reused; `.nvmrc` is a preference, while `engines.node` and
the exact pnpm pin are requirements. No minimum uv version is invented. Corepack network access
stays disabled; the pnpm route invokes a recognized npm JavaScript entry point with the selected
Node.js executable, a fixed public registry, and package scripts disabled. Unsupported or ambiguous
entry points fail closed. A major-only `.nvmrc` preference selects the matching Homebrew `node@N`
formula when installation is needed; the adapter does not silently switch formulas if unavailable.

The pnpm install route creates separate empty user and global npm config files in a private
temporary directory. If directory identity cannot be established after creation, the adapter reports
cleanup uncertainty, preserves the unverified resource, and does not run npm. It never recursively
deletes an unverified path.

After successful tool REUSE, VERIFY, or INSTALL, the adapter may return an action-scoped
`ExecutionContextUpdate` only with matching successful tool-check evidence. The Executor validates
the action, tool identity, status, and evidence before creating a new immutable context for later
actions. REUSE and VERIFY cannot replace an already selected executable; API Python handoffs must
belong to this repository's `apps/api/.venv` when that venv is selected. Global PATH, process
environment, and CWD are not changed. Selected paths govern direct invocations. PATH ordering for
transitive subprocesses remains best effort and is not a runtime isolation guarantee. The handoff
does not replace the original plan authorization. Repository tool requirements are parsed once by
a shared read-only parser and rechecked from each planned tool or dependency action before it runs.
The effective immutable context is scoped to one Executor run; carrying it into a later diagnosis or
run is an Orchestrator responsibility. Configuration actions additionally require the adapter's
saved plan, initial context, preview snapshot, and authorization to match the Executor invocation;
tool handoffs do not change that original binding.
Tool/check evidence is action-specific: a passing command or generic action status cannot provide
unrelated Doctor checks or typed Widget evidence. The Widget build checks its output path before
running; existing symlinks and non-regular artifacts are rejected. API sync is pinned to this
repository's `apps/api/.venv` and checks existing `bin`, `lib`, and versioned `site-packages`
directories before and after mutation. These checks reduce accidental external writes but are not a
complete defense against a hostile concurrent filesystem actor.

### Ollama preparation (Phase 2.6)

The macOS Apple Silicon adapter reuses an explicitly selected, version-probed Ollama CLI or can
install the `ollama` Homebrew formula through the individually confirmed `ollama.install` action.
It does not bootstrap Homebrew or Command Line Tools, invoke `sudo`, or install the GUI application.
Homebrew can update shared formula dependencies in its prefix; that side effect is part of the
individually confirmed installation route. A temporary local server can only be started for a plain
HTTP endpoint at the root path; an existing HTTPS or path-based loopback endpoint can be probed and
reused, but is not silently substituted for a local server target. Commands run without an
interactive terminal; if Homebrew requires interactive input or elevated privileges, the operation
fails safely instead of prompting for a password or invoking `sudo`.
The selected executable is handed to later actions through the existing action-scoped immutable
ExecutionContext update. No global PATH or shell profile is changed.

Service checks use the Configuration Manager's loopback endpoint with proxies and redirects
disabled, bounded HTTP responses, and request timeouts. A temporary `ollama serve` process is
started only when the endpoint is confirmed unavailable and has an explicit supported HTTP port.
An omitted HTTP port remains port 80 for probing and is never rewritten to Ollama's default port.
`localhost` is normalized to the validator's fixed IPv4 loopback address. Readiness requires both a
live child and a matching listener reported by macOS `lsof`; otherwise ownership cannot be
confirmed and the action fails closed. Its opaque process-group handle is registered with the
Executor before readiness polling; cleanup stops only that registered process. An already healthy
service is reused and never claimed or stopped. The process is not installed as a LaunchAgent or
persistent service. Executor cleanup is attempted after failures and cancellation; an HTTP client
disconnect cannot guarantee that Ollama has stopped its own background pull work.

Model presence is checked by exact Ollama model identity (only an omitted `:latest` tag is
normalized); malformed model lists are probe errors, while a valid empty list is a confirmed
missing result. A download requires a fresh MISSING probe and individual action approval, then the
target is rechecked before and after Ollama's streaming pull API. If the pre-pull recheck finds the
model, the action is a verified conditional skip, not a claim that a pull happened. Pull parsing is
incremental with a 64 KiB maximum NDJSON record and bounded event count rather than a cumulative
8 MiB body cap. It requires a terminal `status: success` event followed only by blank records and a
clean stream EOF. It uses a 10 second connection/open timeout, a 120 second socket read-idle limit,
a 0.1 second cancellation poll, and a 6 hour cooperative overall deadline. A bounded reader consumes
the `http.client` response; the standard library decodes HTTP chunk framing before NDJSON parsing.
The client never retries a pull POST. Cancellation shuts down only this request socket and joins the
reader with bounded waits; an unresponsive transport is reported as cleanup failure. Connection,
idle-read, and overall timeouts have distinct failure outcomes. These are client-side limits, not
strict wall-clock guarantees for DNS/connect or remote server work. Pull events produce
rate-limited elapsed-time heartbeats only: per-layer totals do not provide a stable whole-model
denominator. Cancellation is checked between bounded reads and closes the client response, but
cannot prove that Ollama stopped server-side background work. Embedding dimension is measured
through the actual `/api/embed` response, checks an optional returned model identity, and compares
the vector length to the selected configuration; no model-name heuristic or assumed universal
dimension is used.

The final installation gate re-inspects effective configuration (the run's injected environment
snapshot, or the current process environment when the manager was created for the live process),
checks the full Ollama provider/model/dimension/endpoint target and JWT validity, verifies a complete
unique Doctor report for the current macOS ARM64 host, and rechecks the Widget artifact. Same-run
canonical service/model probes and the actual dimension verification are required. Historical
offline service/model evidence is accepted only when this run registered ownership and successfully
stopped that temporary service; a reused service is checked live and is never stopped. API and
Frontend runtime services are not Installation Ready requirements. The gate does not restart a
cleaned service or claim Runtime Ready. HTTP cancellation closes this client's request and has
bounded reader cleanup, but cannot prove server-side pull work stopped. Integration tests use fake
Ollama/processes and temporary repositories; real HTTP transport is exercised only against an
isolated localhost test server. The recorded littleMac acceptance reached Installation Ready and
included real dependency synchronization, Widget build/verification, model download and embedding
dimension checks; those observations are summarized in “Manual acceptance status and limits.” They
do not establish a one-pass clean install of the final revision. Homebrew bootstrap remains
unsupported.

### Installation Wizard CLI (Phase 2.7)

Run the interactive Wizard from the prepared CLI environment:

```sh
# macOS / Linux
tools/setup_cli/.venv/bin/python -B -m setup_cli.wizard
tools/setup_cli/.venv/bin/python -B -m setup_cli.wizard --lang zh-TW --mode custom
tools/setup_cli/.venv/bin/python -B -m setup_cli.wizard --mode quick --dry-run
```

```powershell
# Windows (PowerShell)
tools\setup_cli\.venv\Scripts\python.exe -X utf8 -B -m setup_cli.wizard
tools\setup_cli\.venv\Scripts\python.exe -X utf8 -B -m setup_cli.wizard --lang zh-TW --mode custom
tools\setup_cli\.venv\Scripts\python.exe -X utf8 -B -m setup_cli.wizard --mode quick --dry-run
```

The CLI also accepts `--lang en`, `--mode quick|custom`, `--verbose`, `--root PATH`, and `--help`.
Repository discovery is anchored to the Wizard module's resolved repository, not the caller's
working directory. An explicit `--root` must be absolute, have the EmbAId-Agent project identity,
and contain regular manifests for the root, setup CLI and API plus the expected application
directories. A `.git` directory is not required. Help only parses arguments. A non-interactive
terminal cannot authorize an installation; a non-interactive Quick dry run uses English and safe
defaults, while Custom dry run requires an interactive terminal and is otherwise refused.

The UI uses Rich for tables and progress display and Rich's terminal input for prompts; Questionary
is not declared or required. Bootstrap readiness checks Python 3.13+, the active
`tools/setup_cli/.venv` identity, and that Rich Console can be imported and instantiated. The Wizard does not install Python packages or
bootstrap Homebrew/Command Line Tools. If the prepared CLI runtime is unavailable, prepare it using
the documented `uv sync --project tools/setup_cli --locked` step before running the Wizard.

Quick mode uses current Doctor and Configuration Manager facts to propose the minimum plan,
including local Ollama configuration and the guarded temporary-service path when appropriate.
Custom mode asks only about currently relevant missing tools, repairable version mismatches,
settings and independently selectable chat model, embedding model or dimension changes. Neither
mode grants authorization. The Wizard displays the Planner's actions, dependencies, conditions,
blocking issues, safe configuration preview, index compatibility warnings and individual approval
requirements before asking for approval. Configuration Preview values exclude JWT contents; an
authorized configuration action generates a missing JWT only when it executes. Refusing a required
unconditional individual approval prevents execution from starting. Refusing a conditional model
download does not block a fresh PRESENT result: the download is skipped and verification continues.
If the fresh probe reports MISSING without download authorization, the download and its required
dependents are blocked. UNKNOWN or ERROR never authorizes a download.

`--dry-run` permits diagnostics, configuration inspection, planning and a safe preview, but creates
no execution authorization and does not call the Executor. It returns `INCOMPLETE` / exit code 2
because no installation was performed, even when the proposed plan is structurally executable.
Normal exit codes follow `WizardExitCode`: success 0, failed 1, incomplete 2, cancelled 130.
Installation Ready does not mean Runtime Ready; the Wizard does not start API, Dashboard or a
permanent Ollama service.

Progress is action-scoped. A determinate bar appears only when an action provides a valid completed
and total pair; otherwise the UI shows an elapsed-time spinner. It does not invent ETA, speed,
overall installation percentage, or Ollama whole-model percentage. Results show final status and
exit code, Installation Ready, per-action terminal states, safe error codes, cleanup outcome and
limitations. Ctrl+C is passed through the Executor cancellation token so owned temporary resources
still receive cleanup. Rendering errors do not rewrite an Executor result. A failed or incomplete run
can offer re-diagnosis; accepting it creates a new report, plan, configuration preview and
authorization. Cleanup uncertainty (including process or Ollama stream cleanup errors) blocks
normal retry and asks the user to resolve the leftover resource first. Retry confirmation must be
explicit. Only validated Context handoffs are retained inside the current Orchestrator run;
executable paths are rechecked immediately before re-diagnosis. No global PATH, CWD or environment
changes are made.

### Linux installer adapter

`setup_cli.installation.linux.LinuxInstallerAdapter` implements `InstallerAdapter` for native
Debian 12/13 and Ubuntu 22.04/24.04 LTS (`x86_64`, 64-bit Python, excluding WSL), matching the
Linux Environment Doctor profile. It reuses the shared `ExecutionContext`, Planner, Executor,
`ConfigurationManager`, `OllamaHTTPClient`, npm-isolated `pnpm` installer, dependency sync, and
Widget build verification while isolating all Linux-specific behavior:

- **No Homebrew or `sudo`**: `tool.homebrew` is skipped (`homebrew.skip`), `homebrew.*` actions are
  rejected by the adapter, and no `sudo` or system package manager (`apt`) mutations are performed.
- **Repository-local, user-owned runtimes under `.setup/`**:
  - `uv`: reuses PATH or `.setup/bootstrap-uv/uv` / `.setup/runtimes/uv/uv`; when missing,
    downloads the pinned official Astral `uv-x86_64-unknown-linux-gnu.tar.gz` release over HTTPS
    (`curl -q` with curlrc disabled), verifies SHA-256 and archive member safety, and stores it in
    `.setup/runtimes/uv/uv`.
  - `api_python`: reuses `apps/api/.venv` or a compatible Python >= 3.13 (including Bootstrap's
    verified handoff); when missing or incompatible (for example Ubuntu 22.04/24.04 system Python
    3.10/3.12 under PEP 668), uses verified `uv python install` into `.setup/python/` without
    modifying system Python or global site-packages. `api.sync` validates `apps/api/.venv`
    including standard Linux `lib64 -> lib` symlinks.
  - `node`: reuses compatible PATH or `.setup/runtimes/node/bin/node`; when missing, downloads the
    pinned official Node.js Linux x64 `.tar.gz` release matching `.nvmrc` (`22` or `20`), verifies
    SHA-256 and tar symlink/path confinement, and publishes into `.setup/runtimes/node/`.
  - `pnpm`: uses the selected Node.js and isolated temporary npm configs to install the exact
    `packageManager` pin into `.setup/runtimes/pnpm/`.
  - `ollama`: reuses PATH or `.setup/runtimes/ollama/bin/ollama`; when missing, downloads the
    pinned official `ollama-linux-amd64.tar.zst` release, verifies SHA-256 and archive entries,
    extracts safely (using `tar --zstd` + `zstd` or Python 3.14 `compression.zstd`), and publishes
    into `.setup/runtimes/ollama/`.
- **Linux Ollama lifecycle & `/proc` ownership**: works with or without `systemd`. An existing
  healthy Ollama service (whether `systemd`-managed or user-started) is probed and reused without
  being claimed or stopped. When starting a temporary `ollama serve` process, listener ownership is
  verified directly through Linux `/proc/<pid>/fd` socket inodes and `/proc/net/tcp` /
  `/proc/net/tcp6` (`LISTEN` state on the exact loopback address and port, rejecting wildcards
  `0.0.0.0` and `::`), and only that owned process group is stopped during cleanup.
- **Configuration ownership safety**: `ConfigurationManager` rejects foreign-owned (such as
  `root`-owned) `apps/api` or `apps/api/.env` files on POSIX instead of attempting overwrites.

GPU driver installation, permanent `systemd` service setup, WSL, containers, ARM64 Linux, and
other Linux distributions are outside the initial Linux Setup Wizard scope.

### Windows installer adapter

`setup_cli.installation.windows.WindowsInstallerAdapter` implements `InstallerAdapter` for native
Windows 10 / Windows 11 (`AMD64` / `x86_64`, 64-bit Python, excluding WSL, Windows Server, and
Windows on ARM), matching the Windows Environment Doctor profile. It reuses the shared
`ExecutionContext`, Planner, Executor, `ConfigurationManager`, `OllamaHTTPClient`, npm-isolated
`pnpm` installer, dependency sync, and Widget build verification while isolating Windows-specific
behavior:

- **No Homebrew, no UAC elevation, no `winget` dependency**: `tool.homebrew` is skipped
  (`homebrew.skip`), `homebrew.*` actions are rejected, and Setup never invokes UAC elevation,
  system installers, registry edits, or global `PATH` changes. Environments without `winget` work
  without modification.
- **Repository-local, user-owned runtimes under `.setup/`**:
  - `uv`: reuses compatible `PATH` or `.setup/bootstrap-uv/uv.exe` / `.setup/runtimes/uv/uv.exe`;
    when missing, downloads the pinned official Astral `uv-x86_64-pc-windows-msvc.zip` release over
    HTTPS (`curl.exe -q` with curlrc disabled), verifies SHA-256 and safe ZIP member paths (rejecting
    traversal, drive letters, reserved device names, symlinks, duplicates, and zip bombs), and
    publishes into `.setup/runtimes/uv/`.
  - `api_python`: reuses `apps/api/.venv/Scripts/python.exe` or a compatible 64-bit Python >= 3.13
    (skipping Microsoft Store App Execution Alias stubs and supporting the Windows Python Launcher
    `py`); when missing or incompatible, installs a managed CPython into `.setup/python/` via
    verified `uv python install`. `api.sync` validates `apps/api/.venv` (`Scripts\python.exe` and
    `Lib\site-packages`), handles cross-drive repository/base-Python paths, and rejects NTFS
    reparse points/symlinks and mixed POSIX (`bin/`) + Windows (`Scripts/`) venv layouts.
  - `node`: reuses compatible `PATH` or `.setup/runtimes/node/node.exe`; when missing, downloads the
    pinned official Node.js Windows x64 `.zip` release matching `.nvmrc` (`22` or `20`), verifies
    SHA-256 and archive structure, and publishes into `.setup/runtimes/node/`.
  - `pnpm`: resolves npm's JavaScript entrypoint (`node_modules/npm/bin/npm-cli.js`) under the
    selected Node.js prefix and installs the exact `packageManager` pin into `.setup/runtimes/pnpm/`
    with isolated temporary npm configs. Reuse resolves `.cjs` entrypoints, `.cmd` wrappers pointing
    to sibling JS files, or standalone `pnpm.exe` after exact-version verification.
  - `ollama`: reuses `PATH` or `.setup/runtimes/ollama/ollama.exe`; when missing, downloads the
    pinned official `ollama-windows-amd64.zip` release, verifies SHA-256 and archive members, and
    publishes into `.setup/runtimes/ollama/`.
- **Windows process, Job Object, and Ollama lifecycle**: `InstallationCommandRunner` runs fixed
  argument vectors with `shell=False`, `CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW`, bounded 64 KiB
  threaded pipe readers, `PYTHONUTF8=1`, and a Win32 Job Object (`JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`)
  so timeouts and cancellations clean up child process trees without POSIX PTYs or signals. Existing
  healthy Ollama services (desktop app or user-started `ollama serve`) are reused and never stopped.
  Temporary `ollama serve` ownership is confirmed via Win32 `iphlpapi.GetExtendedTcpTable`
  (`TCP_TABLE_OWNER_PID_LISTENER` for IPv4 and IPv6, rejecting `0.0.0.0` and `::` wildcards), and
  cleanup stops only the registered owned process/Job Object.
- **Windows configuration handling**: `ConfigurationManager` preserves CRLF (`\r\n`) line endings
  and optional UTF-8 BOM, rejects NTFS reparse points/symlinks, creates new `.env` files atomically
  without overwriting concurrent files via Win32 `MoveFileExW` (create-if-absent), uses atomic
  same-directory replace for existing files, and guards POSIX `chmod`/mode checks instead of
  conflating POSIX mode bits with Windows ACLs.

WSL, Windows Server, Windows on ARM (`arm64`), 32-bit Windows/Python, `winget`/MSI installers,
permanent Windows Services, Docker, and GPU driver installation are outside the initial Windows
Setup Wizard scope.

### Bootstrap entry point (Phase 2.8)

The scripts are anchored to their own locations, so they may be invoked by absolute path from any
working directory.

On **macOS Apple Silicon** or supported **Linux**:

```sh
bash tools/setup_cli/setup.sh --lang en --mode quick
bash tools/setup_cli/setup.sh --lang zh-TW --mode custom --dry-run
```

On **native Windows 10 / Windows 11 (64-bit x64)** (Windows PowerShell 5.1+ or PowerShell 7+):

```powershell
# Process-scoped Execution Policy only; does not change system or user policy
powershell -NoProfile -ExecutionPolicy Bypass -File tools\setup_cli\setup.ps1 --lang en --mode quick
powershell -NoProfile -ExecutionPolicy Bypass -File tools\setup_cli\setup.ps1 --lang zh-TW --mode custom --dry-run

# Or with PowerShell 7+
pwsh -NoProfile -File tools\setup_cli\setup.ps1 --lang en --mode quick --dry-run
```

`setup.ps1` does not require Bash, WSL, Git Bash, `winget`, or administrator elevation, and never
alters system Execution Policy. It is stored as UTF-8 with BOM for Windows PowerShell 5.1
compatibility, passes `-X utf8` to isolated Python invocations for reliable English and Traditional
Chinese terminal output, supports repository paths containing spaces, non-ASCII characters, or
non-system drives, discovers Python via `PATH` and Windows Python Launcher (`py`) while skipping
Microsoft Store App Execution Alias stubs, rejects mixed POSIX/Windows `tools/setup_cli/.venv`
directories without deleting them, and downloads only the pinned SHA-256-verified
`uv-x86_64-pc-windows-msvc.zip` into `.setup/bootstrap-uv/` when `uv` is confirmed missing.

`setup.sh` locates the repository from its own path and supports the Wizard language, mode,
dry-run, verbose and help options. It supports **macOS Apple Silicon** and **native Debian 12/13 or
Ubuntu 22.04/24.04 LTS (64-bit x86_64, excluding WSL)**. Platform-specific `stat` (BSD `-f` vs GNU
`-c`), SHA-256 (`shasum` vs `sha256sum`), `tar`, PATH fallbacks, Apple CLT shim probing, and
architecture checks are isolated by detected platform family. Help and dry-run are read-only; if
the CLI is unprepared, dry-run prints the required preparation and exits 2 without downloading
tools, creating `.setup` or a venv, or syncing dependencies.
Bootstrap reuses verified uv and Python. If uv is confirmed missing, it offers only the pinned
Astral release for the current platform (`uv-aarch64-apple-darwin.tar.gz` on macOS ARM64 or
`uv-x86_64-unknown-linux-gnu.tar.gz` on Linux x86_64) and checks its SHA-256 before storing it in
`.setup/bootstrap-uv/`. If compatible Python (>=3.13) is unavailable (such as system Python 3.12
on Ubuntu 24.04 LTS), it can offer uv-managed CPython 3.13 under `.setup/python/`. It never
installs Homebrew, invokes `sudo`, modifies system Python, edits shell profiles, or changes the
caller's PATH.
Probe errors stop the flow instead of being treated as missing tools. Bootstrap requires overall
approval and separate approval for each download and locked dependency sync; non-TTY use cannot
authorize changes.

The CLI environment is fixed at `tools/setup_cli/.venv`, separate from `apps/api/.venv`. An
existing CLI venv is reused only when its path and Python identity are valid; an invalid venv is
not deleted or rebuilt. Dependency preparation uses the tracked `tools/setup_cli/uv.lock` with
`uv sync --project tools/setup_cli --locked`, explicitly targets the CLI venv and selected Python,
and disables Python downloads during sync. The lockfile is checked before sync and is never
refreshed. Bootstrap then checks the shared `cli_bootstrap_ready` contract and starts the prepared
Wizard without a second sync. Bootstrap readiness means only that the CLI can run; the Wizard
still obtains fresh plan and per-action authorization, and this is not Installation Ready.

When an existing CLI venv already passes runtime readiness, Bootstrap starts the Wizard directly
without requiring uv or syncing again. This is a runtime readiness check, not a full comparison of
all installed packages with the current lockfile; locked dependency consistency is asserted only
when the explicitly authorized sync runs. A verified repository-local `.setup/bootstrap-uv/uv` is
added to the child Wizard's PATH for rediscovery, without changing the caller's PATH.

Exit codes follow the Wizard contract: success 0, failed 1, incomplete 2, cancelled 130. Failure
preserves completed work and does not trigger rollback. Homebrew/Command Line Tools preparation and
automatic repair of an invalid venv remain unsupported. A one-pass pristine-machine acceptance of
the final revision remains unverified. Automated tests do not perform real tool installation or
dependency synchronization.

SIGINT is forwarded to Bootstrap's owned command controller, which attempts bounded TERM/KILL
cleanup of the command process group and reaps its direct child; the original cancellation code 130
is retained even when cleanup cannot be confirmed, with a warning. SIGTERM follows the same path
and retains 143. Descendants that deliberately leave the managed process group cannot be guaranteed
to stop. A cancelled download or environment sync may leave a partial managed Python or CLI
environment; Bootstrap does not delete or rebuild it.
Review `.setup` and `tools/setup_cli/.venv` before retrying. If cleanup cannot verify ownership of a
temporary directory, it preserves that directory and reports failure for manual inspection.

### Manual acceptance status and limits

The Clean Environment reached Installation Ready after multiple code-fix and retry rounds. This is
not evidence that the final revision completed a one-pass installation from a pristine machine.

On the host, Bootstrap help returned 0 and English and Traditional Chinese Quick dry-runs returned 2.
The M01–M04 UI checks passed. The original host Custom-mode M05 scenario was repeated: all three
choices were declined, the Wizard reported the Ollama service as unverified and the plan as blocked,
and it did not report a configuration change. The overall-plan and required-action refusal flows
also behaved correctly, but their exit codes were not recorded. The checked `.env` and Widget hashes
and metadata remained unchanged; no checked backup was added, and no Ollama listener was present.

On littleMac, the recorded Quick/Traditional Chinese/verbose run reported 12 PASS, 3 WARNING, 2
SKIPPED, 0 FAIL and 0 ERROR. It reached Installation Ready with Wizard and Bootstrap exit codes 0;
the action summary was 21 SUCCESS, 4 SKIPPED and no FAILED, CANCELLED or BLOCKED actions. Tools,
dependencies and configuration were reused, the Widget was verified without rebuilding, and
download refusals were followed by successful checks of the already-present models. The actual
embedding dimension was verified as 768. The temporary Ollama service started and was cleaned up.
For M20, `embedding.dimension.verify` elapsed time advanced from 00:00 to 00:01 and ended at
00:01; the next action began at 00:00. Longer-duration refresh and frozen terminal timing remain
covered by automated Rich tests, not this short machine observation. `.env` and Widget SHA-256,
mtime, size and mode were unchanged; the checked backup directory had no new files; there was no
Ollama listener before or after; integrity diff returned 0. Available disk space was 8.1 GiB.

The littleMac Bootstrap clean dry-run for M21 classified the Apple Python 3.9.6 shim as
Incompatible and returned 2 in both English and Traditional Chinese. M09 was traced to Bash 3.2
parsing an unbraced `$UV_BOOTSTRAP_VERSION` followed by Chinese punctuation as part of the variable
name. The Bootstrap source bytes are valid UTF-8; bracing both adjacent expansions fixes the
output, and production-script regressions verify strict UTF-8 output for the plan and uv consent
prompt. The M09 littleMac regression used Bash 3.2.57 to run isolated synthetic Bootstrap tests:
SHA-256 `1915cd6dd241fb811b931a72c7547c60570988dab9cb628e5f19a98d38fe6467`, clean dry-run and uv
authorization refusal both passed (2/2, 1.863 seconds), Exit 0, with no Ollama listener. This was
not a full installation.

During the first clean installation attempts, D1 and D2, curl received data continuously but hit its
300-second total timeout: the first attempt transferred 7,599,100 of 14,775,736 bytes in 299,590 ms;
the second transferred 8,336,371 bytes in 299,682 ms. Both returned exit 28. After D1, an
independent check confirmed the designated installation and staging resources had been cleaned;
before D3, the specified-resource check found no residue from D2. M22 changed the total
download limit to 1,800 seconds and added a 1,024 B/s low-speed limit over 60 seconds, retaining
the 15-second connection timeout and existing TLS, checksum and archive checks. In D3, the uv
download completed in 9 minutes 53 seconds. Node.js post-install version probing timed out once;
the Wizard's built-in re-diagnosis and retry then succeeded. This is not a claim of a first-attempt,
error-free installation. The final D3 run reported 23 SUCCESS and 2 SKIPPED, Installation Ready,
and actual exit code 0.

A later Ready Environment run, E, reported 21 SUCCESS and 4 SKIPPED, no failures, cancellations or
blocked actions, Installation Ready, and actual exit code 0. Existing tools and dependencies were
reused, both model downloads were skipped after authorization was declined and model presence was
verified, and the Widget was verified without rebuilding. The checked configuration file and
Widget SHA-256, size, modification time and permissions were unchanged. Checked model manifests,
repository manifests and lockfiles were unchanged; no checked backup was added. The temporary
Ollama service was cleaned up and the scoped Snapshot Diff returned 0. These comparisons cover
only the inspected paths and do not assert that the entire filesystem was unchanged.

The Clean Environment was a macOS ARM64 VM after removal of specified installation resources and
caches, not a newly installed operating system. Homebrew and Command Line Tools were already
available prerequisites. The underlying cause of the one Node.js post-install timeout remains
unknown. The acceptance did not validate the production API, Dashboard, chat inference, or full
Runtime startup. Model-manifest comparisons do not constitute integrity verification of all model
blobs.

The original M05 root cause is still unknown even though its host reproduction now passes. The
initial Node.js and Ollama post-install validation failures (M15/M16) also lack confirmed root
causes; later successful installation or reuse does not explain those earlier failures. The M09
prompt fix has automated production-Bash regression coverage and the isolated littleMac Bash
3.2.57 regression described above. R04's Bash EOF/timeout distinction remains heuristic, and R15
retains its documented identity-evidence limits. Read-only `npm config
get` probes do not prove every behavior of `npm install`. Synthetic Adapter/UI tests, including
configuration-target binding, do not substitute for a recorded real configuration write in a
disposable repository. Do not use real secrets for such a check.

Phase 2 prepares installation and verifies the required artifacts and configuration. It does not
start the API, Dashboard, or a permanent Ollama service. Installation Ready is not Runtime Ready.
Keep detailed issue-by-issue review notes in a separate acceptance record rather than treating this
README as the development issue ledger.

On native Windows 11 (`10.0.26200`, `amd64`, Python 3.14.7, repository on drive `E:` with base
Python on drive `C:`), `setup.ps1` passed PowerShell AST syntax and UTF-8 BOM checks, `--help`
returned exit code 0, and both English and Traditional Chinese Quick dry-runs returned exit code 2
with read-only diagnostics (`11 PASS, 3 WARNING, 0 FAIL, 3 SKIPPED, 0 ERROR`) and a valid
Windows/amd64 plan (`homebrew.skip`, reuse of existing tools/dependencies/configuration, and
guarded Ollama steps). All 34 Windows unit and PowerShell bootstrap integration tests passed
(`test_installation_windows.py` and `test_bootstrap_windows.py`) with zero regressions across the
rest of the `setup_cli` suite. A full one-pass clean-machine Windows install over live external
network downloads and live non-sandboxed Ollama model pulling, as well as Windows CI symlink-based
tests (which require `SeCreateSymbolicLinkPrivilege` on non-elevated Windows accounts), remain to be
confirmed on a clean Windows 10/11 machine and GitHub Actions `windows-latest`.

### Phase 3 Interactive Launcher

The Launcher is a foreground, interactive local profile for **macOS Apple Silicon (`arm64`) only**.
It supports local Ollama for chat and embeddings, SQLite, FAISS, and inline jobs
(`QUEUE_ENABLED=false`). It does not expand the Doctor or Wizard platform support, and it does not
replace the manual local or Docker workflows.

Run it from the repository root (the script also locates its repository when invoked by path):

```sh
bash tools/setup_cli/launch.sh
bash tools/setup_cli/launch.sh --lang en
bash tools/setup_cli/launch.sh --lang zh-TW
bash tools/setup_cli/launch.sh --no-browser
bash tools/setup_cli/launch.sh --lang en --no-browser
bash tools/setup_cli/launch.sh --verbose
bash tools/setup_cli/launch.sh --help
```

These are the Launcher options: `--lang en|zh-TW`, `--no-browser`, `--verbose`, and `--help`.
Wizard-only `--mode` / `--dry-run` and Doctor-only `--format json` are not Launcher options.
Help does not prepare the CLI environment, change product settings, start services, or open a
browser. Normal Launcher use requires an interactive Terminal; non-TTY use returns an incomplete
result rather than granting setup approval or leaving foreground services unmanaged.

Bootstrap is shared by the Wizard and Launcher. It prepares the isolated CLI environment when
needed, separately asks before required downloads or locked dependency sync, and hands off to the
fixed allowlisted target. The CLI environment (`tools/setup_cli/.venv`) remains separate from the
API environment (`apps/api/.venv`). Existing per-operation installation approvals, configuration
preview, executable selection and path checks remain in force.

The normal flow is:

```text
Bootstrap → Installation Readiness → approved Setup Wizard when required
          → fresh context/readiness verification → Runtime Preflight
          → Runtime Startup → Runtime Ready → interactive menu → cleanup
```

Bootstrap Ready means the CLI can run. Installation Ready means required installation artifacts
and settings passed their checks; it does not mean product services are running. Missing required
installation conditions can lead to an explicitly approved Wizard. UNVERIFIED conditions are
handled by the Runtime Preflight policy; only its supported deferred Ollama verification path may
proceed without a complete initial Ollama check. Diagnostic ERROR blocks automatic setup. After
the Wizard, Launcher revalidates the effective `ExecutionContext` and installation state rather
than reusing the old report. Runtime Ready is a fresh aggregate check of the supported services,
model presence, embedding dimension and applicable health evidence. It is not a claim that chat
inference, RAG, every product feature, or a production deployment has been accepted.

The Launcher starts Ollama, Backend API and Dashboard in that order. Default ports are 11434,
8000 and 3000; effective configuration and Preflight determine the approved loopback endpoints.
The Launcher may reuse an external Ollama only after applicable protocol, model and dimension
checks. It never stops or restarts external Ollama, and does not terminate an unknown process merely
because it occupies a port. API and Dashboard external listeners are conflicts rather than takeover
candidates.

The localized menu provides **Open Dashboard**, **Check Service Status**, **Restart Services**, and
**Stop and Exit**. Restart requires explicit confirmation, completes cleanup of previously owned
services, and obtains fresh readiness and preflight evidence before creating a new generation.
Foreground health inspection is bounded and periodic; an unhealthy service revokes Runtime Ready.
There is no automatic repair or restart loop. Stop cleans up Launcher-owned resources in reverse
dependency order. If process ownership or cleanup cannot be confirmed, the Launcher reports a
cleanup failure instead of claiming success. It cannot guarantee cleanup of descendants that
deliberately leave the managed process group.

The Launcher does not support Windows, Linux or Intel macOS; cloud-provider, Docker or production
service management; PostgreSQL or an external queue worker in this local profile; background
daemons or cross-Terminal session management; general automatic repair, upgrades, uninstall or
rollback; Agent Skills or a GUI Launcher. These limits do not remove the Windows Doctor profile or
the existing manual and Docker deployment workflows.

The Dashboard opens once after the first Runtime Ready by default. `--no-browser` suppresses that
automatic opening but does not disable the menu action. A browser error does not invalidate an
otherwise healthy runtime. Restart does not automatically open another browser window.

Ctrl+C and SIGTERM request foreground cancellation; the Launcher then attempts bounded cleanup.
EOF also enters the stop-and-exit path. Cleanup can be delayed by a synchronous bounded probe, and
cleanup failure takes precedence over normal completion. The Python Launcher exit codes are:

| Code | Meaning |
| --- | --- |
| 0 | Normal completion after cleanup |
| 1 | Failure or unresolved cleanup |
| 2 | Incomplete or unsupported conditions |
| 130 | Cancellation |

While Bash Bootstrap is still preparing the CLI, its signal contract is separate: SIGINT retains
130 and SIGTERM retains 143. These Bootstrap preparation results should not be confused with the
Python Launcher’s Runtime result.

#### Launcher troubleshooting

- **Homebrew or Command Line Tools missing:** prepare them yourself. Bootstrap does not install
  Homebrew or Command Line Tools.
- **Installation plan blocked or approval declined:** inspect the structured reason. Re-run a fresh
  diagnosis and review a fresh plan before authorizing another attempt.
- **Node.js post-install version probe timeout:** the general probe remains 3 seconds; the
  post-install Node.js, pnpm, uv and Ollama probes use one bounded 15-second attempt. A timeout
  does not retry the probe or installation. Synchronous probe cancellation may not be immediate;
  a cancelled action does not hand off a successful context.
- **Unsupported provider, database, search backend, queue or network profile:** use the documented
  local Ollama profile or continue with the manual deployment workflow. Launcher does not rewrite
  an existing deployment configuration.
- **Port conflict:** identify the listener safely; Launcher does not kill it or change the port.
- **Missing model or embedding dimension mismatch:** review the selected model and its actual
  dimension through the approved setup flow. Launcher does not silently download a model or alter
  the configured dimension.
- **Startup or cleanup failure:** preserve the diagnostic and cleanup result. Do not kill by port or
  process name, delete a database or settings file, or reinstall every tool as a first response.
  Installation is not transactional and does not promise rollback.

#### Phase 3 acceptance record

**Physical Mac.** Recorded acceptance covered English and Traditional Chinese operation, Runtime
startup and independent HTTP health checks, Restart, Stop and process-group cleanup, reuse and
preservation of external Ollama, safe port-conflict blocking, and Ctrl+C, SIGTERM and EOF flows.
Individual exit codes, every process-group inspection, and browser behavior were not all recorded
as separate acceptance checks.

**littleMac clean-environment VM.** The test host was a macOS 26.6.2 ARM64 VM with 8 GiB RAM and 4
CPUs. At the beginning it had no Homebrew, uv, compatible Python, Node.js, pnpm or Ollama; Git,
Command Line Tools and Homebrew were manually prepared prerequisites. Bootstrap prepared the CLI,
and the Launcher entered the Wizard. The first Node.js post-install version probe timed out and
blocked later work and Runtime startup. After fresh diagnosis, authorized reuse and setup completed
with 23 SUCCESS, 2 SKIPPED and 0 FAILED; Installation Ready and temporary-service cleanup passed,
then the Wizard handed control back to the Launcher and Runtime Ready. Independent HTTP checks
passed for all three services. Restart removed the six recorded service PIDs and three PGIDs,
created a new generation, and passed HTTP checks. The first Ready opened Safari; Restart did not
open another window or tab, as confirmed by the user. Stop returned 0, with no observed service
ports, six service processes, three process groups or Launcher process remaining.

This littleMac installation was completed before A06 and after a failed first probe; it is not a
one-pass clean-install acceptance of the final A06 version.

**A06 targeted verification.** On the physical Mac, an isolated slow executable used the production
probe path after the fix. The default probe returned ERROR/TIMEOUT after 3.01 seconds; the
post-install probe passed after 4.12 seconds and reported version 22.24.0. This did not run a full
Homebrew installation. The original first-run delay remains unexplained.

**Automated A06 regression.** The final A06 code ran 878 tests: 874 passed, 4 Windows-specific
tests skipped, 0 failed and 0 errors. Ruff lint, changed-file format check and `git diff --check`
passed. These are local automated results; GitHub CI was not run on a pushed revision.


## 繁體中文

### 支援範圍與執行方式

目前正式支援的診斷範圍為：

- **macOS Apple Silicon**（`Darwin`、`arm64`）、本機部署與 Ollama
- **原生 Windows 10 / Windows 11（64 位元 x64）**（`Windows`、版本 `10` 或 `11`、`AMD64` / `x86_64`、64 位元 Python）、本機部署與 Ollama
- **原生 Debian 12 / 13 與 Ubuntu 22.04 / 24.04 LTS（64 位元 x86_64）**（`Linux`、`os-release` 中 `ID` 為 `debian` 且 `VERSION_ID` 為 `12`/`13`，或 `ubuntu` 且 `VERSION_ID` 為 `22.04`/`24.04`、`x86_64` / `amd64`、64 位元 Python、排除 WSL）、本機部署與 Ollama

其餘平台——包含 WSL（透過核心版本字串、WSL 環境變數或 `/proc/version` 偵測，不視為原生 Linux
或原生 Windows）、其他 Linux 發行版本或非 LTS 版本（例如非 LTS Ubuntu、舊版 Debian/Ubuntu、
Debian testing/sid、Fedora、Arch、Alpine 或衍生發行版）、Linux ARM（`aarch64`）、32 位元
Linux/Python、macOS Intel、Windows 7/8/8.1、Windows Server、32 位元 Windows/Python 與
Windows on ARM（`arm64`）——皆會被辨識為不在支援範圍內。需要 Python 3.13 以上。

平台辨識使用 `setup_cli/core/interfaces.py` 中的 `PlatformAdapter` 契約。目前選擇器在 macOS
使用 `DarwinPlatformAdapter`，在原生 Windows 使用 `WindowsPlatformAdapter`，在 Linux 使用
`LinuxPlatformAdapter`，其他系統則使用 `UnsupportedPlatformAdapter`。新增其他平台設定時，需在
`setup_cli/platforms/` 新增 adapter 並更新 `setup_cli/platforms/__init__.py`。

Environment Doctor 與 Setup Wizard 的支援範圍明確區分：
- **Environment Doctor** 支援 macOS Apple Silicon、原生 Windows 10/11（64 位元 x64）與原生 Debian 12/13 或 Ubuntu 22.04/24.04 LTS（64 位元 x86_64）。
- **Bootstrap 與 Setup Wizard** 支援 **macOS Apple Silicon**（`MacOSInstallerAdapter`）、**原生 Debian 12/13 或 Ubuntu 22.04/24.04 LTS（64 位元 x86_64，排除 WSL）**（`LinuxInstallerAdapter`）與 **原生 Windows 10/11（64 位元 x64，排除 WSL）**（`WindowsInstallerAdapter`），透過 `setup_cli.installation.factory.default_installer_adapter` 依平台選擇。其餘平台——包含 WSL、Windows Server、Windows on ARM（`arm64`）、32 位元 Windows/Python、未支援的 Linux 發行版或架構與 macOS Intel——會由 Planner、Executor 與 `UnsupportedInstallerAdapter` 安全阻擋。

在 Windows 與 Linux 上，`tool.homebrew` 會保留在既有的 17 個穩定 Check ID 中，並回報為
`SKIPPED`（`required: false`）而非 `WARNING`，不影響 Exit Code。

Python 版本檢查會優先使用 `apps/api/.venv` 內的解譯器（Unix 為 `bin/python` 或 `bin/python3`、
Windows 為 `Scripts/python.exe`），與 API 依賴探測使用相同環境。只有 API 虛擬環境不存在時，才回
退到 PATH（Unix 為 `python3` / `python`；Windows 依序為 `python`、`python3`、Windows Python
Launcher `py`，並在有可用解譯器時避開未安裝的 Microsoft Store App Execution Alias 佔位檔）。
若虛擬環境存在但無法使用（包含損壞的符號連結），Doctor 會回報錯誤，不會用其他 Python 掩蓋問題。在 macOS 上執行 API venv 解譯器前，Doctor 會確認其解析目標是否為
Apple `/usr/bin/python3` 開發者工具 shim；若開發者工具未就緒或狀態未知，會在執行前阻擋。Doctor 不搜尋或下載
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
API 虛擬環境中查找套件，只搜尋所選解譯器預設使用的 venv `site-packages` 目錄。
Unix 可使用 `lib` / `lib64`，Windows 使用 `Lib/site-packages`，並去除符號連結的重複目錄。
它不匯入套件程式碼、不執行 `.pth` 檔，也不保證轉接依賴或執行階段相容性。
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

WSL、未支援的 Linux 發行版本或架構、Windows on ARM、Windows Server、32 位元
Linux/Windows/Python、Docker、雲端 provider、完整 Ollama 相容性、服務生命週期、模型推論與完整
RAG 就緒狀態均不在本階段範圍。Linux 實機環境驗收已於 Ubuntu 24.04 LTS（`x86_64`）完成；Debian
12/13 與 Ubuntu 22.04 LTS 判定規則已透過單元測試驗證。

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
呼叫端明確確認有效設定不存在時，預設聊天模型為 `qwen3.5:4b`、嵌入模型為 `nomic-embed-text`，該預設嵌入模型的
預設維度為 `768`，Ollama URL 為 `http://localhost:11434`。自訂嵌入模型不會套用預設維度；既有自訂維度會保留。
修改維度必須提供明確目標並要求個別確認。未知設定不會被視為缺失。既有設定及模型選擇須以結構化資訊傳入；
除非另外明確選擇修改設定，否則會保留原值。
Custom 模式只有在 `configure_missing_settings=True` 時才會規劃建立缺少的設定；否則保留預覽計畫並加入阻擋問題。
Quick 模式可以提出設定建立步驟，但仍須經計畫及個別操作確認。Ollama 服務與模型驗證會綁定設定中的有效 loopback URL；
端點未知時會阻止服務及模型變更。模型與維度驗證會排在暫時服務清理之前；最終驗證使用先前取得的證據，不要求暫時服務持續在線。

`setup_cli.installation.executor.execute_installation()` 接收 `PlanningResult`、Repository 相符的
`ExecutionContext`、`InstallerAdapter` 與明確的 `ExecutionAuthorization`。計畫授權綁定該份計畫及明確選定工具路徑、
PATH 項目的確定性指紋；替換選定路徑須重新取得授權。這不是密碼學簽章，也不證明核准者身分。未來 Installer
Phase 2.5 支援安裝或 API 同步成功後，以 Action 範圍更新工具 Context。更新僅限該 Action 產生的工具，不會取代原計畫授權。Executor 會在呼叫操作前驗證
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
這不是系統沙盒。Phase 2.5 macOS Adapter 僅支援文件列出的工具、依賴、Widget 與設定操作；後續 Adapter 仍須負責安全執行程序、處理輸出並即時回報資源所有權。


### 設定管理器基礎

`setup_cli.installation.configuration.ConfigurationManager` 只檢查執行環境所指 Repository 的
`apps/api/.env`，回傳不含秘密的 `ConfigurationFacts`，並建立不寫檔、不生成 JWT 的結構化預覽。
唯讀解讀沿用 Doctor dotenv parser；寫入另採較嚴格子集：簡單指定、註解、`export` 與安全閉合的引號值。
格式錯誤、重複受管理欄位、受管理欄位插值與不支援的續行會阻擋修改。未受管理的多行值可保留但不重寫；若編輯改變
未受管理欄位的插值結果，也會阻擋。這不是完整 `python-dotenv` 相容實作。

`apps/api/src/config.py` 的 API 預設值描述 API 行為；Wizard 預設值（Ollama、`qwen3.5:4b`、`nomic-embed-text`、768 維及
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

### macOS 安裝 Adapter（Phase 2.5）

`setup_cli.installation.macos.MacOSInstallerAdapter` 是供 macOS Apple Silicon 本機設定流程使用的
UI-independent `InstallerAdapter`。`InstallationCommandRunner` 使用固定參數與 `shell=False`，將工作目錄
限制在 repository 內，建立經篩選的子程序環境，使用 POSIX non-blocking pipe reader 排空輸出並將每個 stream
的擷取上限設為 64 KiB。逾時或合作式取消時，會有界傳送 TERM；若本次程序群組仍存在，再傳送 KILL。執行期限從建立程序前開始；工具安裝及依賴同步上限為兩小時、Widget build 為 30 分鐘、Homebrew prefix 查詢為 15 秒。長操作只回報經過時間，傳輸量、速度與 ETA 維持未知。原始命令輸出及例外文字不會放入結果。逃離本次 session 的子程序不保證能停止，程序群組檢查也無法排除所有 PID／PGID 重用競爭；這不是系統沙盒。

目前支援平台與共用 CLI Bootstrap 驗證、Node.js／pnpm／uv／API Python 工具重用及驗證，以及指定安裝路徑；
前端與 API frozen 依賴同步及驗證；僅 Widget 套件的建置與產物驗證；以及經授權後委派給 Configuration Manager
的設定重用、備份、寫入與驗證。前端同步在 repository 根目錄執行 `pnpm install --frozen-lockfile`；API
同步在 `apps/api` 執行 `uv sync --frozen --extra dev`，之後驗證 API venv 與依賴。Widget 只執行
`pnpm --filter @embaid/widget build`，並要求 API 實際消費的 `apps/widget/dist/widget.js` 是非空的一般檔案。

Homebrew 是選用工具，Adapter 不會安裝 Homebrew。Node.js、uv 與 API Python 的安裝路徑使用已存在的 Homebrew
formula；這會修改既有 Homebrew prefix，且只能透過各自獲得授權的安裝操作執行。Adapter 不安裝 Command Line
Tools、不呼叫 `sudo`、也不修改 shell profile。`brew install` 也可能在該 prefix 新增或升級相依 formula。
若沒有有效 Homebrew，這些安裝路徑會安全失敗。pnpm 依 Repository
精確 `packageManager` 版本，使用選定 Node.js 安裝至 Git 忽略的 `.setup/runtimes/pnpm`。相容既有工具會優先
重用；`.nvmrc` 是偏好，`engines.node` 與 pnpm 精確版本才是需求；不會捏造 uv 最低版本。
Corepack 網路存取保持停用；pnpm 安裝使用所選 Node.js 直接執行可辨識的 npm JavaScript entry point、固定公開
registry 並停用套件 script。無法確認 entry point 時會安全拒絕。若需要安裝 Node.js，僅支援 major-only
`.nvmrc` 對應的 Homebrew `node@N` formula；不可用時不會靜默改用其他 formula。

pnpm 安裝路徑會在私有暫存目錄建立彼此不同的空白 user/global npm 設定檔。若目錄建立後無法確認其身分，Adapter 會回報清理狀態不明、保留未驗證資源並停止，不會執行 npm，也不會遞迴刪除無法確認的路徑。

工具 REUSE、VERIFY 或 INSTALL 成功且帶有相符工具檢查證據後，Adapter 才可回傳 action-scoped
`ExecutionContextUpdate`。Executor 會驗證 Action、工具身分、狀態及證據，再建立新的不可變 Context 交給後續操作。
REUSE／VERIFY 不可替換已明確選定的 executable；API Python venv 交接必須屬於目標 repository 的
`apps/api/.venv`。不修改全域 PATH、程序環境或 CWD。明確路徑只保證直接呼叫；工具啟動子程序時的 PATH 順序仍是
盡力而為，不能視為 runtime 隔離。Context 交接不會取代原計畫授權。Planner 與 Adapter 共用唯讀 Repository
需求解析器，並在各工具或依賴操作執行前重新確認計畫需求仍符合 Repository 設定。有效 Context 只在單次
Executor 執行期間傳遞；跨流程重新診斷或延續 Context 留待 Orchestrator 處理。設定操作也會確認 Adapter
保存的原計畫、初始 Context、Preview snapshot 與授權均符合本次 Executor 呼叫；工具交接不會改變此綁定。
工具檢查證據只可滿足對應的 canonical Action／Check；一般命令成功不能提供無關 Doctor 檢查或 Widget 型別證據。
Widget Build 會先檢查產物路徑，拒絕既有 symlink 與非一般檔案。API sync 固定使用本 repository 的
`apps/api/.venv`，並在同步前後檢查既有 `bin`、`lib` 與版本化 `site-packages` 目錄。這些檢查可降低意外寫到
repository 外的風險，但不是抵禦惡意並行檔案操作的完整防護。

### Ollama 準備（Phase 2.6）

macOS Apple Silicon Adapter 會重用明確選定且已完成版本探測的 Ollama CLI；也可透過需要個別確認的
`ollama.install` 操作安裝 Homebrew `ollama` formula。不會安裝 Homebrew 或 Command Line Tools、呼叫
`sudo`，也不會安裝 GUI App。選定的 executable 透過既有、依 Action 範圍的 immutable ExecutionContext
更新交接給後續操作，不修改全域 PATH 或 Shell 設定檔。Homebrew 可能更新其 prefix 中共用的 formula 相依套件；這項
副作用包含在個別確認的安裝路線中。暫時服務只會以 HTTP 根路徑啟動；既有 HTTPS 或含路徑的 loopback endpoint
仍可探測及重用，但不會被靜默替換成另一個服務目標。命令不使用互動式終端；若 Homebrew 需要互動輸入或提升權限，
操作會安全失敗，不會索取密碼或呼叫 `sudo`。

服務探測使用 Configuration Manager 的 loopback endpoint，停用 proxy 與 redirect，並限制 HTTP 回應大小及
請求時間。只有確認 endpoint 無法連線，且它是明確支援的 HTTP port，才啟動暫時 `ollama serve`。省略 port
時探測維持 HTTP 預設 port 80，不會改成 Ollama 預設的 11434；`localhost` 依既有驗證器固定正規化為 IPv4 loopback。
Readiness 必須同時確認子程序仍存活，並由 macOS `lsof` 確認相符程序正在目標 loopback port 上監聽；無法確認時會安全失敗。
Executor 在 readiness polling 前登記不透明程序群組 handle；清理只會停止本次登記的程序。已存在的正常服務只會重用，不會被認領或停止。服務不會被
建立成 LaunchAgent 或永久服務。失敗或取消時 Executor 仍會嘗試清理；關閉 HTTP 用戶端連線無法保證 Ollama
伺服器已停止其內部背景下載。

模型存在性依 Ollama 回報的完整模型身分比對（只有省略的 `:latest` 會正規化）；不合法的模型清單屬於探測錯誤，
有效空清單才代表確認缺少。只有新鮮的 MISSING 探測及個別操作授權可進入下載，並會在下載前重新檢查目標、下載後再次查詢。
若下載前模型已出現，操作會以有新鮮證據的條件略過表示，不會宣稱已執行下載。Pull 使用增量 NDJSON 解析，每筆上限
64 KiB 並限制事件數，不再累積整個 8 MiB 回應；必須收到 terminal `status: success`，其後只有空白記錄並正常 EOF
才算完成。連線／開啟上限為 10 秒、socket 無資料 idle 上限 120 秒、取消輪詢 0.1 秒、合作式整體期限 6 小時，
三種逾時會產生不同失敗結果。HTTP chunk framing 由標準函式庫解碼後才交給 NDJSON parser；client 不會重送 pull POST。
取消只關閉本次 request socket，並以有界等待回收 reader；若傳輸層未能停止，會回報清理失敗。這些是用戶端界限，不是 DNS／連線或伺服器端工作的嚴格 wall-clock 保證。進度只回報限頻的經過時間心跳：各 layer 的
total 無法構成穩定整體分母。取消會在有界讀取間檢查並關閉本次 response，但無法證明伺服器已停止背景工作。
Embedding Dimension 透過實際 `/api/embed` 回應計算向量長度、檢查回應可選的模型身分並比對已選設定；不以模型名稱推測，
也不假設所有模型維度相同。

最終安裝 Gate 會重新檢查有效設定（使用本次注入的環境快照；若 Manager 綁定目前程序環境，則重新讀取目前環境）、
完整 Ollama Provider／模型／維度／端點目標及 JWT 有效性，並以有效 ExecutionContext 對目前 macOS ARM64 執行唯讀 Doctor
診斷，同時重新驗證 Widget 產物。必須有本次執行的 canonical 服務／模型探測及實際 Dimension 驗證。只有本次流程已登記
暫時服務所有權且成功清理時，才允許以清理前證據解釋清理造成的離線狀態；重用的既有服務須依目前狀態驗證，且不會被停止。
API 與 Frontend runtime service 不是 Installation Ready 必要條件。最終 Gate 不會重新啟動已清理服務，也不代表 Runtime Ready。
HTTP 取消會關閉本次 client request 並有界清理 reader，但不能證明 server 端 pull 工作已停止。整合測試使用 fake Ollama／process
及暫存 Repository；真實 HTTP transport 僅以隔離 localhost 測試伺服器驗證。littleMac 已達 Installation Ready，並實際驗證依賴同步、
Widget 建置／驗證、模型下載與 Embedding Dimension；詳細觀察見「人工驗收紀錄與限制」。這不代表最終版本已由全新環境一次安裝成功。
Homebrew Bootstrap 尚未支援。

### 安裝精靈 CLI（Phase 2.7）

請使用已準備好的 CLI 環境啟動互動精靈：

```sh
# macOS / Linux
tools/setup_cli/.venv/bin/python -B -m setup_cli.wizard
tools/setup_cli/.venv/bin/python -B -m setup_cli.wizard --lang zh-TW --mode custom
tools/setup_cli/.venv/bin/python -B -m setup_cli.wizard --mode quick --dry-run
```

```powershell
# Windows (PowerShell)
tools\setup_cli\.venv\Scripts\python.exe -X utf8 -B -m setup_cli.wizard
tools\setup_cli\.venv\Scripts\python.exe -X utf8 -B -m setup_cli.wizard --lang zh-TW --mode custom
tools\setup_cli\.venv\Scripts\python.exe -X utf8 -B -m setup_cli.wizard --mode quick --dry-run
```

CLI 也接受 `--lang en`、`--mode quick|custom`、`--verbose`、`--root PATH` 與 `--help`。
Repository 依精靈模組所在位置解析，不依賴呼叫時的工作目錄；明確指定的 `--root` 必須是絕對路徑，
並具有 EmbAId-Agent 專案識別、根目錄／setup CLI／API 一般檔案 manifest 與預期應用目錄。不要求 `.git`。
Help 只解析參數。非互動終端不能授權安裝；非互動 Quick dry-run 使用英文與安全預設值，Custom dry-run
則需要互動終端，否則會安全拒絕。

介面使用 Rich 顯示表格與進度，並使用 Rich 終端輸入提示；Repository 未宣告也不要求 Questionary。
Bootstrap readiness 會檢查 Python 3.13 以上、目前執行環境確實是 `tools/setup_cli/.venv`，以及 Rich Console
能否匯入並建立。精靈不會安裝
Python 套件，也不會安裝 Homebrew／Command Line Tools。若 CLI 環境尚未準備，請先依文件執行
`uv sync --project tools/setup_cli --locked`。

Quick 模式依目前 Doctor 與 Configuration Manager facts 提出最少必要計畫，適當時包含本機 Ollama 設定與受保護的暫時服務準備路徑。
Custom 模式只詢問目前相關的缺少工具、可修復版本不符、設定，以及可分開選擇的聊天模型、嵌入模型或維度變更。
兩種模式都不代表授權。精靈會在確認前顯示 Planner 產生的操作、依賴、條件、阻擋問題、安全設定預覽、索引相容性警告及個別授權要求。
設定預覽不含 JWT 內容；缺少的 JWT 只會在設定操作獲得授權並開始執行後生成。拒絕無條件必要操作的個別授權時，不會開始執行。
拒絕條件式模型下載時，若新探測確認模型已存在，會略過下載並繼續驗證；若確認模型缺少，下載及其必要下游操作會受阻擋。UNKNOWN 或 ERROR 不會授權下載。

`--dry-run` 可執行診斷、唯讀設定檢查、規劃與安全預覽，但不建立執行授權，也不呼叫 Executor。
即使計畫結構上可執行，dry-run 仍回報 `INCOMPLETE`／exit code 2，因為沒有進行安裝。一般 Exit Code
沿用 `WizardExitCode`：成功 0、失敗 1、未完成 2、取消 130。安裝就緒不等於執行就緒；精靈不會啟動 API、Dashboard 或永久 Ollama 服務。

進度以個別操作為單位；只有操作提供有效 completed／total 時才顯示該操作的進度列，否則顯示經過時間 spinner。介面不虛構 ETA、速度或整體安裝百分比，也不把 Ollama 單一 layer 事件當成整體模型進度。
結果摘要包含最終狀態與 Exit Code、Installation Ready、各操作終止狀態、安全錯誤代碼、清理狀態及重要限制。執行中的 Ctrl+C 交由 Executor cancellation token 處理，讓本次擁有的暫時資源仍可清理；畫面更新失敗不會改寫 Executor 結果。失敗或未完成後，精靈可詢問是否重新診斷；同意後會建立新的報告、計畫、設定預覽及授權，不會自動重試。程序或 Ollama stream 清理狀態不明時會阻擋一般重試，要求先處理遺留資源。重試必須明確確認，並在重新診斷前再次檢查保留的 executable。
只有驗證過的 Context handoff 會留在本次 Orchestrator 執行中。不修改全域 PATH、CWD 或環境變數。

### Linux 安裝 Adapter

`setup_cli.installation.linux.LinuxInstallerAdapter` 實作 `InstallerAdapter`，正式支援原生
Debian 12/13 與 Ubuntu 22.04/24.04 LTS（`x86_64`、64 位元 Python、排除 WSL），與 Linux
Environment Doctor 範圍一致。它沿用共用 `ExecutionContext`、Planner、Executor、
`ConfigurationManager`、`OllamaHTTPClient`、隔離 npm 設定的 `pnpm` 安裝、依賴同步與 Widget
建置驗證，並將 Linux 專屬邏輯隔離如下：

- **不使用 Homebrew 或 `sudo`**：`tool.homebrew` 會略過（`homebrew.skip`），Adapter 會拒絕
  `homebrew.*` 操作，且全程不呼叫 `sudo`、不修改系統套件管理器（`apt`）或 Shell 設定檔。
- **Repository 本機、使用者擁有的 `.setup/` runtime**：
  - `uv`：優先重用 PATH 或 `.setup/bootstrap-uv/uv`／`.setup/runtimes/uv/uv`；缺少時以
    HTTPS（`curl -q` 停用 curlrc）下載固定版本 Astral `uv-x86_64-unknown-linux-gnu.tar.gz`，
    驗證 SHA-256 與壓縮檔內容安全性後存於 `.setup/runtimes/uv/uv`。
  - `api_python`：優先重用 `apps/api/.venv` 或相容 Python >= 3.13（包含 Bootstrap 驗證後的
    handoff）；系統 Python 版本過舊（如 Ubuntu 22.04/24.04 的 3.10/3.12 且受 PEP 668 限制）時，
    使用已驗證的 `uv python install` 安裝至 `.setup/python/`，絕不修改系統 Python 或全域套件。
    `api.sync` 驗證 `apps/api/.venv` 並相容 Linux 常見的 `lib64 -> lib` 符號連結。
  - `node`：優先重用相容 PATH 或 `.setup/runtimes/node/bin/node`；缺少時下載符合 `.nvmrc`
    （`22` 或 `20`）的固定官方 Node.js Linux x64 `.tar.gz`，驗證 SHA-256 與解壓路徑／符號連結
    邊界後存於 `.setup/runtimes/node/`。
  - `pnpm`：使用所選 Node.js 與隔離暫存 npm 設定檔安裝精確 `packageManager` 版本至
    `.setup/runtimes/pnpm/`。
  - `ollama`：優先重用 PATH 或 `.setup/runtimes/ollama/bin/ollama`；缺少時下載固定官方
    `ollama-linux-amd64.tar.zst`，驗證 SHA-256 與壓縮檔清單後安全解壓（使用 `tar --zstd` +
    `zstd` 或 Python 3.14 `compression.zstd`）至 `.setup/runtimes/ollama/`。
- **Linux Ollama 服務生命週期與 `/proc` 所有權驗證**：不假設環境具備 `systemd`。既有正常運作的
  Ollama 服務（不論由 `systemd` 或使用者自行啟動）會直接重用，絕不認領或停止。需要啟動暫時
  `ollama serve` 時，直接透過 Linux `/proc/<pid>/fd` socket inode 與 `/proc/net/tcp`／
  `/proc/net/tcp6` 驗證該程序確實於目標 loopback 位址與 port 處於 `LISTEN` 狀態（拒絕
  `0.0.0.0` 與 `::` 萬用監聽），清理時僅停止本次建立並確認擁有權的程序群組。
- **設定檔所有權保護**：POSIX 上若 `apps/api` 或 `apps/api/.env` 屬於其他使用者（例如
  `root`），`ConfigurationManager` 會拒絕修改而非嘗試覆寫。

GPU 驅動安裝、永久 `systemd` 服務管理、WSL、容器、ARM64 Linux 及其他發行版本不列為首版 Linux
Setup Wizard 支援範圍。

### Windows 安裝 Adapter

`setup_cli.installation.windows.WindowsInstallerAdapter` 實作 `InstallerAdapter`，正式支援原生
Windows 10 / Windows 11（`AMD64` / `x86_64`、64 位元 Python，排除 WSL、Windows Server 與
Windows on ARM），與 Windows Environment Doctor 支援範圍一致。它沿用共用 `ExecutionContext`、
Planner、Executor、`ConfigurationManager`、`OllamaHTTPClient`、隔離 npm 設定的 `pnpm` 安裝、
依賴同步與 Widget 建置驗證，並將 Windows 專屬邏輯隔離如下：

- **不使用 Homebrew、不提升權限（UAC）、不依賴 `winget`**：`tool.homebrew` 會略過
  （`homebrew.skip`），Adapter 會拒絕 `homebrew.*` 操作，且全程不要求系統管理員權限、不修改登錄檔
  或全域 `PATH`，亦不假設環境具備 `winget`。
- **Repository 本機、使用者擁有的 `.setup/` runtime**：
  - `uv`：優先重用相容 `PATH` 或 `.setup/bootstrap-uv/uv.exe`／`.setup/runtimes/uv/uv.exe`；
    缺少時以 HTTPS（`curl.exe -q` 停用 curlrc）下載固定版本 Astral
    `uv-x86_64-pc-windows-msvc.zip`，驗證 SHA-256 與 ZIP 成員安全性（拒絕路徑穿越、磁碟機代號、
    Windows 保留裝置名稱、符號連結、重複項目與 ZIP 炸彈）後發布至 `.setup/runtimes/uv/`。
  - `api_python`：優先重用 `apps/api/.venv/Scripts/python.exe` 或相容的 64 位元 Python >= 3.13
    （自動略過未安裝的 Microsoft Store App Execution Alias 佔位檔，並支援 Windows Python Launcher
    `py`）；缺少或不相容時，透過已驗證的 `uv python install` 安裝受管 CPython 至 `.setup/python/`。
    `api.sync` 驗證 `apps/api/.venv`（`Scripts\python.exe` 與 `Lib\site-packages`），安全處理
    跨磁碟機路徑，並拒絕 NTFS reparse point／符號連結以及混用 POSIX（`bin/`）與 Windows（`Scripts/`）
    結構的殘留虛擬環境。
  - `node`：優先重用相容 `PATH` 或 `.setup/runtimes/node/node.exe`；缺少時下載符合 `.nvmrc`
    （`22` 或 `20`）的固定官方 Node.js Windows x64 `.zip`，驗證 SHA-256 與壓縮檔結構後發布至
    `.setup/runtimes/node/`。
  - `pnpm`：在所選 Node.js prefix 下解析 npm JavaScript 入口（`node_modules/npm/bin/npm-cli.js`），
    並以隔離暫存 npm 設定檔安裝精確 `packageManager` 版本至 `.setup/runtimes/pnpm/`。重用既有
    pnpm 時支援 `.cjs` 入口、對應相鄰 JS 檔的 `.cmd` 包裝器與獨立 `pnpm.exe`（皆經精確版本驗證）。
  - `ollama`：優先重用 `PATH` 或 `.setup/runtimes/ollama/ollama.exe`；缺少時下載固定官方
    `ollama-windows-amd64.zip`，驗證 SHA-256 與壓縮檔內容後發布至 `.setup/runtimes/ollama/`。
- **Windows 子程序、Job Object 與 Ollama 生命週期**：`InstallationCommandRunner` 使用固定參數與
  `shell=False`、`CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW`、有界 64 KiB 執行緒管線讀取、
  `PYTHONUTF8=1` 與 Win32 Job Object（`JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`），在逾時或取消時
  清理整個子程序樹，不依賴 POSIX PTY 或 UNIX signal。既有正常運作的 Ollama 服務（桌面應用程式或
  使用者自行啟動的 `ollama serve`）會直接重用，絕不認領或停止。需要啟動暫時 `ollama serve` 時，
  透過 Win32 `iphlpapi.GetExtendedTcpTable`（`TCP_TABLE_OWNER_PID_LISTENER`，涵蓋 IPv4 與 IPv6，
  拒絕 `0.0.0.0` 與 `::` 萬用監聽）確認監聽所有權，清理時僅終止本次登記的程序與 Job Object。
- **Windows 設定檔處理**：`ConfigurationManager` 保留 CRLF（`\r\n`）換行與選用的 UTF-8 BOM，
  拒絕 NTFS reparse point／符號連結，新檔透過 Win32 `MoveFileExW`（不覆蓋既有檔案）原子建立，
  既有檔案使用同目錄暫存檔原子替換，並以 `os.name == "posix"` 區隔 POSIX `chmod` 檢查，不將
  POSIX 權限位元錯誤等同於 Windows ACL。

WSL、Windows Server、Windows on ARM（`arm64`）、32 位元 Windows/Python、`winget`／MSI 安裝程式、
永久 Windows Service、Docker 與 GPU 驅動安裝不列為首版 Windows Setup Wizard 支援範圍。

### Bootstrap 入口（Phase 2.8）

腳本以自身位置定位 Repository，因此可從任意工作目錄使用絕對路徑啟動。

在 **macOS Apple Silicon** 或支援的 **Linux** 上：

```sh
bash tools/setup_cli/setup.sh --lang en --mode quick
bash tools/setup_cli/setup.sh --lang zh-TW --mode custom --dry-run
```

在 **原生 Windows 10 / Windows 11（64 位元 x64）** 上（Windows PowerShell 5.1+ 或 PowerShell 7+）：

```powershell
# 僅套用本次程序的 Execution Policy，不修改系統或使用者原則
powershell -NoProfile -ExecutionPolicy Bypass -File tools\setup_cli\setup.ps1 --lang en --mode quick
powershell -NoProfile -ExecutionPolicy Bypass -File tools\setup_cli\setup.ps1 --lang zh-TW --mode custom --dry-run

# 或使用 PowerShell 7+
pwsh -NoProfile -File tools\setup_cli\setup.ps1 --lang en --mode quick --dry-run
```

`setup.ps1` 不需要 Bash、WSL、Git Bash、`winget` 或系統管理員權限，也不會修改系統 PowerShell
Execution Policy。檔案採 UTF-8 with BOM 儲存以相容 Windows PowerShell 5.1，並對隔離模式 Python
呼叫加上 `-X utf8` 確保英文與繁體中文終端輸出正常；完整支援含空白、非 ASCII 字元與跨磁碟機的專案
路徑；透過 `PATH` 與 Windows Python Launcher（`py`）搜尋 Python 並避開 Microsoft Store App
Execution Alias 佔位檔；偵測到混用 POSIX／Windows 結構的 `tools/setup_cli/.venv` 時會安全拒絕而
不刪除；只有在確認缺少 `uv` 時才提供固定版本、經 SHA-256 驗證的 `uv-x86_64-pc-windows-msvc.zip`
下載至 `.setup/bootstrap-uv/`。

`setup.sh` 依自身位置定位 Repository，接受 Wizard 的語言、模式、dry-run、verbose 與 help 選項，支援
**macOS Apple Silicon** 與 **原生 Debian 12/13 或 Ubuntu 22.04/24.04 LTS（64 位元 x86_64，排除
WSL）**。平台專屬的 `stat`（BSD `-f` 與 GNU `-c`）、SHA-256（`shasum` 與 `sha256sum`）、`tar`、
PATH 回退、Apple CLT shim 探測與架構驗證皆依偵測平台分離。Help 與 dry-run 為唯讀；若 CLI 尚未
準備好，dry-run 只顯示準備計畫並以 exit code 2 結束，不下載工具、不建立 `.setup` 或虛擬環境，
也不同步依賴。
Bootstrap 會重用已驗證的 uv 與 Python。只有確認 uv 缺少時，才提供對應平台的固定 Astral 發行版
（macOS ARM64 為 `uv-aarch64-apple-darwin.tar.gz`，Linux x86_64 為
`uv-x86_64-unknown-linux-gnu.tar.gz`），並在放入 `.setup/bootstrap-uv/` 前驗證 SHA-256。若找不到
相容 Python（>=3.13，例如 Ubuntu 24.04 LTS 系統 Python 為 3.12），可提出使用 uv 將 CPython 3.13
安裝至 `.setup/python/`。流程不安裝 Homebrew、不呼叫 `sudo`、不修改系統 Python、不修改 shell
profile 或呼叫端 PATH；探測錯誤會停止，不會被當成工具缺少。Bootstrap 先取得整體確認，再對每項下載與鎖定依賴同步分別確認；非互動環境不能授權變更。

CLI 環境固定為 `tools/setup_cli/.venv`，與 `apps/api/.venv` 分離。只有路徑與 Python 身分有效的既有 CLI venv
才會重用；無效環境不會被刪除或重建。依賴準備使用受版本控制的 `tools/setup_cli/uv.lock` 與
`uv sync --project tools/setup_cli --locked`，明確指定 CLI venv 和所選 Python，並在同步期間停用 Python 下載。
同步前會再次檢查 lockfile，不會更新 lockfile。完成後共用 `cli_bootstrap_ready` 契約驗證，再啟動已準備好的 Wizard，
不會隱含執行第二次同步。Bootstrap 就緒只表示 CLI 可執行；Wizard 仍會重新取得計畫及個別授權，並不代表
Installation Ready。

既有 CLI venv 已通過 runtime readiness 時，Bootstrap 會直接啟動 Wizard，不要求 uv，也不再次同步。這項檢查只確認
CLI runtime 與入口可用，不會完整比對目前安裝的所有套件是否與 lockfile 一致；只有明確授權並執行 locked sync
後，才確認依賴鎖定一致性。已驗證的 repository-local `.setup/bootstrap-uv/uv` 會加入 Wizard 子程序的 PATH 以供重用，
不會修改呼叫端 PATH。

Exit Code 沿用 Wizard 契約：成功 0、失敗 1、未完成 2、取消 130。失敗時保留已完成成果，不嘗試 rollback。
Homebrew／Command Line Tools 準備及無效 venv 的自動修復仍未支援；最終版本在全新環境一次完成安裝的驗收尚未完成。
自動化測試不會執行真實工具安裝或依賴同步。

收到 SIGINT 時會轉送至 Bootstrap 自行建立的命令 controller，由 controller 有界地對本次命令程序群組傳送
TERM／KILL 並回收直接子程序；即使無法確認清理完成，仍保留 130 並輸出警告。SIGTERM 使用相同流程並保留 143。
刻意脫離管理程序群組的後代無法保證停止。
下載或環境同步取消後，管理版 Python 或 CLI venv 可能只完成一部分；Bootstrap 不會自動刪除或重建。重試前請檢查
`.setup` 與 `tools/setup_cli/.venv`。若無法確認暫存目錄仍屬於本次操作，會保留目錄並回報失敗，供人工檢查。

### 人工驗收紀錄與限制

Clean Environment 經過多輪程式修正與重試後才達 Installation Ready；這不代表最終版本已從全新環境一次安裝成功。

宿主機驗收中，Bootstrap help exit code 為 0，英文及繁體中文 Quick dry-run 均為 2。M01–M04 UI 回歸通過。
原始宿主機 Custom Mode 的 M05 情境已重跑：三項選擇全部拒絕後，精靈正確顯示 Ollama 服務尚待驗證及計畫受阻，沒有誤報設定變更。
整體計畫拒絕與必要個別授權拒絕流程正常，但未記錄其 exit code。受檢查的 `.env`、Widget 雜湊及 metadata 不變，
沒有新增受檢查的設定備份，也沒有 Ollama listener。

littleMac 的繁體中文 Quick/verbose 驗收中，Doctor 回報 12 PASS、3 WARNING、2 SKIPPED、0 FAIL、0 ERROR；Installation Ready 為 YES，
Wizard 與 Bootstrap exit code 均為 0。Action 結果為 21 SUCCESS、4 SKIPPED，沒有 FAILED、CANCELLED 或 BLOCKED。
工具、依賴及設定均成功重用；Widget verify 成功且未重建；拒絕兩項模型下載後，既有模型仍驗證成功；實際 Embedding Dimension 768 通過。
暫時 Ollama 服務成功啟動並清理。M20 的 `embedding.dimension.verify` 經過時間由 00:00 增至 00:01，成功時為 00:01，
下一個 Action 從 00:00 開始。長時間刷新及終止後時間凍結仍由 Rich 自動化測試驗證，本次實機觀察只有短操作。`.env` 與 Widget 的
SHA-256、mtime、size、mode 均不變；受檢查的備份目錄沒有新增檔案；前後均無 Ollama listener；Integrity Diff exit code 為 0。
驗收後可用磁碟空間為 8.1 GiB。

M21 的 littleMac clean dry-run 將 Apple Python 3.9.6 shim 正確分類為 Incompatible；英文與繁體中文均回傳 exit code 2。
M09 根因已在 production Bash 回歸中重現：Bash 3.2 會把未加括號的 `$UV_BOOTSTRAP_VERSION` 與緊接的繁中標點一起解析為變數名稱。
`setup.sh` 原始 bytes 是有效 UTF-8，並非檔案編碼損壞；兩處相鄰變數引用已加上大括號。實際 dry-run 與授權提示測試以嚴格 UTF-8
驗證輸出。M09 littleMac regression 使用實際 Bash 3.2.57 執行隔離的合成 Bootstrap 測試；SHA-256 為
`1915cd6dd241fb811b931a72c7547c60570988dab9cb628e5f19a98d38fe6467`。Clean dry-run 與拒絕 uv 授權兩項均通過（2/2、1.863 秒），
Exit 0，且沒有 Ollama Listener。這次是隔離測試，不是完整安裝。

Clean installation 的 D1、D2 兩次 uv 下載都持續收到資料，但超過原 300 秒期限：第一次 299,590 ms 下載 7,599,100／14,775,736 bytes，
第二次 299,682 ms 下載 8,336,371 bytes；curl 均回傳 28。D1 失敗後有獨立紀錄確認指定安裝與暫存資源已清理；D3 安裝前的指定資源檢查
確認 D2 後沒有殘留。兩項清理證據來自不同檢查。M22 將總下載期限改為 1,800 秒，
增加連續 60 秒低於 1,024 B/s 的低速限制，保留 15 秒連線期限及原有 TLS、checksum、archive 驗證。D3 的 uv 下載耗時 9 分 53 秒。
Node.js 安裝後版本探測曾逾時一次，之後透過 Wizard 內建重新診斷及重試成功；不代表首次安裝無錯誤。D3 最終為 23 SUCCESS、2 SKIPPED、
Installation Ready YES，實際 exit code 0。

後續 Ready Environment 驗收 E 為 21 SUCCESS、4 SKIPPED，沒有失敗、取消或阻擋，Installation Ready YES，實際 exit code 0。
既有工具及依賴均重用，兩個模型下載在拒絕授權後因模型已存在而略過，Widget 僅執行驗證。受檢查的設定檔與 Widget 的 SHA-256、大小、
mtime、權限均不變；模型 manifests、Repository manifests 與 lockfiles 不變，受檢查的備份目錄沒有新增檔案。暫時 Ollama 服務清理成功，
指定範圍的 Snapshot Diff exit code 為 0。這些比較僅涵蓋實際檢查的路徑，不代表完整檔案系統完全沒有變更。

Clean Environment 是移除指定安裝資源及快取後的 macOS ARM64 VM，不是全新安裝的作業系統；Homebrew 與 CLT 是既有前置條件。
Node.js 首次版本探測逾時原因尚未確認。未驗證正式 API、Dashboard、聊天推論或完整 Runtime 啟動；模型 manifest 比對也不是所有模型 blobs 的完整性驗證。

M05 的原始根因仍未確認，但原始宿主機操作情境的回歸已通過。M15/M16 最初 Node.js 與 Ollama 安裝後驗證失敗的根因仍未確認；
後續成功不證明先前失敗原因。M09 修正已有 production Bash 自動化回歸及上述 littleMac Bash 3.2.57 隔離測試證據。R04 的 Bash EOF／timeout 區分仍是時間啟發式，
R15 保留既有 identity 證據限制。唯讀 `npm config get` 不等同完整驗證 `npm install` 的行為。Fake Adapter/UI 測試（包括設定目標 binding）
不等同在暫存 Repository 實際寫入設定；此類驗收不得使用真實秘密。

Phase 2 準備安裝並驗證必要產物與設定，不會啟動 API、Dashboard 或永久 Ollama 服務。Installation Ready 不代表 Runtime Ready。
逐項問題審查紀錄應另存為驗收文件，不將 README 當成內部開發問題台帳。

在原生 Windows 11（`10.0.26200`、`amd64`、Python 3.14.7，專案位於 `E:` 槽而系統 Python 位於 `C:` 槽）
實機檢查中，`setup.ps1` 通過 PowerShell AST 語法與 UTF-8 BOM 檢查，`--help` 回傳 exit code 0，
英文與繁體中文 Quick dry-run 皆回傳 exit code 2，唯讀診斷為 `11 PASS, 3 WARNING, 0 FAIL, 3 SKIPPED, 0 ERROR`，
並正確產生 `Windows/amd64` 計畫（含 `homebrew.skip`、重用既有工具／依賴／設定與受保護的 Ollama 流程）。
新增的 34 項 Windows 單元測試與 PowerShell Bootstrap 測試（`test_installation_windows.py` 與
`test_bootstrap_windows.py`）全數通過，其餘 `setup_cli` 測試無回歸。全新乾淨 Windows 10/11 機器上的
實際外部網路下載與非沙盒 Ollama 模型拉取一次完成驗收，以及需 `SeCreateSymbolicLinkPrivilege` 的符號連結
回歸測試，仍待於乾淨 Windows 實機與 GitHub Actions `windows-latest` CI 確認。

### Phase 3 互動式 Launcher

Launcher 是前景互動式本機 profile，**目前僅支援 macOS Apple Silicon（`arm64`）**。支援本機 Ollama 作為聊天與嵌入模型供應商，
使用 SQLite、FAISS 與 inline jobs（`QUEUE_ENABLED=false`）。此支援範圍不會擴大 Doctor 或 Wizard 的平台支援，也不取代手動本機或 Docker 流程。

可在 repository 根目錄執行（以腳本路徑呼叫時也會自行定位 repository）：

```sh
bash tools/setup_cli/launch.sh
bash tools/setup_cli/launch.sh --lang en
bash tools/setup_cli/launch.sh --lang zh-TW
bash tools/setup_cli/launch.sh --no-browser
bash tools/setup_cli/launch.sh --lang en --no-browser
bash tools/setup_cli/launch.sh --verbose
bash tools/setup_cli/launch.sh --help
```

Launcher 公開選項為 `--lang en|zh-TW`、`--no-browser`、`--verbose` 與 `--help`。Wizard 專用的 `--mode`／`--dry-run`，以及 Doctor 專用的
`--format json` 都不是 Launcher 選項。Help 不會準備 CLI 環境、修改產品設定、啟動服務或開啟瀏覽器。一般 Launcher 操作需要互動式 Terminal；
非 TTY 執行會回報未完成，不會視為使用者授權，也不會留下需前景管理的服務。

Wizard 與 Launcher 共用 Bootstrap。必要時 Bootstrap 會準備隔離的 CLI 環境，並在所需下載或鎖定依賴同步前分別詢問授權，再交給固定 allowlist 目標。
CLI 環境（`tools/setup_cli/.venv`）與 API 環境（`apps/api/.venv`）分離。原有逐項安裝授權、設定預覽、executable 選擇及路徑檢查仍然有效。

一般流程如下：

```text
Bootstrap → Installation Readiness → 必要時經授權的 Setup Wizard
          → 重新驗證有效 context／安裝狀態 → Runtime Preflight
          → Runtime Startup → Runtime Ready → 互動選單 → 清理
```

Bootstrap Ready 代表 CLI 可執行。Installation Ready 代表必要安裝產物與設定通過檢查，不代表產品服務正在運行。缺少必要安裝條件時，可在明確同意後進入 Wizard；
UNVERIFIED 條件依 Runtime Preflight 規則判定，只有支援的 Ollama deferred verification 路徑可在初始 Ollama 檢查未完成時繼續。診斷 ERROR 會阻擋自動安裝。
Wizard 完成後，Launcher 會重新驗證有效 `ExecutionContext` 與安裝狀態，不沿用舊報告。Runtime Ready 是針對支援服務、模型存在性、Embedding Dimension 與適用健康證據的
新鮮整體檢查；不代表聊天推論、RAG、所有產品功能或正式部署已驗收。

服務依序為 Ollama、Backend API、Dashboard。預設連接埠為 11434、8000、3000；實際核准 loopback endpoint 依有效設定與 Preflight 決定。外部 Ollama 只有通過適用的
protocol、模型及維度檢查後才能重用；Launcher 不會停止或重新啟動外部 Ollama，也不會只因程序佔用連接埠就終止未知程序。外部 API 與 Dashboard listener 會視為衝突，不會接管。

在地化選單提供 **開啟 Dashboard**、**查看服務狀態**、**重新啟動服務**、**停止服務並離開**。Restart 需要明確確認，先清理舊有 Launcher 所擁有的服務，
再取得新的 Readiness 與 Preflight 證據並建立新 generation。前景健康檢查有界且定期執行；必要服務不健康會撤銷 Runtime Ready。沒有自動修復或重啟迴圈。
Stop 依反向依賴順序清理 Launcher 自行啟動的資源。無法確認程序所有權或清理結果時，會回報清理失敗，不宣稱已成功停止。刻意離開受管理程序群組的後代程序無法保證清理。

Launcher 不支援 Windows、Linux 或 Intel macOS；不管理雲端供應商、Docker 或 production services；此本機 profile 不支援 PostgreSQL 或外部 queue worker；也不提供背景 daemon、跨 Terminal session 管理、一般自動修復、升級、解除安裝、rollback、Agent Skills 或 GUI Launcher。這些限制不會取消 Doctor 對 Windows 的診斷支援，也不影響既有手動與 Docker 部署流程。

首次 Runtime Ready 後預設只開啟一次 Dashboard。`--no-browser` 會停用自動開啟，但不會關閉選單的手動操作。瀏覽器失敗不會使原本健康的 Runtime 失效；Restart 不會自動再開新視窗。

Ctrl+C 與 SIGTERM 會提出前景取消要求，Launcher 隨後嘗試有界清理。EOF 也會進入停止並離開流程。同步且有界的探測可能延遲取消；清理失敗優先於正常完成。Python Launcher Exit Code：

| Code | 意義 |
| --- | --- |
| 0 | 清理後正常完成 |
| 1 | 失敗或清理責任未完成 |
| 2 | 未完成或條件不支援 |
| 130 | 取消 |

Bash Bootstrap 尚在準備 CLI 時使用另一套訊號契約：SIGINT 保留 130，SIGTERM 保留 143。不要將 Bootstrap 準備階段結果與 Python Launcher 的 Runtime 結果混為一談。

#### Launcher 疑難排解

- **缺少 Homebrew 或 Command Line Tools：** 請自行準備；Bootstrap 不會安裝 Homebrew 或 Command Line Tools。
- **安裝計畫受阻或授權遭拒：** 查看結構化原因。重新診斷並檢視新計畫後，才決定是否再次授權。
- **Node.js 安裝後版本探測逾時：** 一般探測維持 3 秒；Node.js、pnpm、uv 與 Ollama 安裝後探測使用單次 15 秒上限。逾時不會重試探測或安裝。同步探測中的取消不保證立即生效；取消後不會交付成功的 context。
- **供應商、資料庫、搜尋、佇列或網路設定不支援：** 使用文件所列的本機 Ollama profile，或改用手動部署流程。Launcher 不會改寫既有部署設定。
- **連接埠衝突：** 安全確認 listener；Launcher 不會終止該程序或更換連接埠。
- **模型缺少或 Embedding Dimension 不符：** 使用已核准的 Setup 流程檢查模型與實際維度。Launcher 不會靜默下載模型或修改設定維度。
- **Startup 或清理失敗：** 保留診斷及清理結果。不要依連接埠／程序名稱 kill、刪除資料庫／設定檔，或一開始就重裝所有工具。安裝不是交易式操作，也不保證 rollback。

#### Phase 3 驗收紀錄

**實體 Mac。** 記錄的驗收涵蓋英文與繁體中文操作、Runtime 啟動與獨立 HTTP 健康檢查、Restart、Stop 與程序群組清理、重用並保留外部 Ollama、安全阻擋連接埠衝突，以及 Ctrl+C、SIGTERM、EOF 流程。
個別 Exit Code、每一項程序群組檢查與瀏覽器行為，並非全部都有獨立紀錄。

**littleMac 乾淨環境 VM。** 測試環境為 macOS 26.6.2 ARM64 VM、8 GiB RAM、4 CPU。初始沒有 Homebrew、uv、相容 Python、Node.js、pnpm 或 Ollama；Git、Command Line Tools 與 Homebrew 是人工準備的前置條件。
Bootstrap 成功準備 CLI，Launcher 引導進入 Wizard。第一次 Node.js 安裝後版本探測逾時，後續操作與 Runtime Startup 因而受阻。重新診斷後，核准重用與安裝流程完成：23 SUCCESS、2 SKIPPED、0 FAILED；
Installation Ready 與暫時服務清理成功，Wizard 隨後交還 Launcher 並達到 Runtime Ready。三項服務的獨立 HTTP 檢查通過。Restart 後記錄的六個服務 PID 與三個 PGID 均不存在，並建立新 generation、通過 HTTP 檢查。
首次 Ready 開啟 Safari；依使用者確認，Restart 沒有再開新視窗或分頁。Stop exit code 0；未觀察到三個服務連接埠、六個服務程序、三個程序群組或 Launcher 殘留。

littleMac 驗收發生於 A06 前且第一次探測失敗後；這不是最終 A06 版本從乾淨環境一次安裝成功的證據。

**A06 定向驗證。** 修正後在實體 Mac 使用隔離慢速 executable 走過 production probe path。預設探測於 3.01 秒回報 ERROR／TIMEOUT；安裝後探測於 4.12 秒通過，回報版本 22.24.0。這不是完整 Homebrew 安裝。首次執行延遲的原始原因仍未查明。

**A06 自動化回歸。** 最終 A06 程式版本執行 878 項：874 通過、4 項 Windows 專用測試略過、0 失敗、0 錯誤。Ruff lint、修改檔案 format check 與 `git diff --check` 通過。這些是本機自動化結果；尚未 Push 的版本沒有 GitHub CI 結果。
