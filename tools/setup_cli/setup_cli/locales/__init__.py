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
    "platform.unsupported": (
        "This host is outside the supported macOS Apple Silicon scope.",
        "目前主機不在支援的 macOS Apple Silicon 範圍內。",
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
        "This installer supports macOS Apple Silicon only.",
        "此安裝規劃器僅支援 macOS Apple Silicon。",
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
    "planner.tool.unverified": (
        "The tool state needs verification before dependent work.",
        "工具狀態仍待確認，相關操作暫停。",
    ),
    "planner.pnpm.runtime_unverified": (
        "pnpm cannot be selected without a compatible Node.js runtime.",
        "缺少相容 Node.js，無法選定 pnpm 執行環境。",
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
        "platform.unsupported": "Use macOS on Apple Silicon for the supported profile.",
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
        "platform.unsupported": "目前支援範圍為 macOS Apple Silicon。",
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
        "wizard.condition.always": "always",
        "wizard.condition.if_checks_fail": "if checks fail",
        "wizard.condition.if_action_started": "if action started",
        "wizard.language": "Choose language",
        "wizard.mode": "Choose setup mode",
        "wizard.quick": "Quick setup",
        "wizard.custom": "Custom setup",
        "wizard.doctor": "Environment diagnostics",
        "wizard.plan": "Installation plan",
        "wizard.preview": "Configuration preview",
        "wizard.preview_failed": "The configuration preview could not be validated; no changes will run.",
        "wizard.configuration_changed_reinspect": "Configuration changed after diagnostics; review a fresh plan before proceeding.",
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
        "wizard.none": "none",
        "wizard.condition_target": "Condition target",
        "wizard.untranslated_issue": "A planning issue was reported.",
        "wizard.conditional_download_consent": "If the fresh probe finds the model present, it will be skipped and verification can continue. If missing, execution is blocked without this approval.",
        "wizard.limitation": "Limitation",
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
        "wizard.condition.always": "一律執行",
        "wizard.condition.if_checks_fail": "檢查失敗時",
        "wizard.condition.if_action_started": "操作啟動時",
        "wizard.language": "選擇語言",
        "wizard.mode": "選擇安裝模式",
        "wizard.quick": "快速設定",
        "wizard.custom": "自訂設定",
        "wizard.doctor": "環境診斷",
        "wizard.plan": "安裝計畫",
        "wizard.preview": "設定變更預覽",
        "wizard.preview_failed": "無法驗證設定預覽；不會執行任何變更。",
        "wizard.configuration_changed_reinspect": "診斷後設定已變更；請重新檢查並確認新計畫。",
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
        "wizard.none": "無",
        "wizard.condition_target": "條件目標",
        "wizard.untranslated_issue": "計畫檢查發現一項問題。",
        "wizard.conditional_download_consent": "若新探測確認模型已存在，會略過下載並繼續驗證；若確認缺少但未授權，執行將受阻。",
        "wizard.limitation": "限制",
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
        "wizard.index_warning": "變更嵌入模型或維度可能影響既有索引；本流程不會修改索引。",
        "wizard.next_steps": "請檢視失敗或未完成操作，再重新執行精靈以建立新計畫及授權。",
    },
}


def wizard_messages(language: str) -> dict[str, str]:
    return WIZARD_MESSAGES.get(language, WIZARD_MESSAGES["en"])


def status_label(language: str, status: str) -> str:
    return messages(language).get(status.lower(), status)


def check_name(check_id: str, language: str) -> str:
    names = CHECK_NAMES.get(check_id, (check_id, check_id))
    return names[1] if language == "zh-TW" else names[0]


def localize_check(check: Any, language: str) -> Any:
    pair = CATALOG.get(check.message_key or "")
    if pair is None:
        # Unknown future keys remain explicit instead of silently guessing from prose.
        return check
    template = pair[1] if language == "zh-TW" else pair[0]
    message = template.format(**check.message_params)
    recommendation_template = RECOMMENDATIONS.get(language, {}).get(
        check.message_key or ""
    )
    recommendation = (
        recommendation_template.format(**check.message_params)
        if recommendation_template
        else check.recommendation
    )
    return replace(check, message=message, recommendation=recommendation)
