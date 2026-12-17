from dataclasses import replace
from typing import Any

MESSAGES = {
    "en": {
        "title": "EmbAId Agent Environment Doctor",
        "summary": "Summary",
        "pass": "PASS",
        "warning": "WARNING",
        "fail": "FAIL",
        "skipped": "SKIPPED",
        "error": "ERROR",
        "check": "Check",
        "status": "Status",
        "details": "Details",
        "detected_version": "Detected Version",
        "required_version": "Required Version",
        "required": "Required",
        "model": "Model",
        "recommendation": "Recommendation",
        "yes": "Yes",
        "no": "No",
        "error_label": "Error",
        "exit_ok": "All required checks passed.",
    },
    "zh-TW": {
        "title": "EmbAId Agent 環境診斷",
        "summary": "診斷摘要",
        "pass": "通過",
        "warning": "警告",
        "fail": "失敗",
        "skipped": "略過",
        "error": "錯誤",
        "check": "檢查項目",
        "status": "狀態",
        "details": "詳細資訊",
        "detected_version": "偵測版本",
        "required_version": "需求版本",
        "required": "必要項目",
        "model": "模型名稱",
        "recommendation": "修正建議",
        "yes": "是",
        "no": "否",
        "error_label": "錯誤",
        "exit_ok": "所有必要檢查均已通過。",
    },
}

CHECK_NAMES = {
    "platform.support": ("Platform Support", "平台支援"),
    "tool.homebrew": ("Homebrew", "Homebrew"),
    "tool.node": ("Node.js", "Node.js"),
    "tool.pnpm": ("pnpm", "pnpm"),
    "tool.uv": ("uv", "uv"),
    "tool.python": ("Python", "Python"),
    "dependencies.frontend": ("Frontend Dependencies", "前端依賴套件"),
    "dependencies.api": ("Backend Dependencies", "後端依賴套件"),
    "config.env": ("Environment File", "環境設定檔"),
    "config.required": ("Required Configuration", "必要設定"),
    "config.provider": ("Model Provider", "模型供應商"),
    "ollama.installed": ("Ollama Installation", "Ollama 安裝狀態"),
    "ollama.service": ("Ollama Service", "Ollama 服務"),
    "ollama.chat_model": ("Chat Model (LLM)", "聊天模型（LLM）"),
    "ollama.embedding_model": ("Embedding Model", "嵌入模型"),
    "service.api": ("Backend API", "後端 API"),
    "service.frontend": ("Dashboard", "Dashboard"),
    "doctor.internal": ("Doctor", "Doctor"),
}

# Stable message keys keep language independent from the English diagnostic wording.
CATALOG = {
    "platform.supported": (
        "macOS Apple Silicon is supported.",
        "支援 macOS Apple Silicon。",
    ),
    "platform.supported.windows": (
        "Windows 10/11 (64-bit x64) is supported.",
        "支援 Windows 10/11（64 位元 x64）。",
    ),
    "platform.supported.linux": (
        "Debian 12/13 or Ubuntu 22.04/24.04 LTS (64-bit x86_64) is supported.",
        "支援 Debian 12/13 或 Ubuntu 22.04/24.04 LTS（64 位元 x86_64）。",
    ),
    "platform.unsupported": (
        "This host is outside the supported macOS Apple Silicon, Windows 10/11 (64-bit x64), and native Debian/Ubuntu LTS (64-bit x86_64) scope.",
        "目前主機不在支援的 macOS Apple Silicon、Windows 10/11（64 位元 x64）或原生 Debian/Ubuntu LTS（64 位元 x86_64）範圍內。",
    ),
    "platform.unsupported.windows": (
        "This Windows host is outside the supported Windows 10/11 (64-bit x64) scope.",
        "此 Windows 主機不在支援的 Windows 10/11（64 位元 x64）範圍內。",
    ),
    "platform.unsupported.linux": (
        "This Linux host is outside the supported native Debian 12/13 and Ubuntu 22.04/24.04 LTS (64-bit x86_64) scope.",
        "此 Linux 主機不在支援的原生 Debian 12/13 或 Ubuntu 22.04/24.04 LTS（64 位元 x86_64）範圍內。",
    ),
    "tool.homebrew.not_applicable": (
        "Homebrew is not applicable on this platform; check skipped.",
        "Homebrew 不適用於此平台，已略過檢查。",
    ),
    "tool.missing": ("{tool} is not installed.", "尚未安裝 {tool}。"),
    "tool.optional_missing": (
        "{tool} is not installed (optional).",
        "未安裝選用工具 {tool}。",
    ),
    "tool.execution_error": ("Could not inspect {tool}.", "無法檢查 {tool}。"),
    "tool.version_unparsed": (
        "Could not parse the {tool} version.",
        "無法解析 {tool} 版本。",
    ),
    "tool.version_mismatch": (
        "{tool} does not meet the required version.",
        "{tool} 版本不符合需求。",
    ),
    "tool.available": ("{tool} is available.", "{tool} 可使用。"),
    "dependencies.frontend.incomplete": (
        "Some frontend dependencies are not locally resolvable.",
        "部分前端依賴無法從本機解析。",
    ),
    "dependencies.frontend.prerequisite_missing": (
        "Node.js is missing, so frontend dependencies were not checked.",
        "缺少 Node.js，因此未檢查前端依賴。",
    ),
    "dependencies.frontend.execution_error": (
        "Frontend dependency inspection could not complete.",
        "前端依賴檢查執行失敗。",
    ),
    "dependencies.frontend.available": (
        "Representative frontend dependencies resolve locally.",
        "代表性的前端依賴可從本機解析。",
    ),
    "dependencies.api.missing_environment": (
        "The API virtual environment was not found.",
        "找不到 API 虛擬環境。",
    ),
    "dependencies.api.missing_interpreter": (
        "The API environment interpreter is missing.",
        "API 虛擬環境的 Python 執行檔不存在。",
    ),
    "dependencies.api.missing_site_packages": (
        "API packages could not be inspected.",
        "無法檢查 API 套件。",
    ),
    "dependencies.api.incomplete": (
        "Core API packages are not all discoverable.",
        "無法找到所有 API 核心套件。",
    ),
    "dependencies.api.execution_error": (
        "API dependency probe could not verify package availability.",
        "API 依賴探測未能確認套件狀態。",
    ),
    "dependencies.api.available": (
        "Core API packages are discoverable.",
        "可找到 API 核心套件。",
    ),
    "config.env.present": (
        "The API environment file is present.",
        "API 環境設定檔存在。",
    ),
    "config.env.missing": (
        "The API environment file is missing.",
        "找不到 API 環境設定檔。",
    ),
    "config.env.read_error": (
        "The API environment file could not be read.",
        "無法讀取 API 環境設定檔。",
    ),
    "config.required.missing": (
        "Required configuration values are missing or empty.",
        "必要設定值缺失或為空。",
    ),
    "config.required.present": (
        "Required configuration values are present.",
        "必要設定值均已填寫。",
    ),
    "config.defaults.unavailable": (
        "API setting defaults could not be read.",
        "無法讀取 API 設定預設值。",
    ),
    "config.provider.supported": (
        "Both model providers use Ollama.",
        "聊天與嵌入模型皆使用 Ollama。",
    ),
    "config.provider.unsupported": (
        "Configured providers are outside the Ollama-only scope.",
        "目前 Provider 設定超出 Ollama 診斷範圍。",
    ),
    "ollama.installation.missing": ("Ollama is not installed.", "尚未安裝 Ollama。"),
    "ollama.installation.error": (
        "Could not inspect the Ollama version.",
        "無法檢查 Ollama 版本。",
    ),
    "ollama.installation.context_unsupported": (
        "The provider cannot inspect its CLI in the selected environment.",
        "此 Provider 無法在選定的執行環境中檢查其 CLI。",
    ),
    "ollama.installation.version_unknown": (
        "Could not parse the Ollama version.",
        "無法解析 Ollama 版本。",
    ),
    "ollama.installation.available": ("Ollama is installed.", "Ollama 已安裝。"),
    "ollama.installation.not_selected": (
        "Ollama is not selected by configuration.",
        "設定未選用 Ollama。",
    ),
    "ollama.service.unreachable": (
        "Ollama service is not reachable.",
        "無法連線至 Ollama 服務。",
    ),
    "ollama.service.invalid_response": (
        "Ollama returned an invalid response.",
        "Ollama 回應格式無效。",
    ),
    "ollama.service.available": ("Ollama service is reachable.", "Ollama 服務可連線。"),
    "ollama.service.url_not_loopback": (
        "Ollama URL is outside the loopback scope.",
        "Ollama URL 不在本機 loopback 範圍。",
    ),
    "ollama.service.url_invalid": (
        "Ollama URL is invalid or unsupported.",
        "Ollama URL 無效或不受支援。",
    ),
    "ollama.service.not_selected": (
        "Ollama service check was skipped because it is not selected.",
        "設定未選用 Ollama，因此略過服務檢查。",
    ),
    "ollama.model.service_unavailable": (
        "Model was not checked because Ollama is unavailable.",
        "Ollama 無法連線，因此未檢查模型。",
    ),
    "ollama.model.present": (
        "Configured model name is present.",
        "設定的模型名稱存在。",
    ),
    "ollama.model.missing": (
        "Configured model name is not present.",
        "找不到設定的模型名稱。",
    ),
    "ollama.download.progress": (
        "Preparing the selected Ollama model.",
        "正在準備所選 Ollama 模型。",
    ),
    "ollama.service.starting": (
        "Starting a temporary Ollama service.",
        "正在啟動暫時 Ollama 服務。",
    ),
    "ollama.chat_model.not_selected": (
        "No Ollama chat model is configured.",
        "未設定 Ollama 聊天模型。",
    ),
    "ollama.embedding_model.not_selected": (
        "No Ollama embedding model is configured.",
        "未設定 Ollama 嵌入模型。",
    ),
    "service.api.available": (
        "Backend API liveness endpoint is responding.",
        "後端 API 存活端點有回應。",
    ),
    "service.api.unavailable": (
        "Backend API liveness endpoint is unavailable.",
        "後端 API 存活端點無法連線。",
    ),
    "service.frontend.available": ("Dashboard is responding.", "Dashboard 有回應。"),
    "service.frontend.unavailable": (
        "Dashboard is unavailable.",
        "Dashboard 無法連線。",
    ),
    "planner.action.reuse": ("Reuse the existing item.", "沿用現有項目。"),
    "planner.action.install": ("Install the selected tool.", "安裝所選工具。"),
    "planner.action.sync": (
        "Synchronize locked dependencies.",
        "依鎖定檔同步依賴套件。",
    ),
    "planner.action.configure": ("Configure the selected setting.", "設定所選項目。"),
    "planner.action.backup": ("Back up the current configuration.", "備份目前設定。"),
    "planner.action.download": (
        "Download the selected model if still missing.",
        "僅在重新確認模型仍缺少時下載。",
    ),
    "planner.action.build": ("Build the Widget bundle.", "建置 Widget Bundle。"),
    "planner.action.verify": ("Verify the selected requirement.", "驗證所選條件。"),
    "planner.action.skip": ("Skip this optional item.", "略過此選用項目。"),
    "planner.action.start_temporary_service": (
        "Start a temporary service owned by this setup run.",
        "暫時啟動由本次設定流程管理的服務。",
    ),
    "planner.action.stop_temporary_service": (
        "Stop the temporary service started by this setup run.",
        "停止由本次設定流程啟動的暫時服務。",
    ),
    "planner.checks.invalid": (
        "Doctor results contain unknown or duplicate checks.",
        "Doctor 結果含有未知或重複的檢查項目。",
    ),
    "planner.check.missing": (
        "A required Doctor check is missing.",
        "缺少必要的 Doctor 檢查結果。",
    ),
    "planner.check.error": (
        "A diagnostic check failed; dependent changes are blocked.",
        "診斷檢查發生錯誤，相關變更已阻止。",
    ),
    "planner.platform.unsupported": (
        "This installer supports macOS Apple Silicon, native Windows 10/11 (64-bit x64), and native Debian 12/13 or Ubuntu 22.04/24.04 LTS (64-bit x86_64) only.",
        "此安裝規劃器僅支援 macOS Apple Silicon、原生 Windows 10/11（64 位元 x64）與原生 Debian 12/13 或 Ubuntu 22.04/24.04 LTS（64 位元 x86_64）。",
    ),
    "planner.requirements.unavailable": (
        "Repository version requirements could not be read.",
        "無法讀取 Repository 版本需求。",
    ),
    "planner.requirements.version_conflict": (
        "The Doctor version result conflicts with the repository requirement.",
        "Doctor 偵測到的版本與 Repository 需求不一致。",
    ),
    "planner.choice.required": (
        "Choose whether this required tool should be installed.",
        "請選擇是否安裝此必要工具。",
    ),
    "planner.homebrew.route_unselected": (
        "Homebrew may be prepared, but tool installation routes remain independently selected.",
        "可準備 Homebrew，但各工具的安裝路線仍須分別選擇。",
    ),
    "planner.ollama.homebrew_missing": (
        "Ollama installation requires Homebrew, which is not installed. Prepare Homebrew manually, then rerun diagnostics; this Wizard does not install Homebrew or Command Line Tools.",
        "安裝 Ollama 需要 Homebrew，但目前未安裝。請自行準備 Homebrew 後重新執行診斷；此 Wizard 不會安裝 Homebrew 或 Command Line Tools。",
    ),
    "planner.ollama.homebrew_unverified": (
        "Homebrew is required for the selected Ollama installation route, but its state could not be verified. Resolve the diagnostic and rerun the Wizard.",
        "目前 Ollama 安裝路線需要 Homebrew，但無法確認 Homebrew 狀態。請先處理診斷問題，再重新執行 Wizard。",
    ),
    "planner.tool.unverified": (
        "The tool state needs verification before dependent work.",
        "工具狀態仍待確認，相關操作暫停。",
    ),
    "planner.pnpm.runtime_unverified": (
        "pnpm cannot be selected without a compatible Node.js runtime.",
        "缺少相容 Node.js，無法選定 pnpm 執行環境。",
    ),
    "planner.api_python.uv_required": (
        "Preparing managed API Python requires uv to be available or selected.",
        "準備管理版 API Python 需要先具備或選擇安裝 uv。",
    ),
    "planner.frontend.unverified": (
        "Frontend dependencies remain unverified.",
        "前端依賴仍未完成驗證。",
    ),
    "planner.api.unverified": (
        "API dependencies remain unverified.",
        "API 依賴仍未完成驗證。",
    ),
    "planner.widget.build_unavailable": (
        "Widget build tools are not selected.",
        "尚未選定 Widget 建置工具。",
    ),
    "planner.configuration.invalid": (
        "Configuration is invalid and will not be overwritten automatically.",
        "設定無效，Planner 不會自動覆寫。",
    ),
    "planner.configuration.inconsistent": (
        "Configuration facts conflict with Doctor results.",
        "設定資訊與 Doctor 結果矛盾。",
    ),
    "planner.configuration.unverified": (
        "Configuration needs explicit verification.",
        "必要設定仍需明確驗證。",
    ),
    "planner.configuration.choice_required": (
        "Custom setup requires an explicit choice before creating missing configuration.",
        "自訂安裝需先明確選擇，才能建立缺少的設定。",
    ),
    "planner.configuration.jwt_unverified": (
        "JWT Secret validity was not independently confirmed.",
        "JWT Secret 尚未經獨立確認有效。",
    ),
    "planner.provider.unsupported": (
        "A non-Ollama provider selection will not be replaced silently.",
        "目前不是 Ollama 供應商；不會在未確認時替換。",
    ),
    "planner.models.unknown": (
        "Model selection is unknown; no model will be downloaded.",
        "模型選擇未知，因此不會下載模型。",
    ),
    "planner.models.change_confirmation": (
        "Changing an existing model selection needs individual confirmation.",
        "變更既有模型選擇需要個別確認。",
    ),
    "planner.ollama.unverified": (
        "Ollama installation needs verification.",
        "Ollama 安裝狀態仍待驗證。",
    ),
    "planner.ollama.service_unverified": (
        "Ollama service availability needs verification.",
        "Ollama 服務可用性仍待驗證。",
    ),
    "planner.ollama.url_invalid": (
        "The configured Ollama URL is invalid; service changes are blocked.",
        "Ollama URL 無效，已阻止服務相關操作。",
    ),
    "planner.ollama.endpoint_unknown": (
        "The effective Ollama endpoint is unknown; service and model actions are blocked.",
        "無法確認實際 Ollama 端點，已阻止服務與模型操作。",
    ),
    "planner.model.unverified": (
        "Model availability needs verification before any download.",
        "下載前必須先重新確認模型狀態。",
    ),
    "planner.model.recheck": (
        "Recheck the model before deciding whether to download.",
        "先重新檢查模型，再決定是否下載。",
    ),
    "planner.optional_service.error": (
        "An optional runtime service check failed.",
        "選用執行服務檢查發生錯誤。",
    ),
    "planner.embedding.dimension_confirmation": (
        "Changing the embedding dimension needs individual confirmation.",
        "變更嵌入維度需要個別確認。",
    ),
    "planner.embedding.index_compatibility_unknown": (
        "Changing the embedding model may make existing vector indexes incompatible; index state is unknown.",
        "變更嵌入模型可能使既有向量索引不相容；目前尚未確認索引狀態。",
    ),
    "planner.bootstrap.unverified": (
        "Bootstrap readiness must be verified before Wizard execution.",
        "Wizard 執行前必須驗證 Bootstrap 就緒狀態。",
    ),
    "planner.graph.invalid": (
        "The generated action graph is invalid.",
        "產生的操作依賴圖無效。",
    ),
    "executor.plan.blocked": (
        "The plan has blocking issues and cannot be executed.",
        "安裝計畫包含阻擋問題，無法執行。",
    ),
    "executor.plan.invalid": (
        "The plan is empty or structurally invalid.",
        "安裝計畫為空或結構無效。",
    ),
    "executor.context.mismatch": (
        "The execution context does not match the planned repository.",
        "執行環境與計畫指定的 Repository 不一致。",
    ),
    "executor.target.unsupported": (
        "This execution target is outside the supported installer scope.",
        "此執行目標不在安裝器支援範圍內。",
    ),
    "executor.adapter.unsupported": (
        "The installer does not support this target or operation.",
        "安裝器不支援此目標或操作。",
    ),
    "executor.authorization.invalid": (
        "The required execution approval is invalid or missing.",
        "必要的執行授權無效或缺少。",
    ),
    "executor.authorization.required": (
        "Confirm this exact plan before execution.",
        "執行前必須確認此安裝計畫。",
    ),
    "executor.authorization.mismatch": (
        "The approval belongs to a different plan.",
        "此授權對應另一份安裝計畫。",
    ),
    "executor.action.started": ("Operation started.", "操作已開始。"),
    "executor.action.succeeded": ("Operation completed.", "操作已完成。"),
    "executor.action.failed": ("Operation failed.", "操作失敗。"),
    "executor.action.skipped": ("Operation was skipped.", "操作已略過。"),
    "executor.action.cancelled": ("Operation was cancelled.", "操作已取消。"),
    "executor.action.blocked": ("Operation was blocked.", "操作已阻擋。"),
    "executor.cleanup.incomplete": (
        "Temporary resource cleanup did not complete.",
        "暫時資源未能完成清理。",
    ),
    "executor.cleanup.resource_still_owned": (
        "This run still owns a temporary resource.",
        "本次流程仍持有暫時資源。",
    ),
    "executor.progress.callback_failed": (
        "Progress reporting stopped after a callback error.",
        "進度回報發生錯誤，後續通知已停止。",
    ),
    "executor.progress.invalid_adapter_event": (
        "An installer progress event was ignored because it was invalid.",
        "安裝器回報的進度事件無效，已忽略。",
    ),
    "executor.installation_result.invalid": (
        "Final installation evidence did not satisfy the result contract.",
        "最終安裝證據不符合結果契約。",
    ),
    "doctor.internal.error": (
        "Doctor could not complete diagnostics.",
        "Doctor 無法完成診斷。",
    ),
}

RECOMMENDATIONS = {
    "en": {
        "platform.unsupported": (
            "Use macOS on Apple Silicon, native 64-bit Windows 10/11 (x64), or native 64-bit Debian 12/13 / Ubuntu 22.04/24.04 LTS (x86_64) for the supported profile."
        ),
        "platform.unsupported.windows": (
            "Use native 64-bit Windows 10 or Windows 11 (x64) with 64-bit Python."
        ),
        "platform.unsupported.linux": (
            "Use native 64-bit Debian 12/13 or Ubuntu 22.04/24.04 LTS (x86_64, non-WSL) with 64-bit Python."
        ),
        "tool.missing": "Install {tool} if your selected workflow needs it.",
        "tool.optional_missing": "Install {tool} only if your workflow needs it.",
        "tool.execution_error": "Check that {tool} is executable.",
        "tool.version_mismatch": "Install or upgrade {tool} to the required version.",
        "config.required.missing": "Fill the required model settings in apps/api/.env.",
        "config.defaults.unavailable": "Check apps/api/src/config.py and rerun the doctor.",
        "config.env.read_error": "Check file access; the doctor will not print the file contents.",
        "config.env.missing": "The process environment was also checked for effective values.",
        "config.provider.unsupported": (
            "Use Ollama for chat and embedding providers in this profile."
        ),
        "dependencies.frontend.incomplete": (
            "Run the frozen pnpm install documented in the README, then rerun the doctor."
        ),
        "dependencies.frontend.execution_error": "Check Node.js and rerun the doctor.",
        "dependencies.api.missing_environment": (
            "From apps/api, run `uv sync --frozen --extra dev`."
        ),
        "dependencies.api.missing_interpreter": (
            "Run `uv sync --frozen --extra dev` from apps/api."
        ),
        "dependencies.api.missing_site_packages": (
            "Run `uv sync --frozen --extra dev` from apps/api."
        ),
        "dependencies.api.incomplete": (
            "From apps/api, run `uv sync --frozen --extra dev`, then rerun the doctor."
        ),
        "dependencies.api.execution_error": "Check the API environment and rerun the doctor.",
        "ollama.installation.missing": "Install Ollama if you plan to use local models.",
        "ollama.installation.error": "Check the Ollama installation and try again.",
        "ollama.installation.context_unsupported": (
            "Use a provider adapter that supports the selected execution context."
        ),
        "ollama.service.unreachable": "Start Ollama and confirm OLLAMA_BASE_URL.",
        "ollama.service.invalid_response": "Confirm the configured loopback service is Ollama.",
        "ollama.service.url_invalid": (
            "Use an HTTP(S) loopback URL without credentials, query, or fragment."
        ),
        "ollama.service.url_not_loopback": (
            "Use an HTTP(S) loopback URL without credentials, query, or fragment."
        ),
        "ollama.model.missing": "Pull this model when ready; the doctor will not download it.",
        "service.api.unavailable": (
            "Start the API using the README instructions. /health checks liveness only."
        ),
        "service.frontend.unavailable": (
            "Start the Dashboard development server if you want to check it."
        ),
        "doctor.internal.error": "Check the doctor installation and repository configuration.",
    },
    "zh-TW": {
        "platform.unsupported": (
            "請使用 macOS Apple Silicon、原生 64 位元 Windows 10/11（x64）或原生 64 位元 Debian 12/13 / Ubuntu 22.04/24.04 LTS（x86_64）執行支援的配置。"
        ),
        "platform.unsupported.windows": (
            "請使用原生 64 位元 Windows 10 或 Windows 11（x64）與 64 位元 Python。"
        ),
        "platform.unsupported.linux": (
            "請使用原生 64 位元 Debian 12/13 或 Ubuntu 22.04/24.04 LTS（x86_64，非 WSL）與 64 位元 Python。"
        ),
        "tool.missing": "若目前流程需要，請安裝 {tool}。",
        "tool.optional_missing": "只有目前流程需要時才安裝 {tool}。",
        "tool.execution_error": "確認 {tool} 命令可以執行。",
        "tool.version_mismatch": "安裝或升級 {tool} 至需求版本。",
        "config.required.missing": "請在 apps/api/.env 填入必要的模型設定。",
        "config.defaults.unavailable": "請檢查 apps/api/src/config.py 後重新診斷。",
        "config.env.read_error": "請檢查檔案讀取權限；Doctor 不會輸出檔案內容。",
        "config.env.missing": "Doctor 也已檢查程序環境變數中的有效設定。",
        "config.provider.unsupported": "此支援設定需使用 Ollama 聊天與嵌入模型供應商。",
        "dependencies.frontend.incomplete": "依照文件執行 frozen pnpm 安裝後重新檢查。",
        "dependencies.frontend.execution_error": "請檢查 Node.js 後重新診斷。",
        "dependencies.api.missing_environment": (
            "請在 apps/api 執行 `uv sync --frozen --extra dev`。"
        ),
        "dependencies.api.missing_interpreter": (
            "請在 apps/api 執行 `uv sync --frozen --extra dev`。"
        ),
        "dependencies.api.missing_site_packages": (
            "請在 apps/api 執行 `uv sync --frozen --extra dev`。"
        ),
        "dependencies.api.incomplete": (
            "請在 apps/api 執行 `uv sync --frozen --extra dev`，再重新檢查。"
        ),
        "dependencies.api.execution_error": "請檢查 API 虛擬環境後重新診斷。",
        "ollama.installation.missing": "若要使用本機模型，請安裝 Ollama。",
        "ollama.installation.error": "請檢查 Ollama 安裝狀態後再試。",
        "ollama.installation.context_unsupported": (
            "請使用支援所選執行環境的 Provider adapter。"
        ),
        "ollama.service.unreachable": "啟動 Ollama 並確認 OLLAMA_BASE_URL。",
        "ollama.service.invalid_response": "請確認設定的 loopback 服務為 Ollama。",
        "ollama.service.url_invalid": "請使用不含認證、query 或 fragment 的 HTTP(S) loopback URL。",
        "ollama.service.url_not_loopback": (
            "請使用不含認證、query 或 fragment 的 HTTP(S) loopback URL。"
        ),
        "ollama.model.missing": "準備好後再下載此模型；Doctor 不會下載模型。",
        "service.api.unavailable": "依 README 指示啟動 API。`/health` 僅檢查存活狀態。",
        "service.frontend.unavailable": "如需檢查 Dashboard，請啟動其開發伺服器。",
        "doctor.internal.error": "檢查 Doctor 安裝與 repository 設定。",
    },
}

WINDOWS_RECOMMENDATIONS = {
    "en": {
        "tool.missing": (
            "Install {tool} on Windows (for example via the official installer or winget), "
            "verify PATH, and open a new terminal."
        ),
        "tool.execution_error": (
            "Check that {tool} is executable on Windows and not blocked by PATH, PATHEXT, "
            "or a broken virtual environment."
        ),
        "tool.version_mismatch": (
            "Install or upgrade {tool} to the required version on Windows and check PATH precedence."
        ),
        "config.required.missing": "Fill the required model settings in apps\\api\\.env.",
        "dependencies.frontend.incomplete": (
            "From the repository root, run `pnpm install --frozen-lockfile`, then rerun the doctor."
        ),
        "dependencies.api.missing_environment": (
            "From apps\\api in PowerShell or cmd, run `uv sync --frozen --extra dev`."
        ),
        "dependencies.api.missing_interpreter": (
            "From apps\\api in PowerShell or cmd, run `uv sync --frozen --extra dev`."
        ),
        "dependencies.api.missing_site_packages": (
            "From apps\\api in PowerShell or cmd, run `uv sync --frozen --extra dev`."
        ),
        "dependencies.api.incomplete": (
            "From apps\\api in PowerShell or cmd, run `uv sync --frozen --extra dev`, then rerun the doctor."
        ),
        "ollama.installation.missing": (
            "Install Ollama for Windows, confirm `ollama.exe` is on PATH, and open a new terminal."
        ),
        "ollama.service.unreachable": (
            "Start the Ollama app (or run `ollama serve`) on Windows and confirm OLLAMA_BASE_URL."
        ),
    },
    "zh-TW": {
        "tool.missing": (
            "請在 Windows 安裝 {tool}（例如官方安裝程式或 winget），確認 PATH 設定並重新開啟終端機。"
        ),
        "tool.execution_error": (
            "請確認 {tool} 在 Windows 可正常執行，且未受 PATH、PATHEXT 或損壞的虛擬環境影響。"
        ),
        "tool.version_mismatch": (
            "請在 Windows 安裝或升級 {tool} 至需求版本，並確認 PATH 優先順序。"
        ),
        "config.required.missing": "請在 apps\\api\\.env 填入必要的模型設定。",
        "dependencies.frontend.incomplete": (
            "請在專案根目錄執行 `pnpm install --frozen-lockfile`，再重新檢查。"
        ),
        "dependencies.api.missing_environment": (
            "請在 PowerShell 或 cmd 切換至 apps\\api 執行 `uv sync --frozen --extra dev`。"
        ),
        "dependencies.api.missing_interpreter": (
            "請在 PowerShell 或 cmd 切換至 apps\\api 執行 `uv sync --frozen --extra dev`。"
        ),
        "dependencies.api.missing_site_packages": (
            "請在 PowerShell 或 cmd 切換至 apps\\api 執行 `uv sync --frozen --extra dev`。"
        ),
        "dependencies.api.incomplete": (
            "請在 PowerShell 或 cmd 切換至 apps\\api 執行 `uv sync --frozen --extra dev`，再重新檢查。"
        ),
        "ollama.installation.missing": (
            "請安裝 Windows 版 Ollama，確認 `ollama.exe` 已加入 PATH 並重新開啟終端機。"
        ),
        "ollama.service.unreachable": (
            "請在 Windows 啟動 Ollama 應用程式（或執行 `ollama serve`）並確認 OLLAMA_BASE_URL。"
        ),
    },
}

LINUX_RECOMMENDATIONS = {
    "en": {
        "tool.missing": (
            "Install {tool} on Linux (for example via apt or the official Linux installer for Debian/Ubuntu), "
            "verify PATH, and open a new shell."
        ),
        "tool.execution_error": (
            "Check that {tool} is executable on Linux (`chmod +x`), on PATH, "
            "and not blocked by a broken symlink or virtual environment."
        ),
        "tool.version_mismatch": (
            "Install or upgrade {tool} to the required version on Linux and check PATH precedence."
        ),
        "dependencies.frontend.incomplete": (
            "From the repository root, run `pnpm install --frozen-lockfile`, then rerun the doctor."
        ),
        "dependencies.api.missing_environment": (
            "From apps/api, run `uv sync --frozen --extra dev`."
        ),
        "dependencies.api.missing_interpreter": (
            "From apps/api, run `uv sync --frozen --extra dev`."
        ),
        "dependencies.api.missing_site_packages": (
            "From apps/api, run `uv sync --frozen --extra dev`."
        ),
        "dependencies.api.incomplete": (
            "From apps/api, run `uv sync --frozen --extra dev`, then rerun the doctor."
        ),
        "ollama.installation.missing": (
            "Install Ollama for Linux (see the official Linux install instructions), "
            "confirm `ollama` is on PATH, and open a new shell."
        ),
        "ollama.service.unreachable": (
            "Start the Ollama service on Linux (for example `sudo systemctl start ollama` or `ollama serve`) "
            "and confirm OLLAMA_BASE_URL."
        ),
    },
    "zh-TW": {
        "tool.missing": (
            "請在 Linux 安裝 {tool}（例如透過 apt 或官方 Linux 安裝方式），確認 PATH 設定並重新開啟終端機。"
        ),
        "tool.execution_error": (
            "請確認 {tool} 在 Linux 具備執行權限、位於 PATH 中，且未受損壞的符號連結或虛擬環境影響。"
        ),
        "tool.version_mismatch": (
            "請在 Linux 安裝或升級 {tool} 至需求版本，並確認 PATH 優先順序。"
        ),
        "dependencies.frontend.incomplete": (
            "請在專案根目錄執行 `pnpm install --frozen-lockfile`，再重新檢查。"
        ),
        "dependencies.api.missing_environment": (
            "請在 apps/api 執行 `uv sync --frozen --extra dev`。"
        ),
        "dependencies.api.missing_interpreter": (
            "請在 apps/api 執行 `uv sync --frozen --extra dev`。"
        ),
        "dependencies.api.missing_site_packages": (
            "請在 apps/api 執行 `uv sync --frozen --extra dev`。"
        ),
        "dependencies.api.incomplete": (
            "請在 apps/api 執行 `uv sync --frozen --extra dev`，再重新檢查。"
        ),
        "ollama.installation.missing": (
            "請安裝 Linux 版 Ollama（參考官方 Linux 安裝說明），確認 `ollama` 已加入 PATH 並重新開啟終端機。"
        ),
        "ollama.service.unreachable": (
            "請在 Linux 啟動 Ollama 服務（例如 `sudo systemctl start ollama` 或 `ollama serve`）並確認 OLLAMA_BASE_URL。"
        ),
    },
}

PLATFORM_RECOMMENDATIONS = {
    "Windows": WINDOWS_RECOMMENDATIONS,
    "Linux": LINUX_RECOMMENDATIONS,
}


def messages(language: str) -> dict[str, str]:
    return MESSAGES.get(language, MESSAGES["en"])


WIZARD_MESSAGES = {
    "en": {
        "wizard.title": "EmbAId Agent Setup Wizard",
        "wizard.yes": "yes",
        "wizard.no": "no",
        "wizard.status.pending": "PENDING",
        "wizard.status.running": "RUNNING",
        "wizard.status.success": "SUCCESS",
        "wizard.status.failed": "FAILED",
        "wizard.status.skipped": "SKIPPED",
        "wizard.status.cancelled": "CANCELLED",
        "wizard.status.blocked": "BLOCKED",
        "wizard.status.incomplete": "INCOMPLETE",
        "wizard.elapsed": "Elapsed",
        "wizard.not_required": "not required",
        "wizard.action.reuse": "REUSE",
        "wizard.action.install": "INSTALL",
        "wizard.action.sync": "SYNC",
        "wizard.action.configure": "CONFIGURE",
        "wizard.action.backup": "BACKUP",
        "wizard.action.download": "DOWNLOAD",
        "wizard.action.build": "BUILD",
        "wizard.action.verify": "VERIFY",
        "wizard.action.skip": "SKIP",
        "wizard.action.start_temporary_service": "START TEMPORARY SERVICE",
        "wizard.action.stop_temporary_service": "STOP TEMPORARY SERVICE",
        "wizard.action_name.other": "Other operation",
        "wizard.action_name.platform.verify": "Verify supported platform",
        "wizard.action_name.bootstrap.verify": "Verify setup CLI readiness",
        "wizard.action_name.homebrew.reuse": "Reuse Homebrew",
        "wizard.action_name.homebrew.install": "Install Homebrew",
        "wizard.action_name.homebrew.skip": "Skip Homebrew",
        "wizard.action_name.node.reuse": "Reuse Node.js",
        "wizard.action_name.node.install": "Install Node.js",
        "wizard.action_name.node.verify": "Verify Node.js",
        "wizard.action_name.pnpm.reuse": "Reuse pnpm",
        "wizard.action_name.pnpm.install": "Install pnpm",
        "wizard.action_name.pnpm.verify": "Verify pnpm",
        "wizard.action_name.uv.reuse": "Reuse uv",
        "wizard.action_name.uv.install": "Install uv",
        "wizard.action_name.uv.verify": "Verify uv",
        "wizard.action_name.api_python.reuse": "Reuse API Python",
        "wizard.action_name.api_python.install": "Prepare API Python",
        "wizard.action_name.api_python.verify": "Verify API Python",
        "wizard.action_name.frontend.reuse": "Reuse frontend dependencies",
        "wizard.action_name.frontend.sync": "Sync frontend dependencies",
        "wizard.action_name.frontend.verify": "Verify frontend dependencies",
        "wizard.action_name.api.reuse": "Reuse API dependencies",
        "wizard.action_name.api.sync": "Sync API dependencies",
        "wizard.action_name.api.verify": "Verify API dependencies",
        "wizard.action_name.widget.build": "Build Widget bundle",
        "wizard.action_name.widget.verify": "Verify Widget bundle",
        "wizard.action_name.service.api.reuse": "Reuse API service",
        "wizard.action_name.service.api.skip": "Skip API service check",
        "wizard.action_name.service.api.verify": "Verify API service",
        "wizard.action_name.service.frontend.reuse": "Reuse frontend service",
        "wizard.action_name.service.frontend.skip": "Skip frontend service check",
        "wizard.action_name.service.frontend.verify": "Verify frontend service",
        "wizard.action_name.config.reuse": "Reuse configuration",
        "wizard.action_name.config.verify": "Verify configuration",
        "wizard.action_name.config.configure.backup": "Back up configuration",
        "wizard.action_name.config.configure": "Write configuration",
        "wizard.action_name.config.configure.verify": "Verify configuration",
        "wizard.action_name.config.models.backup": "Back up model settings",
        "wizard.action_name.config.models.configure": "Update model settings",
        "wizard.action_name.config.models.verify": "Verify model settings",
        "wizard.action_name.ollama.verify": "Verify Ollama installation",
        "wizard.action_name.ollama.reuse": "Reuse Ollama",
        "wizard.action_name.ollama.install": "Install Ollama",
        "wizard.action_name.ollama.service.verify": "Verify Ollama service",
        "wizard.action_name.ollama.service.start_temp": "Start temporary Ollama service",
        "wizard.action_name.ollama.service.stop_temp": "Stop temporary Ollama service",
        "wizard.action_name.model.chat.verify": "Check chat model",
        "wizard.action_name.model.chat.download": "Download chat model",
        "wizard.action_name.model.chat.final_verify": "Verify chat model",
        "wizard.action_name.model.embedding.verify": "Check embedding model",
        "wizard.action_name.model.embedding.download": "Download embedding model",
        "wizard.action_name.model.embedding.final_verify": "Verify embedding model",
        "wizard.action_name.embedding.dimension.verify": "Verify embedding dimension",
        "wizard.action_name.installation.verify": "Verify installation readiness",
        "wizard.condition.always": "always",
        "wizard.condition.if_checks_fail": "if checks fail",
        "wizard.condition.if_action_started": "if action started",
        "wizard.condition_checks": "Condition checks: {value}",
        "wizard.condition_action": "Condition action: {value}",
        "wizard.condition_sources": "Condition evidence sources: {value}",
        "wizard.change_current_value": "current value: {value}",
        "wizard.language": "Choose language",
        "wizard.mode": "Choose setup mode",
        "wizard.quick": "Quick setup",
        "wizard.custom": "Custom setup",
        "wizard.doctor": "Environment diagnostics",
        "wizard.plan": "Installation plan",
        "wizard.preview": "Configuration preview",
        "wizard.preview_failed": "The configuration preview could not be validated; no changes will run.",
        "wizard.configuration_changed_reinspect": "Configuration changed after diagnostics; review a fresh plan before proceeding.",
        "wizard.environment_evidence_changed_reinspect": "Tool or service evidence changed or could not be confirmed after approval; run diagnostics again and review a fresh plan.",
        "wizard.cleanup_requires_attention": "A temporary resource may still be active. Resolve the cleanup issue before retrying setup.",
        "wizard.confirm_plan": "Approve this exact plan?",
        "wizard.confirm_action": "Approve this individual operation?",
        "wizard.required_consent_missing": "A required individual approval was declined; execution was not started.",
        "wizard.confirm_yes": "[y/N]",
        "wizard.confirm_no": "n",
        "wizard.install_tools": "Choose tools to install when missing",
        "wizard.configure": "Configure missing local Ollama settings?",
        "wizard.temporary_service": "Allow temporary Ollama service preparation?",
        "wizard.change_models": "Change model selections?",
        "wizard.chat_model": "Chat model (blank keeps current/default)",
        "wizard.embedding_model": "Embedding model (blank keeps current/default)",
        "wizard.embedding_dimension": "Embedding dimension (blank keeps current/default)",
        "wizard.confirm_embedding_change": "Confirm possible index compatibility impact?",
        "wizard.replace_jwt": "Replace the invalid JWT Secret?",
        "wizard.dry_run": "Dry run: no installation authorization or changes were performed.",
        "wizard.blocked": "The plan is blocked; no installation actions were run.",
        "wizard.non_tty": "Interactive authorization requires a terminal.",
        "wizard.custom_dryrun_non_tty": "Custom dry-run needs a terminal for its choices; use Quick dry-run or run it interactively.",
        "wizard.invalid_input": "That value is not valid. Please try again.",
        "wizard.embedding_dimension_required": "Enter an explicit positive embedding dimension.",
        "wizard.current_dimension_context": "Current configured dimension: {dimension}. Enter the target explicitly for the new model.",
        "wizard.bootstrap_missing": "The setup CLI runtime is not ready. Prepare the declared CLI environment first.",
        "wizard.result": "Installation result",
        "wizard.status": "Status",
        "wizard.ready": "Installation Ready",
        "wizard.exit_code": "Exit code",
        "wizard.model": "Model",
        "wizard.endpoint": "Ollama endpoint",
        "wizard.dimension": "Embedding dimension",
        "wizard.dependencies": "Dependencies",
        "wizard.dependencies_summary": "Prerequisites: {value}",
        "wizard.action_details": "Type · Need · Approval",
        "wizard.action_optional": "Optional",
        "wizard.execution": "Dependencies / condition",
        "wizard.dependencies_count": "{count} prerequisites",
        "wizard.plan_target": "Planned target",
        "wizard.chat_provider": "Chat provider",
        "wizard.chat_target": "Chat model",
        "wizard.embedding_provider": "Embedding provider",
        "wizard.embedding_target": "Embedding model",
        "wizard.configuration_reused_no_write": "The existing configuration meets the target; no configuration file will be written.",
        "wizard.change_kind.add": "Add",
        "wizard.change_kind.modify": "Change",
        "wizard.change_kind.preserve": "Keep",
        "wizard.change_kind.no_change": "Unchanged",
        "wizard.change_kind.blocked": "Blocked",
        "wizard.condition.missing_model_only": "Only if a fresh check confirms the model is missing",
        "wizard.condition.owned_service_only": "Only if this run started the temporary service",
        "wizard.plan_declined": "The installation plan was declined; this plan has not started execution.",
        "wizard.refused_actions": "Required operations declined:",
        "wizard.none": "none",
        "wizard.condition_target": "Condition target",
        "wizard.untranslated_issue": "A planning issue was reported.",
        "wizard.conditional_download_consent": "If the fresh probe finds the model present, it will be skipped and verification can continue. If missing, execution is blocked without this approval.",
        "wizard.limitation": "Limitation",
        "wizard.post_install.failed": "{tool} post-install verification failed: {reason}.",
        "wizard.command_failure.tool.pnpm": "pnpm installation",
        "wizard.command_failure.failed": "{tool} command failed: {reason}.",
        "wizard.command_failure.details": "Safe diagnostic: stage={stage}; reason={reason}; return code={returncode}; npm error code={npm_code}; stdout complete={stdout_complete}; stderr complete={stderr_complete}; stdout truncated={stdout_truncated}; stderr truncated={stderr_truncated}.",
        "wizard.command_failure.stage.npm_install": "npm install",
        "wizard.command_failure.reason.nonzero_exit": "nonzero exit",
        "wizard.command_failure.reason.timeout": "timed out",
        "wizard.command_failure.reason.process_start_failure": "could not start",
        "wizard.command_failure.reason.cancelled": "cancelled",
        "wizard.command_failure.reason.output_incomplete": "output incomplete",
        "wizard.command_failure.reason.cleanup_failure": "process cleanup failed",
        "wizard.command_failure.reason.runner_error": "command runner error",
        "wizard.command_failure.boolean.true": "yes",
        "wizard.command_failure.boolean.false": "no",
        "wizard.post_install.details": "Safe diagnostic: stage={stage}; status={status}; check={message_key}; version={version}; requirement={requirement}; preferred major={preferred}; executable={discovery} ({path_class}).",
        "wizard.post_install.stage.post_install_probe": "version probe",
        "wizard.post_install.stage.node_preference": "Node.js preferred version",
        "wizard.post_install.check_status.pass": "PASS",
        "wizard.post_install.check_status.warning": "WARNING",
        "wizard.post_install.check_status.fail": "FAIL",
        "wizard.post_install.check_status.skipped": "SKIPPED",
        "wizard.post_install.check_status.error": "ERROR",
        "wizard.post_install.reason.executable_not_found": "the executable could not be launched",
        "wizard.post_install.reason.timeout": "the version probe timed out",
        "wizard.post_install.reason.nonzero_exit": "the version probe exited unsuccessfully",
        "wizard.post_install.reason.execution_error": "the version probe could not be completed",
        "wizard.post_install.reason.version_parse_failure": "the reported version could not be verified",
        "wizard.post_install.reason.version_mismatch": "the version does not meet the required version",
        "wizard.post_install.reason.preference_mismatch": "the version does not match the selected major version",
        "wizard.post_install.discovery.found": "found",
        "wizard.post_install.discovery.missing": "missing",
        "wizard.post_install.discovery.invalid": "invalid",
        "wizard.post_install.path_class.homebrew_opt": "Homebrew opt",
        "wizard.post_install.path_class.homebrew_cellar": "Homebrew Cellar",
        "wizard.post_install.path_class.path": "PATH location",
        "wizard.post_install.path_class.other": "other approved location",
        "wizard.post_install.path_class.unavailable": "unavailable",
        "wizard.progress_display_failed": "Progress display was unavailable; installation continued safely.",
        "wizard.result_display_failed": "The result could not be fully rendered; the recorded installation result is unchanged.",
        "wizard.execution_result_unavailable": "The installation executor did not return a verifiable result. Review the environment before trying again.",
        "wizard.runtime_not_ready": "Runtime services are not started by setup.",
        "wizard.completed": "Completed",
        "wizard.failed": "Failed",
        "wizard.cancelled": "Cancelled",
        "wizard.skipped": "Skipped",
        "wizard.blocked_actions": "Blocked",
        "wizard.cleanup": "Temporary service cleanup",
        "wizard.rediagnose": "Re-diagnose and create a new plan?",
        "wizard.interrupted": "Wizard cancelled. No new actions were authorized.",
        "wizard.diagnostic_error": "Diagnostics could not be completed safely.",
        "wizard.custom_tools": "Install {tool} if required?",
        "wizard.tool.node": "Node.js",
        "wizard.tool.pnpm": "pnpm",
        "wizard.tool.uv": "uv",
        "wizard.tool.api_python": "API Python",
        "wizard.tool.ollama": "Ollama",
        "wizard.action_required": "Required",
        "wizard.operation": "Operation",
        "wizard.action_type": "Type",
        "wizard.platform_target": "Platform target",
        "wizard.supported": "supported",
        "wizard.blocking": "blocking",
        "wizard.nonblocking": "warning",
        "wizard.confirmation_none": "none",
        "wizard.confirmation_plan": "plan approval",
        "wizard.confirmation_individual": "individual approval",
        "wizard.change_dimension": "Choose a different embedding dimension?",
        "wizard.confirmation": "Confirmation",
        "wizard.condition": "Condition",
        "wizard.warning": "Warning",
        "wizard.change": "Change",
        "wizard.no_changes": "No configuration changes are proposed.",
        "wizard.secret_preserve": "JWT Secret: preserve existing value",
        "wizard.secret_generate": "JWT Secret: generate only during authorized configuration",
        "wizard.secret_replace": "JWT Secret: replace only after individual authorization",
        "wizard.homebrew_warning": "Homebrew installation may change shared Homebrew dependencies.",
        "wizard.linux_runtime_note": "Linux tool installations are stored inside this repository's .setup directory without sudo or system-package changes.",
        "wizard.windows_runtime_note": "Windows tool installations are stored inside this repository's .setup directory without administrator elevation or system PATH changes.",
        "wizard.index_warning": "Changing an embedding model or dimension may affect existing indexes; no index is modified.",
        "wizard.next_steps": "Review the listed failed or incomplete actions, then run the wizard again to create a fresh plan and approvals.",
    },
    "zh-TW": {
        "wizard.title": "EmbAId Agent 安裝精靈",
        "wizard.yes": "是",
        "wizard.no": "否",
        "wizard.status.pending": "等待中",
        "wizard.status.running": "執行中",
        "wizard.status.success": "成功",
        "wizard.status.failed": "失敗",
        "wizard.status.skipped": "已略過",
        "wizard.status.cancelled": "已取消",
        "wizard.status.blocked": "已阻擋",
        "wizard.status.incomplete": "未完成",
        "wizard.elapsed": "經過時間",
        "wizard.not_required": "不需要",
        "wizard.action.reuse": "重用",
        "wizard.action.install": "安裝",
        "wizard.action.sync": "同步",
        "wizard.action.configure": "設定",
        "wizard.action.backup": "備份",
        "wizard.action.download": "下載",
        "wizard.action.build": "建置",
        "wizard.action.verify": "驗證",
        "wizard.action.skip": "略過",
        "wizard.action.start_temporary_service": "啟動暫時服務",
        "wizard.action.stop_temporary_service": "停止暫時服務",
        "wizard.action_name.other": "其他操作",
        "wizard.action_name.platform.verify": "驗證平台支援",
        "wizard.action_name.bootstrap.verify": "驗證 Setup CLI 就緒狀態",
        "wizard.action_name.homebrew.reuse": "重用 Homebrew",
        "wizard.action_name.homebrew.install": "安裝 Homebrew",
        "wizard.action_name.homebrew.skip": "略過 Homebrew",
        "wizard.action_name.node.reuse": "重用 Node.js",
        "wizard.action_name.node.install": "安裝 Node.js",
        "wizard.action_name.node.verify": "驗證 Node.js",
        "wizard.action_name.pnpm.reuse": "重用 pnpm",
        "wizard.action_name.pnpm.install": "安裝 pnpm",
        "wizard.action_name.pnpm.verify": "驗證 pnpm",
        "wizard.action_name.uv.reuse": "重用 uv",
        "wizard.action_name.uv.install": "安裝 uv",
        "wizard.action_name.uv.verify": "驗證 uv",
        "wizard.action_name.api_python.reuse": "重用 API Python",
        "wizard.action_name.api_python.install": "準備 API Python",
        "wizard.action_name.api_python.verify": "驗證 API Python",
        "wizard.action_name.frontend.reuse": "重用前端依賴",
        "wizard.action_name.frontend.sync": "同步前端依賴",
        "wizard.action_name.frontend.verify": "驗證前端依賴",
        "wizard.action_name.api.reuse": "重用 API 依賴",
        "wizard.action_name.api.sync": "同步 API 依賴",
        "wizard.action_name.api.verify": "驗證 API 依賴",
        "wizard.action_name.widget.build": "建置 Widget 套件",
        "wizard.action_name.widget.verify": "驗證 Widget 套件",
        "wizard.action_name.service.api.reuse": "重用 API 服務",
        "wizard.action_name.service.api.skip": "略過 API 服務檢查",
        "wizard.action_name.service.api.verify": "驗證 API 服務",
        "wizard.action_name.service.frontend.reuse": "重用前端服務",
        "wizard.action_name.service.frontend.skip": "略過前端服務檢查",
        "wizard.action_name.service.frontend.verify": "驗證前端服務",
        "wizard.action_name.config.reuse": "重用設定",
        "wizard.action_name.config.verify": "驗證設定",
        "wizard.action_name.config.configure.backup": "備份設定",
        "wizard.action_name.config.configure": "寫入設定",
        "wizard.action_name.config.configure.verify": "驗證設定",
        "wizard.action_name.config.models.backup": "備份模型設定",
        "wizard.action_name.config.models.configure": "更新模型設定",
        "wizard.action_name.config.models.verify": "驗證模型設定",
        "wizard.action_name.ollama.verify": "驗證 Ollama 安裝",
        "wizard.action_name.ollama.reuse": "重用 Ollama",
        "wizard.action_name.ollama.install": "安裝 Ollama",
        "wizard.action_name.ollama.service.verify": "驗證 Ollama 服務",
        "wizard.action_name.ollama.service.start_temp": "啟動暫時 Ollama 服務",
        "wizard.action_name.ollama.service.stop_temp": "停止暫時 Ollama 服務",
        "wizard.action_name.model.chat.verify": "檢查聊天模型",
        "wizard.action_name.model.chat.download": "下載聊天模型",
        "wizard.action_name.model.chat.final_verify": "驗證聊天模型",
        "wizard.action_name.model.embedding.verify": "檢查嵌入模型",
        "wizard.action_name.model.embedding.download": "下載嵌入模型",
        "wizard.action_name.model.embedding.final_verify": "驗證嵌入模型",
        "wizard.action_name.embedding.dimension.verify": "驗證嵌入維度",
        "wizard.action_name.installation.verify": "驗證安裝就緒狀態",
        "wizard.condition.always": "一律執行",
        "wizard.condition.if_checks_fail": "檢查失敗時",
        "wizard.condition.if_action_started": "操作啟動時",
        "wizard.condition_checks": "條件檢查：{value}",
        "wizard.condition_action": "條件操作：{value}",
        "wizard.condition_sources": "條件證據來源：{value}",
        "wizard.change_current_value": "目前值：{value}",
        "wizard.language": "選擇語言",
        "wizard.mode": "選擇安裝模式",
        "wizard.quick": "快速設定",
        "wizard.custom": "自訂設定",
        "wizard.doctor": "環境診斷",
        "wizard.plan": "安裝計畫",
        "wizard.preview": "設定變更預覽",
        "wizard.preview_failed": "無法驗證設定預覽；不會執行任何變更。",
        "wizard.configuration_changed_reinspect": "診斷後設定已變更；請重新檢查並確認新計畫。",
        "wizard.environment_evidence_changed_reinspect": "核准後工具或服務證據已變更或無法確認；請重新診斷並檢視新計畫。",
        "wizard.cleanup_requires_attention": "暫時資源可能仍在執行。請先處理清理問題，再重新安裝。",
        "wizard.confirm_plan": "是否確認這份完整計畫？",
        "wizard.confirm_action": "是否個別授權此操作？",
        "wizard.required_consent_missing": "必要的個別授權遭拒，未開始執行。",
        "wizard.confirm_yes": "[y/N]",
        "wizard.confirm_no": "否",
        "wizard.install_tools": "選擇缺少時要安裝的工具",
        "wizard.configure": "是否建立缺少的本機 Ollama 設定？",
        "wizard.temporary_service": "是否允許暫時準備 Ollama 服務？",
        "wizard.change_models": "是否變更模型選擇？",
        "wizard.chat_model": "聊天模型（留白保留目前值或預設值）",
        "wizard.embedding_model": "嵌入模型（留白保留目前值或預設值）",
        "wizard.embedding_dimension": "嵌入維度（留白保留目前值或預設值）",
        "wizard.confirm_embedding_change": "是否確認可能影響既有索引相容性？",
        "wizard.replace_jwt": "是否替換無效的 JWT Secret？",
        "wizard.dry_run": "唯讀預演：未取得安裝授權，也未執行變更。",
        "wizard.blocked": "計畫受到阻擋，未執行安裝操作。",
        "wizard.non_tty": "互動授權需要可用的終端機。",
        "wizard.custom_dryrun_non_tty": "自訂模式預演需要終端機輸入選項；請改用快速模式預演或在互動終端執行。",
        "wizard.invalid_input": "輸入值無效，請重新輸入。",
        "wizard.embedding_dimension_required": "請輸入明確且大於零的嵌入維度。",
        "wizard.current_dimension_context": "目前設定維度為 {dimension}。變更模型時請明確輸入目標維度。",
        "wizard.bootstrap_missing": "Setup CLI 執行環境尚未就緒，請先準備已宣告的 CLI 環境。",
        "wizard.result": "安裝結果",
        "wizard.status": "狀態",
        "wizard.ready": "安裝就緒",
        "wizard.exit_code": "結束代碼",
        "wizard.model": "模型",
        "wizard.endpoint": "Ollama 端點",
        "wizard.dimension": "嵌入維度",
        "wizard.dependencies": "依賴操作",
        "wizard.dependencies_summary": "前置操作：{value}",
        "wizard.action_details": "類型 · 必要性 · 授權",
        "wizard.action_optional": "選用",
        "wizard.execution": "依賴／條件",
        "wizard.dependencies_count": "{count} 項前置操作",
        "wizard.plan_target": "計畫目標",
        "wizard.chat_provider": "聊天供應商",
        "wizard.chat_target": "聊天模型",
        "wizard.embedding_provider": "嵌入供應商",
        "wizard.embedding_target": "嵌入模型",
        "wizard.configuration_reused_no_write": "現有設定符合目標；不會寫入設定檔。",
        "wizard.change_kind.add": "新增",
        "wizard.change_kind.modify": "修改",
        "wizard.change_kind.preserve": "保留",
        "wizard.change_kind.no_change": "不變更",
        "wizard.change_kind.blocked": "受阻",
        "wizard.condition.missing_model_only": "僅在新檢查確認模型缺少時",
        "wizard.condition.owned_service_only": "僅在本次執行啟動暫時服務時",
        "wizard.plan_declined": "已拒絕安裝計畫；本輪計畫尚未開始執行。",
        "wizard.refused_actions": "遭拒絕的必要操作：",
        "wizard.none": "無",
        "wizard.condition_target": "條件目標",
        "wizard.untranslated_issue": "計畫檢查發現一項問題。",
        "wizard.conditional_download_consent": "若新探測確認模型已存在，會略過下載並繼續驗證；若確認缺少但未授權，執行將受阻。",
        "wizard.limitation": "限制",
        "wizard.post_install.failed": "{tool} 安裝後驗證失敗：{reason}。",
        "wizard.command_failure.tool.pnpm": "pnpm 安裝",
        "wizard.command_failure.failed": "{tool} 命令失敗：{reason}。",
        "wizard.command_failure.details": "安全診斷：階段={stage}；原因={reason}；回傳碼={returncode}；npm 錯誤代碼={npm_code}；stdout 完整={stdout_complete}；stderr 完整={stderr_complete}；stdout 截斷={stdout_truncated}；stderr 截斷={stderr_truncated}。",
        "wizard.command_failure.stage.npm_install": "npm install",
        "wizard.command_failure.reason.nonzero_exit": "命令以非零狀態結束",
        "wizard.command_failure.reason.timeout": "命令逾時",
        "wizard.command_failure.reason.process_start_failure": "無法啟動命令",
        "wizard.command_failure.reason.cancelled": "命令已取消",
        "wizard.command_failure.reason.output_incomplete": "命令輸出不完整",
        "wizard.command_failure.reason.cleanup_failure": "程序清理失敗",
        "wizard.command_failure.reason.runner_error": "命令執行器錯誤",
        "wizard.command_failure.boolean.true": "是",
        "wizard.command_failure.boolean.false": "否",
        "wizard.post_install.details": "安全診斷：階段={stage}；狀態={status}；檢查={message_key}；版本={version}；需求={requirement}；偏好主版本={preferred}；執行檔={discovery}（{path_class}）。",
        "wizard.post_install.stage.post_install_probe": "版本探測",
        "wizard.post_install.stage.node_preference": "Node.js 偏好版本檢查",
        "wizard.post_install.check_status.pass": "通過",
        "wizard.post_install.check_status.warning": "警告",
        "wizard.post_install.check_status.fail": "失敗",
        "wizard.post_install.check_status.skipped": "略過",
        "wizard.post_install.check_status.error": "錯誤",
        "wizard.post_install.reason.executable_not_found": "無法啟動執行檔",
        "wizard.post_install.reason.timeout": "版本探測逾時",
        "wizard.post_install.reason.nonzero_exit": "版本探測以失敗狀態結束",
        "wizard.post_install.reason.execution_error": "無法完成版本探測",
        "wizard.post_install.reason.version_parse_failure": "無法驗證回報的版本",
        "wizard.post_install.reason.version_mismatch": "版本不符合最低需求",
        "wizard.post_install.reason.preference_mismatch": "版本不符合所選主版本",
        "wizard.post_install.discovery.found": "已找到",
        "wizard.post_install.discovery.missing": "缺少",
        "wizard.post_install.discovery.invalid": "無效",
        "wizard.post_install.path_class.homebrew_opt": "Homebrew opt 位置",
        "wizard.post_install.path_class.homebrew_cellar": "Homebrew Cellar 位置",
        "wizard.post_install.path_class.path": "PATH 位置",
        "wizard.post_install.path_class.other": "其他核准位置",
        "wizard.post_install.path_class.unavailable": "無法使用",
        "wizard.progress_display_failed": "進度畫面無法更新；安裝仍會安全繼續。",
        "wizard.result_display_failed": "結果畫面未能完整顯示；已記錄的安裝結果不受影響。",
        "wizard.execution_result_unavailable": "安裝執行器未回傳可驗證的結果。請先檢查環境，再決定是否重新執行。",
        "wizard.runtime_not_ready": "安裝流程不會啟動 Runtime 服務。",
        "wizard.completed": "已完成",
        "wizard.failed": "失敗",
        "wizard.cancelled": "已取消",
        "wizard.skipped": "已略過",
        "wizard.blocked_actions": "已阻擋",
        "wizard.cleanup": "暫時服務清理",
        "wizard.rediagnose": "是否重新診斷並建立新計畫？",
        "wizard.interrupted": "安裝精靈已取消，沒有新增已授權操作。",
        "wizard.diagnostic_error": "無法安全完成環境診斷。",
        "wizard.custom_tools": "必要時安裝 {tool}？",
        "wizard.tool.node": "Node.js",
        "wizard.tool.pnpm": "pnpm",
        "wizard.tool.uv": "uv",
        "wizard.tool.api_python": "API Python",
        "wizard.tool.ollama": "Ollama",
        "wizard.action_required": "必要",
        "wizard.operation": "操作",
        "wizard.action_type": "類型",
        "wizard.platform_target": "目標平台",
        "wizard.supported": "支援",
        "wizard.blocking": "阻擋",
        "wizard.nonblocking": "警告",
        "wizard.confirmation_none": "無",
        "wizard.confirmation_plan": "計畫確認",
        "wizard.confirmation_individual": "個別授權",
        "wizard.change_dimension": "是否選擇不同的嵌入維度？",
        "wizard.confirmation": "確認層級",
        "wizard.condition": "執行條件",
        "wizard.warning": "警告",
        "wizard.change": "變更",
        "wizard.no_changes": "沒有提出設定變更。",
        "wizard.secret_preserve": "JWT Secret：保留既有值",
        "wizard.secret_generate": "JWT Secret：僅於已授權設定時產生",
        "wizard.secret_replace": "JWT Secret：僅於個別授權後替換",
        "wizard.homebrew_warning": "Homebrew 安裝可能變更共用的 Homebrew 相依套件。",
        "wizard.linux_runtime_note": "Linux 工具安裝會存放於本 Repository 的 .setup 目錄，不使用 sudo 也不修改系統套件或系統 Python。",
        "wizard.windows_runtime_note": "Windows 工具安裝會存放於本 Repository 的 .setup 目錄，不提升系統管理員權限，也不修改系統 PATH 或登錄檔。",
        "wizard.index_warning": "變更嵌入模型或維度可能影響既有索引；本流程不會修改索引。",
        "wizard.next_steps": "請檢視失敗或未完成操作，再重新執行精靈以建立新計畫及授權。",
    },
}


def wizard_messages(language: str) -> dict[str, str]:
    return WIZARD_MESSAGES.get(language, WIZARD_MESSAGES["en"])


LAUNCHER_MESSAGES = {
    "en": {
        "description": "Interactive local runtime launcher for macOS Apple Silicon.",
        "lang": "Interface language.",
        "no_browser": "Do not open the Dashboard automatically.",
        "verbose": "Show safe diagnostic identifiers.",
        "title": "EmbAId Agent Launcher",
        "platform": "Platform: macOS Apple Silicon",
        "unsupported": "Launcher supports macOS Apple Silicon only.",
        "non_tty": "Launcher needs an interactive terminal; no services were started.",
        "readiness": "Installation readiness: {state}",
        "readiness.ready": "Ready",
        "readiness.not_ready": "Not ready",
        "readiness.unverified": "Unverified",
        "readiness.error": "Error",
        "missing": "Required installation conditions are missing: {items}",
        "unverified": "Some conditions need a bounded runtime verification.",
        "readiness_error": "Installation diagnostics could not be trusted. No services were started.",
        "setup_prompt": "Required installation conditions are missing. Enter the Setup Wizard?",
        "setup_declined": "Setup was declined. No services were started.",
        "setup_failed": "Setup did not complete with verified readiness. No services were started.",
        "starting": "Starting and verifying local services…",
        "runtime_ready": "Runtime Ready",
        "runtime_degraded": "Runtime needs attention",
        "runtime_not_ready": "Runtime did not become ready.",
        "port_conflict": "A required local endpoint is occupied or cannot be verified. Stop the conflicting app or ask for help; Launcher will not kill it or change the port.",
        "preflight_blocked": "Runtime preflight blocked startup. Review the listed conditions, resolve them, then try again.",
        "queue_unsupported": "This Launcher supports local inline processing and does not manage a separate Queue Worker. The effective local setting must be QUEUE_ENABLED=false. Check process environment variables, which override .env. If you need a Queue Worker, use the appropriate manual deployment; Launcher will not rewrite this setting.",
        "baseline_changed": "Approved configuration or launch inputs changed. Stop and restart Launcher to review the new configuration.",
        "models_missing": "A required Ollama model is unavailable. Use the Setup Wizard or install it after reviewing the approved plan.",
        "startup_timeout": "A service did not become healthy before the startup deadline. Check the service status before retrying.",
        "health_failure": "A required service health check failed. Review service status, then choose Restart or Stop.",
        "cleanup_incomplete": "Cleanup is incomplete. Launcher will preserve the unresolved ownership record and will not report a normal stop.",
        "browser_unavailable": "The Dashboard is ready, but the browser could not be opened. Open the approved loopback URL manually.",
        "progress_starting": "Starting {service}…",
        "progress_checking": "Checking {service}…",
        "progress_stopping": "Stopping {service}…",
        "progress_restarting": "Restarting services…",
        "progress_ready": "All required startup gates passed; verifying live Runtime state…",
        "progress_preflight": "Checking Runtime launch requirements…",
        "progress_cleanup": "Cleaning Launcher-owned services…",
        "service": "Service",
        "state": "State",
        "ownership": "Ownership",
        "endpoint": "Endpoint",
        "menu_title": "Choose an action",
        "menu_open": "Open Dashboard",
        "unavailable": "unavailable",
        "menu_status": "Check service status",
        "menu_restart": "Restart services",
        "menu_stop": "Stop and exit",
        "menu_invalid": "Choose a listed number.",
        "restart_warning": "OWNED services will stop and restart. EXTERNAL Ollama will not be terminated. Cleanup failure blocks restart.",
        "restart_confirm": "Restart services now?",
        "browser_failed": "Could not open the browser. You can open the Dashboard manually:",
        "browser_skipped": "Automatic browser opening is disabled.",
        "cancelled": "Launcher cancellation requested.",
        "cleanup_failed": "Some owned resources could not be confirmed stopped. Retry Stop before exiting.",
        "cleanup_retry": "Retry cleanup?",
        "stopped": "Launcher stopped.",
        "error": "Launcher could not safely complete this operation.",
        "inspection": "Checking service status…",
        "exit_incomplete": "The required setup was declined or remains incomplete.",
    },
    "zh-TW": {
        "description": "供 macOS Apple Silicon 使用的互動式本機 Runtime Launcher。",
        "lang": "介面語言。",
        "no_browser": "不自動開啟 Dashboard。",
        "verbose": "顯示安全診斷識別字。",
        "title": "EmbAId Agent Launcher",
        "platform": "平台：Apple Silicon macOS",
        "unsupported": "Launcher 目前只支援 Apple Silicon macOS。",
        "non_tty": "Launcher 需要互動式終端；未啟動任何服務。",
        "readiness": "安裝就緒狀態：{state}",
        "readiness.ready": "已就緒",
        "readiness.not_ready": "尚未就緒",
        "readiness.unverified": "尚未驗證",
        "readiness.error": "檢查錯誤",
        "missing": "缺少必要安裝條件：{items}",
        "unverified": "部分條件需要透過有界 Runtime 驗證。",
        "readiness_error": "無法信任安裝診斷結果；未啟動任何服務。",
        "setup_prompt": "缺少必要安裝條件。要進入 Setup Wizard 嗎？",
        "setup_declined": "已拒絕 Setup；未啟動任何服務。",
        "setup_failed": "Setup 未完成可驗證的就緒狀態；未啟動任何服務。",
        "starting": "正在啟動並驗證本機服務…",
        "runtime_ready": "Runtime 已就緒",
        "runtime_degraded": "Runtime 需要處理",
        "runtime_not_ready": "Runtime 尚未就緒。",
        "port_conflict": "必要的本機 Endpoint 已被占用或無法確認。請停止衝突應用程式或尋求協助；Launcher 不會終止未知程序或更換 Port。",
        "preflight_blocked": "Runtime 預檢阻擋啟動。請先檢視列出的條件並排除問題，再重試。",
        "queue_unsupported": "此 Launcher 支援本機 inline processing，不管理額外的 Queue Worker。有效的本機設定必須是 QUEUE_ENABLED=false。請檢查 process environment，因為它會優先於 .env。若需要 Queue Worker，請採用適當的手動部署方式；Launcher 不會自行改寫此設定。",
        "baseline_changed": "核准的設定或啟動輸入已變更。請停止並重新啟動 Launcher，以檢視新設定。",
        "models_missing": "必要 Ollama 模型目前無法使用。請使用 Setup Wizard，或先檢視核准計畫再安裝模型。",
        "startup_timeout": "服務未能在啟動期限內通過健康檢查。重試前請先確認服務狀態。",
        "health_failure": "必要服務健康檢查失敗。請檢視服務狀態，再選擇重新啟動或停止。",
        "cleanup_incomplete": "清理尚未完成。Launcher 會保留未解決的所有權紀錄，不會回報正常停止。",
        "browser_unavailable": "Dashboard 已就緒，但無法開啟瀏覽器。請手動開啟核准的 loopback URL。",
        "progress_starting": "正在啟動 {service}…",
        "progress_checking": "正在檢查 {service}…",
        "progress_stopping": "正在停止 {service}…",
        "progress_restarting": "正在重新啟動服務…",
        "progress_ready": "必要啟動檢查已通過，正在驗證 Runtime 即時狀態…",
        "progress_preflight": "正在檢查 Runtime 啟動條件…",
        "progress_cleanup": "正在清理 Launcher 管理的服務…",
        "service": "服務",
        "state": "狀態",
        "ownership": "所有權",
        "endpoint": "Endpoint",
        "menu_title": "請選擇操作",
        "menu_open": "開啟 Dashboard",
        "unavailable": "目前無法使用",
        "menu_status": "查看服務狀態",
        "menu_restart": "重新啟動服務",
        "menu_stop": "停止服務並離開",
        "menu_invalid": "請輸入清單中的編號。",
        "restart_warning": "Launcher 將停止並重啟 OWNED 服務；不會終止 EXTERNAL Ollama。若清理失敗，將阻擋重啟。",
        "restart_confirm": "現在重新啟動服務嗎？",
        "browser_failed": "無法開啟瀏覽器。你可以手動開啟 Dashboard：",
        "browser_skipped": "已停用自動開啟瀏覽器。",
        "cancelled": "已收到 Launcher 取消要求。",
        "cleanup_failed": "部分自有資源無法確認已停止。請先重試停止，再離開。",
        "cleanup_retry": "要重試清理嗎？",
        "stopped": "Launcher 已停止。",
        "error": "Launcher 無法安全完成此操作。",
        "inspection": "正在檢查服務狀態…",
        "exit_incomplete": "必要 Setup 已拒絕或仍未完成。",
    },
}


def launcher_messages(language: str) -> dict[str, str]:
    """Return the complete built-in Launcher catalog with English fallback."""
    return LAUNCHER_MESSAGES.get(language, LAUNCHER_MESSAGES["en"])


def status_label(language: str, status: str) -> str:
    return messages(language).get(status.lower(), status)


def check_name(check_id: str, language: str) -> str:
    names = CHECK_NAMES.get(check_id, (check_id, check_id))
    return names[1] if language == "zh-TW" else names[0]


def localize_check(
    check: Any, language: str, operating_system: str | None = None
) -> Any:
    key = check.message_key or ""
    pair = CATALOG.get(key)
    if pair is None:
        # Unknown future keys remain explicit instead of silently guessing from prose.
        return check
    template = pair[1] if language == "zh-TW" else pair[0]
    message = template.format(**check.message_params)
    recommendation_template = (
        PLATFORM_RECOMMENDATIONS.get(operating_system or "", {})
        .get(language, {})
        .get(key)
    ) or RECOMMENDATIONS.get(language, {}).get(key)
    recommendation = (
        recommendation_template.format(**check.message_params)
        if recommendation_template
        else check.recommendation
    )
    return replace(check, message=message, recommendation=recommendation)
