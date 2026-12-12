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
    "platform.unsupported": (
        "This host is outside the supported macOS Apple Silicon and Windows 10/11 (64-bit x64) scope.",
        "目前主機不在支援的 macOS Apple Silicon 或 Windows 10/11（64 位元 x64）範圍內。",
    ),
    "platform.unsupported.windows": (
        "This Windows host is outside the supported Windows 10/11 (64-bit x64) scope.",
        "此 Windows 主機不在支援的 Windows 10/11（64 位元 x64）範圍內。",
    ),
    "tool.homebrew.not_applicable": (
        "Homebrew is not applicable on Windows; check skipped.",
        "Homebrew 不適用於 Windows，已略過檢查。",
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
    "doctor.internal.error": (
        "Doctor could not complete diagnostics.",
        "Doctor 無法完成診斷。",
    ),
}

RECOMMENDATIONS = {
    "en": {
        "platform.unsupported": (
            "Use macOS on Apple Silicon or native 64-bit Windows 10/11 (x64) for the supported profile."
        ),
        "platform.unsupported.windows": (
            "Use native 64-bit Windows 10 or Windows 11 (x64) with 64-bit Python."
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
            "請使用 macOS Apple Silicon 或原生 64 位元 Windows 10/11（x64）執行支援的配置。"
        ),
        "platform.unsupported.windows": (
            "請使用原生 64 位元 Windows 10 或 Windows 11（x64）與 64 位元 Python。"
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


def messages(language: str) -> dict[str, str]:
    return MESSAGES.get(language, MESSAGES["en"])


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
        WINDOWS_RECOMMENDATIONS.get(language, {}).get(key)
        if operating_system == "Windows"
        else None
    ) or RECOMMENDATIONS.get(language, {}).get(key)
    recommendation = (
        recommendation_template.format(**check.message_params)
        if recommendation_template
        else check.recommendation
    )
    return replace(check, message=message, recommendation=recommendation)
