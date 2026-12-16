#!/bin/bash
# Minimal macOS Apple Silicon and native Debian/Ubuntu LTS (x86_64) bootstrap
# for the existing setup CLI.
# Keep this script compatible with the Bash 3.2 shipped with macOS.

# Bash 3.2 treats an empty array expansion as unset under `set -u`; this script
# intentionally uses explicit status checks instead to remain compatible.
umask 077

UV_BOOTSTRAP_VERSION="0.13.13"
UV_BOOTSTRAP_SHA256="9e859ab62a9ad9a37ad8f33bb6982fd1529f1d6cd166355b77eb30fec703a5e5"
LINUX_UV_BOOTSTRAP_SHA256="f5721ccf97321af0b405ca7d615a830a332848e3dfb293bcd93e95c829ab37a9"
UV_ARCHIVE_PREFIX="uv-aarch64-apple-darwin"
UV_ARCHIVE_NAME="uv-aarch64-apple-darwin.tar.gz"
UV_ARCHIVE_MEMBER="uv-aarch64-apple-darwin/uv"
APPLE_PYTHON_SHIM_PATH="/usr/bin/python3"
XCODE_SELECT_PATH="/usr/bin/xcode-select"
LINUX_OS_RELEASE_PATH="/etc/os-release"
LINUX_PROC_VERSION_PATH="/proc/version"
PLATFORM_FAMILY="darwin"
PLATFORM_LABEL_EN="macOS Apple Silicon"
PLATFORM_LABEL_ZH="Apple Silicon macOS"
EXIT_SUCCESS=0
EXIT_FAILED=1
EXIT_INCOMPLETE=2
EXIT_CANCELLED=130

LANGUAGE="en"
DRY_RUN=0
FORWARDED_ARGS=()
TMP_DIR=""
MUTATION_STARTED=0
SETUP_DIR_CREATED=0
UV_DEST_CREATED=0
UV_PUBLISHED=0
UV_HANDOFF_DIR=""
CLI_VENV_EXISTED=0
UV_CREATED_IDENTITY=""
ACTIVE_COMMAND_PID=""
INTERRUPT_REQUESTED=0
TERMINATE_REQUESTED=0
SETUP_DIR_ID=""
TMP_DIR_ID=""
UV_MANAGED_DIR_ID=""

help_text() {
    if [ "$BOOTSTRAP_TARGET" = "wizard" ]; then
        /bin/cat <<'HELP'
EmbAId Agent Bootstrap / 安裝環境準備

Usage: bash tools/setup_cli/setup.sh [OPTIONS]

Options:
  --lang en|zh-TW       Wizard language / 精靈語言
  --mode quick|custom   Setup mode / 安裝模式
  --dry-run             Read-only preflight and Wizard preview / 唯讀預演
  --verbose             Show safe diagnostic details / 顯示安全診斷資訊
  --help                Show this help / 顯示說明

Bootstrap supports macOS Apple Silicon and native Debian 12/13 or Ubuntu 22.04/24.04 LTS (64-bit x86_64).
It never installs Homebrew, invokes sudo, modifies system Python or shell profiles,
or grants authorization to the Installation Wizard.
Bootstrap 支援 Apple Silicon macOS 與原生 Debian 12/13 或 Ubuntu 22.04/24.04 LTS（64 位元 x86_64）；
不安裝 Homebrew、不使用 sudo、不修改系統 Python 或 shell 設定，也不會替後續安裝精靈授權。
HELP
    else
        /bin/cat <<'HELP'
EmbAId Agent Interactive Launcher

Usage: bash tools/setup_cli/launch.sh [OPTIONS]

Interactive local runtime launcher for macOS Apple Silicon.

Options:
  --lang en|zh-TW       Interface language / 介面語言
  --verbose             Show safe diagnostic identifiers / 顯示安全診斷識別字
  --no-browser          Do not open Dashboard automatically / 不自動開啟 Dashboard
  --help                Show this help / 顯示說明

The Launcher supports macOS Apple Silicon only. Help does not prepare the
CLI environment, change product settings, or start services.
Launcher 僅支援 Apple Silicon macOS。顯示說明不會準備 CLI 環境、修改產品設定或啟動服務。
HELP
    fi
}

say() {
    if [ "$LANGUAGE" = "zh-TW" ]; then
        printf '%s\n' "$2"
    else
        printf '%s\n' "$1"
    fi
}

fail() {
    code=$1
    en=$2
    zh=$3
    say "$en" "$zh" >&2
    exit "$code"
}

# The target is a private positional contract from a trusted wrapper. Never
# derive a Python module or command from an environment variable or user input.
BOOTSTRAP_TARGET=${1:-}
case "$BOOTSTRAP_TARGET" in
    wizard)
        TARGET_MODULE="setup_cli.wizard"
        TARGET_NAME="Wizard"
        ;;
    launcher)
        TARGET_MODULE="setup_cli.launcher"
        TARGET_NAME="Launcher"
        ;;
    *)
        fail 2 "Invalid internal Bootstrap target." "Bootstrap 內部目標無效。"
        ;;
esac
shift

cleanup_tmp() {
    cleanup_status=0
    if [ -n "$TMP_DIR" ]; then
        case "$TMP_DIR" in
            "$ROOT"/.setup/.bootstrap-uv-download.*)
                current_setup_id=$(directory_identity "$ROOT/.setup" 2>/dev/null || true)
                current_tmp_id=$(directory_identity "$TMP_DIR" 2>/dev/null || true)
                if [ -n "$SETUP_DIR_ID" ] && [ "$current_setup_id" = "$SETUP_DIR_ID" ] \
                    && [ -n "$TMP_DIR_ID" ] && [ "$current_tmp_id" = "$TMP_DIR_ID" ]; then
                    /bin/rm -rf "$TMP_DIR" || cleanup_status=1
                else
                    cleanup_status=1
                fi
                ;;
            *) cleanup_status=1 ;;
        esac
        if [ ! -e "$TMP_DIR" ] && [ ! -L "$TMP_DIR" ]; then
            TMP_DIR=""
        else
            cleanup_status=1
        fi
    fi
    if [ "$UV_DEST_CREATED" -eq 1 ] && [ "$UV_PUBLISHED" -eq 0 ]; then
        if [ -n "$UV_CREATED_IDENTITY" ] \
            && [ -f "$UV_MANAGED_BIN" ] && [ ! -L "$UV_MANAGED_BIN" ]; then
            current_created_identity=$(file_identity "$UV_MANAGED_BIN" 2>/dev/null || true)
            if [ "$current_created_identity" = "$UV_CREATED_IDENTITY" ]; then
                /bin/rm "$UV_MANAGED_BIN" || cleanup_status=1
            fi
        fi
        current_uv_dir_id=$(directory_identity "$UV_MANAGED_DIR" 2>/dev/null || true)
        if [ -n "$UV_MANAGED_DIR_ID" ] && [ "$current_uv_dir_id" = "$UV_MANAGED_DIR_ID" ]; then
            /bin/rmdir "$UV_MANAGED_DIR" 2>/dev/null || cleanup_status=1
        else
            cleanup_status=1
        fi
        if [ ! -e "$UV_MANAGED_DIR" ] && [ ! -L "$UV_MANAGED_DIR" ]; then
            UV_DEST_CREATED=0
        fi
    fi
    if [ "$SETUP_DIR_CREATED" -eq 1 ] && [ "$UV_PUBLISHED" -eq 0 ]; then
        current_setup_id=$(directory_identity "$ROOT/.setup" 2>/dev/null || true)
        if [ -n "$SETUP_DIR_ID" ] && [ "$current_setup_id" = "$SETUP_DIR_ID" ]; then
            # Keep the directory if another operation has placed data inside it.
            if /bin/rmdir "$ROOT/.setup" 2>/dev/null; then
                SETUP_DIR_CREATED=0
            fi
        else
            cleanup_status=1
        fi
    fi
    if [ "$cleanup_status" -ne 0 ]; then
        say "Bootstrap could not verify or remove every temporary resource; inspect .setup before retrying." \
            "Bootstrap 無法確認或清除所有暫存資源；重試前請檢查 .setup。" >&2
    fi
    return "$cleanup_status"
}

on_interrupt() {
    if [ -n "$ACTIVE_COMMAND_PID" ]; then
        INTERRUPT_REQUESTED=1
        # The active PID is the controller created immediately below. Forward
        # while Bash still owns that child, then let run_interruptible reap it.
        kill -INT "$ACTIVE_COMMAND_PID" 2>/dev/null || true
        return
    fi
    if [ "$MUTATION_STARTED" -eq 1 ]; then
        say "Bootstrap cancelled. The current tool operation may be incomplete; inspect the CLI venv and .setup directory before retrying. Completed files were left in place." \
            "Bootstrap 已取消。目前工具操作可能未完成；重試前請檢查 CLI venv 與 .setup 目錄。已完成檔案會保留。" >&2
    else
        say "Bootstrap cancelled before changes began." "Bootstrap 已在變更開始前取消。" >&2
    fi
    cleanup_tmp || true
    exit "$EXIT_CANCELLED"
}

on_terminate() {
    if [ -n "$ACTIVE_COMMAND_PID" ]; then
        TERMINATE_REQUESTED=1
        kill -TERM "$ACTIVE_COMMAND_PID" 2>/dev/null || true
        return
    fi
    say "Bootstrap received SIGTERM. The current operation was stopped where possible; inspect .setup and the CLI venv before retrying." \
        "Bootstrap 收到 SIGTERM。已盡可能停止目前操作；重試前請檢查 .setup 與 CLI venv。" >&2
    cleanup_tmp || true
    exit 143
}

trap cleanup_tmp EXIT
trap on_interrupt INT
trap on_terminate TERM

# Help takes precedence and performs no repository or platform probing.
for arg in "$@"; do
    if [ "$arg" = "--help" ]; then
        help_text || exit "$EXIT_FAILED"
        exit "$EXIT_SUCCESS"
    fi
done

SEEN_LANG=0
SEEN_MODE=0
SEEN_DRY_RUN=0
SEEN_VERBOSE=0
SEEN_NO_BROWSER=0
while [ "$#" -gt 0 ]; do
    case "$1" in
        --lang)
            [ "$SEEN_LANG" -eq 0 ] || fail 2 "Duplicate --lang option." "--lang 不可重複指定。"
            [ "$#" -ge 2 ] || fail 2 "--lang needs a value: en or zh-TW." "--lang 需要 en 或 zh-TW。"
            case "$2" in
                en|zh-TW) LANGUAGE=$2 ;;
                *) fail 2 "Invalid --lang value." "--lang 值無效。" ;;
            esac
            FORWARDED_ARGS+=(--lang "$2")
            SEEN_LANG=1
            shift 2
            ;;
        --mode)
            [ "$BOOTSTRAP_TARGET" = "wizard" ] \
                || fail 2 "--mode is only supported by the Setup Wizard." "--mode 僅支援 Setup Wizard。"
            [ "$SEEN_MODE" -eq 0 ] || fail 2 "Duplicate --mode option." "--mode 不可重複指定。"
            [ "$#" -ge 2 ] || fail 2 "--mode needs quick or custom." "--mode 需要 quick 或 custom。"
            case "$2" in
                quick|custom) ;;
                *) fail 2 "Invalid --mode value." "--mode 值無效。" ;;
            esac
            FORWARDED_ARGS+=(--mode "$2")
            SEEN_MODE=1
            shift 2
            ;;
        --dry-run)
            [ "$BOOTSTRAP_TARGET" = "wizard" ] \
                || fail 2 "--dry-run is only supported by the Setup Wizard." "--dry-run 僅支援 Setup Wizard。"
            [ "$SEEN_DRY_RUN" -eq 0 ] || fail 2 "Duplicate --dry-run option." "--dry-run 不可重複指定。"
            DRY_RUN=1
            FORWARDED_ARGS+=(--dry-run)
            SEEN_DRY_RUN=1
            shift
            ;;
        --verbose)
            [ "$SEEN_VERBOSE" -eq 0 ] || fail 2 "Duplicate --verbose option." "--verbose 不可重複指定。"
            FORWARDED_ARGS+=(--verbose)
            SEEN_VERBOSE=1
            shift
            ;;
        --no-browser)
            [ "$BOOTSTRAP_TARGET" = "launcher" ] \
                || fail 2 "--no-browser is only supported by the Launcher target." "--no-browser 僅支援 Launcher 目標。"
            [ "$SEEN_NO_BROWSER" -eq 0 ] \
                || fail 2 "Duplicate --no-browser option." "--no-browser 不可重複指定。"
            FORWARDED_ARGS+=(--no-browser)
            SEEN_NO_BROWSER=1
            shift
            ;;
        *) fail 2 "Invalid option." "無效參數。" ;;
    esac
done

SCRIPT_PATH=${BASH_SOURCE[0]}
case "$SCRIPT_PATH" in
    /*) ;;
    *) SCRIPT_PATH="$PWD/$SCRIPT_PATH" ;;
esac
[ ! -L "$SCRIPT_PATH" ] || fail "$EXIT_FAILED" "Bootstrap script may not be a symlink." "Bootstrap 腳本不可為 symbolic link。"
SCRIPT_DIR=$(/usr/bin/dirname "$SCRIPT_PATH") || fail "$EXIT_FAILED" "Cannot locate Bootstrap script." "無法定位 Bootstrap 腳本。"
SCRIPT_DIR=$(cd -P "$SCRIPT_DIR" 2>/dev/null && pwd -P) || fail "$EXIT_FAILED" "Cannot resolve Bootstrap directory." "無法解析 Bootstrap 目錄。"
ROOT=$(cd -P "$SCRIPT_DIR/../.." 2>/dev/null && pwd -P) || fail "$EXIT_FAILED" "Cannot resolve repository root." "無法解析 Repository 根目錄。"
CLI_DIR="$ROOT/tools/setup_cli"
TARGET_PACKAGE_DIR="$CLI_DIR/setup_cli"
case "$BOOTSTRAP_TARGET" in
    wizard) TARGET_SOURCE="$TARGET_PACKAGE_DIR/wizard.py" ;;
    launcher) TARGET_SOURCE="$TARGET_PACKAGE_DIR/launcher.py" ;;
esac

# Reject unsupported Launcher hosts before checking target files or any
# environment prerequisites. Help and argument validation have already run.
if [ "$BOOTSTRAP_TARGET" = "launcher" ]; then
    LAUNCHER_OS=$(/usr/bin/uname -s 2>/dev/null || true)
    LAUNCHER_ARCH=$(/usr/bin/uname -m 2>/dev/null || true)
    if [ "$LAUNCHER_OS" != "Darwin" ] || [ "$LAUNCHER_ARCH" != "arm64" ]; then
        fail "$EXIT_INCOMPLETE" "Unsupported platform. The Interactive Launcher supports macOS Apple Silicon only; no changes were made." "平台不支援。互動式 Launcher 僅支援 Apple Silicon macOS；未執行任何變更。"
    fi
fi

safe_directory_or_missing() {
    candidate=$1
    if [ -L "$candidate" ]; then
        return 1
    fi
    if [ -e "$candidate" ] && [ ! -d "$candidate" ]; then
        return 1
    fi
    return 0
}

safe_regular_file() {
    candidate=$1
    [ ! -L "$candidate" ] && [ -f "$candidate" ]
}

stat_dir_id() {
    if [ "$PLATFORM_FAMILY" = "linux" ]; then
        /usr/bin/stat -c '%d:%i' "$1" 2>/dev/null
    else
        /usr/bin/stat -f '%d:%i' "$1" 2>/dev/null
    fi
}

stat_dir_snapshot() {
    if [ "$PLATFORM_FAMILY" = "linux" ]; then
        /usr/bin/stat -c '%d:%i:%a:%Y' "$1" 2>/dev/null
    else
        /usr/bin/stat -f '%d:%i:%Lp:%m' "$1" 2>/dev/null
    fi
}

stat_path_identity() {
    if [ "$PLATFORM_FAMILY" = "linux" ]; then
        /usr/bin/stat -c '%d:%i:%a:%s:%Y' "$1" 2>/dev/null
    else
        /usr/bin/stat -f '%d:%i:%Lp:%z:%m' "$1" 2>/dev/null
    fi
}

stat_link_count() {
    if [ "$PLATFORM_FAMILY" = "linux" ]; then
        /usr/bin/stat -c '%h' "$1" 2>/dev/null
    else
        /usr/bin/stat -f '%l' "$1" 2>/dev/null
    fi
}

sha256_tool_available() {
    if [ "$PLATFORM_FAMILY" = "linux" ]; then
        [ -x /usr/bin/sha256sum ] || [ -x /usr/bin/shasum ]
    else
        [ -x /usr/bin/shasum ]
    fi
}

sha256_file() {
    if [ "$PLATFORM_FAMILY" = "linux" ] && [ -x /usr/bin/sha256sum ]; then
        /usr/bin/sha256sum "$1" 2>/dev/null
    else
        /usr/bin/shasum -a 256 "$1" 2>/dev/null
    fi
}

contains_wsl_marker() {
    case "$1" in
        *[Mm][Ii][Cc][Rr][Oo][Ss][Oo][Ff][Tt]*|*[Ww][Ss][Ll]*) return 0 ;;
        *) return 1 ;;
    esac
}

is_linux_wsl() {
    kernel_release=$(/usr/bin/uname -r 2>/dev/null || true)
    if [ -n "$kernel_release" ] && contains_wsl_marker "$kernel_release"; then
        return 0
    fi
    if [ -n "${WSL_DISTRO_NAME:-}" ] || [ -n "${WSL_INTEROP:-}" ]; then
        return 0
    fi
    if [ -f "$LINUX_PROC_VERSION_PATH" ] && [ -r "$LINUX_PROC_VERSION_PATH" ]; then
        proc_version=$(/bin/cat "$LINUX_PROC_VERSION_PATH" 2>/dev/null || true)
        if [ -n "$proc_version" ] && contains_wsl_marker "$proc_version"; then
            return 0
        fi
    fi
    return 1
}

strip_os_release_quotes() {
    val=$1
    case "$val" in
        \"*\") val=${val#\"}; val=${val%\"} ;;
        \'*\') val=${val#\'}; val=${val%\'} ;;
    esac
    printf '%s\n' "$val"
}

parse_linux_os_release() {
    LINUX_DISTRO_ID=""
    LINUX_DISTRO_VERSION=""
    os_release_file=$LINUX_OS_RELEASE_PATH
    if [ ! -f "$os_release_file" ] && [ "$os_release_file" = "/etc/os-release" ] \
        && [ -f "/usr/lib/os-release" ]; then
        os_release_file="/usr/lib/os-release"
    fi
    [ -f "$os_release_file" ] && [ -r "$os_release_file" ] || return 1
    while IFS= read -r raw_line || [ -n "$raw_line" ]; do
        case "$raw_line" in
            ID=*)
                LINUX_DISTRO_ID=$(strip_os_release_quotes "${raw_line#ID=}")
                ;;
            VERSION_ID=*)
                LINUX_DISTRO_VERSION=$(strip_os_release_quotes "${raw_line#VERSION_ID=}")
                ;;
        esac
    done < "$os_release_file"
    LINUX_DISTRO_ID=$(printf '%s' "$LINUX_DISTRO_ID" | /usr/bin/tr '[:upper:]' '[:lower:]' 2>/dev/null || printf '%s' "$LINUX_DISTRO_ID")
    [ -n "$LINUX_DISTRO_ID" ] && [ -n "$LINUX_DISTRO_VERSION" ]
}

directory_identity() {
    [ -d "$1" ] && [ ! -L "$1" ] || return 1
    stat_dir_id "$1"
}

managed_python_dir_snapshot() {
    managed_root="$ROOT/.setup/python"
    safe_directory_or_missing "$ROOT/.setup" || return 1
    safe_directory_or_missing "$managed_root" || return 1
    if [ ! -e "$managed_root" ]; then
        printf '%s\n' missing
        return 0
    fi
    root_identity=$(stat_dir_snapshot "$managed_root") || return 1
    managed_bin="$managed_root/bin"
    safe_directory_or_missing "$managed_bin" || return 1
    if [ -e "$managed_bin" ]; then
        bin_identity=$(stat_dir_snapshot "$managed_bin") || return 1
    else
        bin_identity=missing
    fi
    printf '%s\n%s\n' "$root_identity" "$bin_identity"
}

for directory in \
    "$ROOT/apps" "$ROOT/apps/api" "$ROOT/apps/widget" \
    "$ROOT/tools" "$ROOT/tools/setup_cli" "$TARGET_PACKAGE_DIR"; do
    safe_directory_or_missing "$directory" || fail "$EXIT_FAILED" "Repository contains an unsafe required directory." "Repository 必要目錄不安全。"
    [ -d "$directory" ] || fail "$EXIT_FAILED" "Repository structure is incomplete." "Repository 目錄結構不完整。"
done

for manifest in \
    "$ROOT/package.json" \
    "$ROOT/apps/api/pyproject.toml" \
    "$ROOT/tools/setup_cli/pyproject.toml" \
    "$ROOT/tools/setup_cli/uv.lock"; do
    safe_regular_file "$manifest" || fail "$EXIT_FAILED" "Repository manifest or CLI lockfile is missing or unsafe." "Repository manifest 或 CLI lockfile 缺少或不安全。"
done
safe_regular_file "$TARGET_SOURCE" \
    || fail "$EXIT_INCOMPLETE" "The requested CLI entry is unavailable or unsafe; no tools or environments were changed." "要求的 CLI 入口不存在或不安全；未變更工具或環境。"
if [ -e "$ROOT/.nvmrc" ] || [ -L "$ROOT/.nvmrc" ]; then
    safe_regular_file "$ROOT/.nvmrc" \
        || fail "$EXIT_FAILED" "Repository .nvmrc is not a safe regular file." ".nvmrc 不是安全的一般檔案。"
fi

OS_NAME=$(/usr/bin/uname -s 2>/dev/null) || fail "$EXIT_FAILED" "Platform cannot be verified." "無法確認執行平台。"
ARCH_NAME=$(/usr/bin/uname -m 2>/dev/null) || fail "$EXIT_FAILED" "Platform architecture cannot be verified." "無法確認平台架構。"
if [ "$BOOTSTRAP_TARGET" = "launcher" ] \
    && { [ "$OS_NAME" != "Darwin" ] || [ "$ARCH_NAME" != "arm64" ]; }; then
    fail "$EXIT_INCOMPLETE" "Unsupported platform. The Interactive Launcher supports macOS Apple Silicon only; no changes were made." "平台不支援。互動式 Launcher 僅支援 Apple Silicon macOS；未執行任何變更。"
fi
if [ "$OS_NAME" = "Darwin" ] && [ "$ARCH_NAME" = "arm64" ]; then
    PLATFORM_FAMILY="darwin"
    PLATFORM_LABEL_EN="macOS Apple Silicon"
    PLATFORM_LABEL_ZH="Apple Silicon macOS"
elif [ "$OS_NAME" = "Linux" ]; then
    linux_supported=0
    case "$ARCH_NAME" in
        x86_64|amd64)
            if ! is_linux_wsl && parse_linux_os_release; then
                case "$LINUX_DISTRO_ID:$LINUX_DISTRO_VERSION" in
                    debian:12|debian:13|ubuntu:22.04|ubuntu:24.04)
                        linux_supported=1
                        ;;
                esac
            fi
            ;;
    esac
    if [ "$linux_supported" -ne 1 ]; then
        fail "$EXIT_INCOMPLETE" "Unsupported platform. Bootstrap supports macOS Apple Silicon and native Debian 12/13 or Ubuntu 22.04/24.04 LTS (64-bit x86_64); no changes were made." "平台不支援。Bootstrap 僅支援 Apple Silicon macOS 與原生 Debian 12/13 或 Ubuntu 22.04/24.04 LTS（64 位元 x86_64）；未執行任何變更。"
    fi
    PLATFORM_FAMILY="linux"
    UV_BOOTSTRAP_SHA256=$LINUX_UV_BOOTSTRAP_SHA256
    UV_ARCHIVE_PREFIX="uv-x86_64-unknown-linux-gnu"
    UV_ARCHIVE_NAME="uv-x86_64-unknown-linux-gnu.tar.gz"
    UV_ARCHIVE_MEMBER="uv-x86_64-unknown-linux-gnu/uv"
    PLATFORM_LABEL_EN="Linux (${LINUX_DISTRO_ID} ${LINUX_DISTRO_VERSION}, x86_64)"
    PLATFORM_LABEL_ZH="Linux（${LINUX_DISTRO_ID} ${LINUX_DISTRO_VERSION}，x86_64）"
else
    fail "$EXIT_INCOMPLETE" "Unsupported platform. Bootstrap supports macOS Apple Silicon and native Debian 12/13 or Ubuntu 22.04/24.04 LTS (64-bit x86_64); no changes were made." "平台不支援。Bootstrap 僅支援 Apple Silicon macOS 與原生 Debian 12/13 或 Ubuntu 22.04/24.04 LTS（64 位元 x86_64）；未執行任何變更。"
fi

CLI_VENV="$CLI_DIR/.venv"
CLI_PYTHON="$CLI_VENV/bin/python"
PYTHON_PATH=""
PYTHON_IDENTITY=""
UV_MANAGED_DIR="$ROOT/.setup/bootstrap-uv"
UV_MANAGED_BIN="$UV_MANAGED_DIR/uv"
PYTHON_INSTALL_DIR="$ROOT/.setup/python"
LOCKFILE="$CLI_DIR/uv.lock"

safe_directory_or_missing "$ROOT/.setup" \
    || fail "$EXIT_FAILED" "Repository .setup path is unsafe." "Repository 的 .setup 路徑不安全。"
if [ -d "$ROOT/.setup" ]; then
    SETUP_DIR_ID=$(directory_identity "$ROOT/.setup") \
        || fail "$EXIT_FAILED" "Repository .setup identity cannot be verified." "無法驗證 Repository .setup 身分。"
fi
safe_directory_or_missing "$ROOT/.setup/bootstrap-uv" \
    || fail "$EXIT_FAILED" "The managed uv destination is unsafe." "uv 管理安裝路徑不安全。"
safe_directory_or_missing "$ROOT/.setup/python" \
    || fail "$EXIT_FAILED" "The managed Python destination is unsafe." "Python 管理安裝路徑不安全。"
INITIAL_MANAGED_PYTHON_SNAPSHOT=$(managed_python_dir_snapshot) \
    || fail "$EXIT_FAILED" "The managed Python directory identity is unsafe." "管理版 Python 目錄身分不安全。"
EXPECTED_MANAGED_PYTHON_SNAPSHOT=$INITIAL_MANAGED_PYTHON_SNAPSHOT
safe_directory_or_missing "$CLI_VENV" \
    || fail "$EXIT_FAILED" "The CLI virtual environment path is unsafe; it will not be replaced." "CLI 虛擬環境路徑不安全；不會覆蓋或重建。"
if [ -d "$CLI_VENV" ]; then
    CLI_VENV_EXISTED=1
    safe_directory_or_missing "$CLI_VENV/bin" \
        || fail "$EXIT_FAILED" "The CLI virtual environment bin directory is unsafe." "CLI 虛擬環境 bin 目錄不安全。"
    [ -d "$CLI_VENV/bin" ] \
        || fail "$EXIT_FAILED" "The existing CLI virtual environment is incomplete; it will not be recreated." "既有 CLI 虛擬環境不完整；不會自動重建。"
    [ ! -L "$CLI_PYTHON" ] || [ -f "$CLI_PYTHON" ] \
        || fail "$EXIT_FAILED" "The CLI interpreter path is unsafe." "CLI interpreter 路徑不安全。"
    [ -f "$CLI_PYTHON" ] && [ -x "$CLI_PYTHON" ] \
        || fail "$EXIT_FAILED" "The existing CLI interpreter is missing or not executable; it will not be replaced." "既有 CLI interpreter 缺少或不可執行；不會自動替換。"
fi

LOCK_SNAPSHOT=$(sha256_file "$LOCKFILE") \
    || fail "$EXIT_FAILED" "The CLI lockfile cannot be safely inspected." "無法安全檢查 CLI lockfile。"
LOCK_SNAPSHOT=${LOCK_SNAPSHOT%% *}

# Preserve the caller's absolute, safe PATH order, then append fixed system fallbacks.
# Empty and relative entries (including `.`) are excluded. No parent environment changes.
ORIGINAL_PATH=${PATH:-}
CALLER_CWD=$(cd -P . 2>/dev/null && pwd -P) \
    || fail "$EXIT_FAILED" "The caller working directory cannot be resolved safely." "無法安全解析呼叫端工作目錄。"
SAFE_PATH=""
PATH_ENTRIES=()
PATH_INPUT=()
set -f
saved_ifs=$IFS
IFS=:
PATH_INPUT=($ORIGINAL_PATH)
IFS=$saved_ifs
append_safe_path_entry() {
    entry=$1
    case "$entry" in
        /*) ;;
        *) return 0 ;;
    esac
    [ ! -L "$entry" ] && [ -d "$entry" ] || return 0
    canonical_entry=$(cd -P "$entry" 2>/dev/null && pwd -P) || return 0
    [ "$canonical_entry" != "$CALLER_CWD" ] || return 0
    for existing_entry in "${PATH_ENTRIES[@]}"; do
        [ "$existing_entry" = "$canonical_entry" ] && return 0
    done
    PATH_ENTRIES+=("$canonical_entry")
    if [ -z "$SAFE_PATH" ]; then
        SAFE_PATH=$canonical_entry
    else
        SAFE_PATH="$SAFE_PATH:$canonical_entry"
    fi
}
for path_entry in "${PATH_INPUT[@]}"; do
    append_safe_path_entry "$path_entry"
done
if [ "$PLATFORM_FAMILY" = "darwin" ]; then
    for path_entry in /opt/homebrew/bin /usr/local/bin /usr/bin /bin /usr/sbin /sbin; do
        append_safe_path_entry "$path_entry"
    done
else
    for path_entry in /usr/local/bin /usr/bin /bin /usr/sbin /sbin; do
        append_safe_path_entry "$path_entry"
    done
fi
set +f
[ -n "$SAFE_PATH" ] || fail "$EXIT_FAILED" "No safe executable search path is available." "沒有可用的安全 executable 搜尋路徑。"
PATH=$SAFE_PATH
export PATH

resolve_file() {
    candidate=$1
    case "$candidate" in
        /*) ;;
        *) candidate="$PWD/$candidate" ;;
    esac
    attempts=0
    while [ -L "$candidate" ]; do
        attempts=$((attempts + 1))
        [ "$attempts" -le 20 ] || return 1
        link=$(/usr/bin/readlink "$candidate" 2>/dev/null) || return 1
        case "$link" in
            /*) candidate=$link ;;
            *) candidate="$(/usr/bin/dirname "$candidate")/$link" ;;
        esac
        parent=$(/usr/bin/dirname "$candidate") || return 1
        leaf=$(/usr/bin/basename "$candidate") || return 1
        parent=$(cd -P "$parent" 2>/dev/null && pwd -P) || return 1
        candidate="$parent/$leaf"
    done
    parent=$(/usr/bin/dirname "$candidate") || return 1
    leaf=$(/usr/bin/basename "$candidate") || return 1
    parent=$(cd -P "$parent" 2>/dev/null && pwd -P) || return 1
    printf '%s/%s\n' "$parent" "$leaf"
}

run_bounded() {
    limit_seconds=$1
    shift
    [ -x /usr/bin/perl ] || return 125
    /usr/bin/perl -e 'my $limit = shift; alarm($limit); exec @ARGV; exit 127;' \
        "$limit_seconds" "$@"
}

file_identity() {
    [ -f "$1" ] && [ ! -L "$1" ] || return 1
    stat_path_identity "$1"
}

# Run a mutating child in its own process group so Ctrl+C/TERM can be forwarded
# and descendants created by that child receive bounded TERM/KILL cleanup.
run_interruptible() {
    [ -x /usr/bin/perl ] || return 125
    /usr/bin/perl -MPOSIX=setpgid,WNOHANG -e '
        use strict; use warnings; use Time::HiRes qw(time sleep); use IO::Select;
        my $signal = 0;
        $SIG{INT} = sub { $signal = 130 };
        $SIG{TERM} = sub { $signal = 143 };
        my ($read_ready, $write_ready);
        pipe($read_ready, $write_ready) or exit 125;
        my $pid = fork();
        exit 127 unless defined $pid;
        if ($pid == 0) {
            close($read_ready);
            my $group_ok = eval { setpgid(0, 0); 1 };
            my $group = getpgrp(0);
            $group_ok = 0 unless $group_ok && defined($group) && $group == $$;
            syswrite($write_ready, $group_ok ? "1" : "0");
            close($write_ready);
            exit 125 unless $group_ok;
            $SIG{INT} = "DEFAULT"; $SIG{TERM} = "DEFAULT";
            exec @ARGV; exit 127;
        }
        close($write_ready);
        my $select = IO::Select->new($read_ready);
        my $ready = "";
        my $group_ok = $select->can_read(2) ? sysread($read_ready, $ready, 1) && $ready eq "1" : 0;
        close($read_ready);
        unless ($group_ok) {
            kill "TERM", $pid;
            my $until = time() + 1.0;
            while (time() < $until) { my $r = waitpid($pid, WNOHANG); last if $r == $pid || $r == -1; sleep(0.02); }
            kill "KILL", $pid if waitpid($pid, WNOHANG) == 0;
            my $reap_by = time() + 1.0;
            while (time() < $reap_by) { my $r = waitpid($pid, WNOHANG); last if $r == $pid || $r == -1; sleep(0.02); }
            print STDERR "Bootstrap could not establish or reap its child process group.\n" if waitpid($pid, WNOHANG) == 0;
            exit($signal || 125);
        }
        my $pgid = $pid; # The child confirmed it created and owns this new group.
        my $status;
        my $reaped = 0;
        my $cleanup = sub {
            my ($code) = @_;
            my $alive = kill(0, -$pgid);
            if ($alive) {
                kill "TERM", -$pgid;
                my $grace = time() + 2.0;
                while (time() < $grace && kill(0, -$pgid)) { sleep(0.05); }
                if (kill(0, -$pgid)) {
                    kill "KILL", -$pgid;
                    my $kill_by = time() + 2.0;
                    while (time() < $kill_by && kill(0, -$pgid)) { sleep(0.05); }
                }
                if (kill(0, -$pgid)) {
                    print STDERR "Bootstrap could not confirm cleanup of its child process group.\n";
                    $code = 125 unless $signal;
                }
            }
            unless ($reaped) {
                my $reap_by = time() + 2.0;
                while (time() < $reap_by) {
                    my $r = waitpid($pid, WNOHANG);
                    if ($r == $pid || $r == -1) { $reaped = 1; last; }
                    sleep(0.05);
                }
                unless ($reaped) {
                    print STDERR "Bootstrap could not reap its child process.\n";
                    $code = 125 unless $signal;
                }
            }
            exit($signal || $code);
        };
        while (1) {
            if (!$reaped) {
                my $waited = waitpid($pid, WNOHANG);
                if ($waited == $pid) { $status = $?; $reaped = 1; }
                elsif ($waited == -1) { $status = 32512; $reaped = 1; }
            }
            if ($signal) { $cleanup->($signal); }
            if ($reaped) {
                my $code = ($status & 127) ? 128 + ($status & 127) : ($status >> 8);
                $cleanup->($code); # Also reap descendants left by a successful direct child.
            }
            sleep(0.05);
        }
    ' "$@" &
    ACTIVE_COMMAND_PID=$!
    wait "$ACTIVE_COMMAND_PID"
    command_status=$?
    if [ "$INTERRUPT_REQUESTED" -eq 1 ]; then
        wait "$ACTIVE_COMMAND_PID" 2>/dev/null || true
        command_status=130
        INTERRUPT_REQUESTED=0
    elif [ "$TERMINATE_REQUESTED" -eq 1 ]; then
        wait "$ACTIVE_COMMAND_PID" 2>/dev/null || true
        command_status=143
        TERMINATE_REQUESTED=0
    fi
    ACTIVE_COMMAND_PID=""
    return "$command_status"
}

exit_if_interrupted() {
    case "$1" in
        130)
            say "Bootstrap cancelled. The current operation may be incomplete; completed files were left in place." \
                "Bootstrap 已取消。目前操作可能未完成；已完成檔案會保留。" >&2
            cleanup_tmp || true
            exit "$EXIT_CANCELLED"
            ;;
        143)
            say "Bootstrap received SIGTERM. The current operation may be incomplete; inspect managed paths before retrying." \
                "Bootstrap 收到 SIGTERM。目前操作可能未完成；重試前請檢查管理路徑。" >&2
            cleanup_tmp || true
            exit 143
            ;;
    esac
    return 0
}

uv_version_matches_pin() {
    uv_version_regex='^uv[[:space:]]+([0-9]+\.[0-9]+\.[0-9]+)([[:space:]]+\(.*\))?$'
    version_output=$(run_bounded 10 /usr/bin/env -i PATH="$SAFE_PATH" HOME="${HOME:-/}" \
        UV_NO_CONFIG=1 UV_NO_ENV_FILE=1 "$1" --version 2>/dev/null) || return 1
    [[ "$version_output" =~ $uv_version_regex ]] \
        || return 1
    [ "${BASH_REMATCH[1]}" = "$UV_BOOTSTRAP_VERSION" ]
}

probe_uv_capabilities() {
    probe_uv=$1
    uv_version_regex='^uv[[:space:]]+([0-9]+\.[0-9]+\.[0-9]+)([[:space:]]+\(.*\))?$'
    UV_PROBE_KIND="Error"
    [ -f "$probe_uv" ] && [ -x "$probe_uv" ] && [ ! -L "$probe_uv" ] || return 1
    probe_version=$(run_bounded 10 /usr/bin/env -i PATH="$SAFE_PATH" HOME="${HOME:-/}" \
        UV_NO_CONFIG=1 UV_NO_ENV_FILE=1 "$probe_uv" --version 2>/dev/null) || return 1
    [[ "$probe_version" =~ $uv_version_regex ]] || return 1
    probe_sync=$(run_bounded 10 /usr/bin/env -i PATH="$SAFE_PATH" HOME="${HOME:-/}" \
        UV_NO_CONFIG=1 UV_NO_ENV_FILE=1 "$probe_uv" sync --help 2>/dev/null) || return 1
    probe_find=$(run_bounded 10 /usr/bin/env -i PATH="$SAFE_PATH" HOME="${HOME:-/}" \
        UV_NO_CONFIG=1 UV_NO_ENV_FILE=1 "$probe_uv" python find --help 2>/dev/null) || return 1
    probe_install=$(run_bounded 10 /usr/bin/env -i PATH="$SAFE_PATH" HOME="${HOME:-/}" \
        UV_NO_CONFIG=1 UV_NO_ENV_FILE=1 "$probe_uv" python install --help 2>/dev/null) || return 1
    UV_PROBE_KIND="Incompatible"
    [[ "$probe_sync" == *"--locked"* && "$probe_sync" == *"--no-python-downloads"* \
        && "$probe_sync" == *"--no-config"* && "$probe_sync" == *"--python"* \
        && "$probe_find" == *"--managed-python"* && "$probe_find" == *"--no-python-downloads"* \
        && "$probe_find" == *"--no-config"* && "$probe_install" == *"--no-config"* ]]
}

python_version_ok() {
    executable=$1
    PYTHON_VERIFIED_EXECUTABLE=""
    [ -f "$executable" ] && [ -x "$executable" ] || return 2
    expected_executable=$(resolve_file "$executable") || return 2
    apple_python_probe_state "$executable" "$expected_executable"
    shim_status=$?
    [ "$shim_status" -eq 0 ] || return 2
    [ -n "$APPLE_PYTHON_EXPECTED_RUNTIME" ] || return 2
    expected_executable=$APPLE_PYTHON_EXPECTED_RUNTIME
    result=$(run_bounded 10 /usr/bin/env -i PATH="$SAFE_PATH" HOME="${HOME:-/}" \
        "$executable" -I -B -c 'import os,platform,sys; print("%d.%d.%d" % sys.version_info[:3]); print(os.path.realpath(sys.executable)); print(os.path.realpath(sys.prefix)); print(os.path.realpath(sys.base_prefix)); print(platform.machine() if sys.argv[1] == "darwin" else f"{platform.machine()}/{platform.architecture()[0]}"); print("__EMBAID_PYTHON_PROBE_END__")' "$PLATFORM_FAMILY" 2>/dev/null)
    command_status=$?
    [ "$command_status" -eq 0 ] || return 2
    if [ "$APPLE_PYTHON_SHIM_CONFIRMED" -eq 1 ]; then
        current_developer_python_identity=$(file_identity "$expected_executable") || return 2
        [ "$current_developer_python_identity" = "$APPLE_PYTHON_EXPECTED_RUNTIME_IDENTITY" ] \
            || return 2
    fi
    actual_version=${result%%$'\n'*}
    result=${result#*$'\n'}
    actual_executable=${result%%$'\n'*}
    result=${result#*$'\n'}
    actual_prefix=${result%%$'\n'*}
    result=${result#*$'\n'}
    actual_base_prefix=${result%%$'\n'*}
    result=${result#*$'\n'}
    case "$result" in *$'\n'*) ;; *) return 2 ;; esac
    actual_arch=${result%%$'\n'*}
    probe_end=${result#*$'\n'}
    [ -n "$actual_version" ] && [ -n "$actual_executable" ] \
        && [ -n "$actual_prefix" ] && [ -n "$actual_base_prefix" ] \
        && [ -n "$actual_arch" ] && [ "$probe_end" = "__EMBAID_PYTHON_PROBE_END__" ] \
        || return 2
    case "$actual_version:$actual_executable:$actual_prefix:$actual_base_prefix:$actual_arch" in
        *$'\n'*|:*|*::*) return 2 ;;
    esac
    result=$actual_version
    PYTHON_PREFIX=$actual_prefix
    PYTHON_BASE_PREFIX=$actual_base_prefix
    PYTHON_ARCH=$actual_arch
    [ "$actual_executable" = "$expected_executable" ] || return 2
    [[ "$result" =~ ^([0-9]+)\.([0-9]+)\.([0-9]+)$ ]] || return 2
    major=${BASH_REMATCH[1]}
    minor=${BASH_REMATCH[2]}
    # A venv (including apps/api/.venv) is not a base Python candidate.
    # Probe its runtime identity instead of classifying it as a missing binary.
    [ "$actual_prefix" = "$actual_base_prefix" ] || return 3
    if [ "$PLATFORM_FAMILY" = "linux" ]; then
        case "$actual_arch" in x86_64/64bit|amd64/64bit) ;; *) return 1 ;; esac
    else
        case "$actual_arch" in arm64|aarch64) ;; *) return 1 ;; esac
    fi
    PYTHON_VERIFIED_EXECUTABLE=$expected_executable
    if [ "$major" -gt 3 ] || { [ "$major" -eq 3 ] && [ "$minor" -ge 13 ]; }; then
        return 0
    fi
    return 1
}

# Apple's /usr/bin/python3 may be a developer-tools shim. On a fresh macOS
# install, invoking it can open the Command Line Tools installer. Check the
# active developer directory first and only run the shim when that state is
# positively confirmed. Return 0=usable to probe, 1=known unavailable, 2=unknown.
apple_python_probe_state() {
    candidate=$1
    resolved=$2
    APPLE_PYTHON_SHIM_CONFIRMED=0
    APPLE_PYTHON_EXPECTED_RUNTIME=$resolved
    APPLE_PYTHON_EXPECTED_RUNTIME_IDENTITY=""
    if [ "$PLATFORM_FAMILY" != "darwin" ]; then
        return 0
    fi
    known_shim_resolved=""
    if [ "$candidate" != "$APPLE_PYTHON_SHIM_PATH" ] \
        && [ "$resolved" != "$APPLE_PYTHON_SHIM_PATH" ]; then
        known_shim_resolved=$(resolve_file "$APPLE_PYTHON_SHIM_PATH" 2>/dev/null) || true
    fi
    if [ "$candidate" != "$APPLE_PYTHON_SHIM_PATH" ] \
        && [ "$resolved" != "$APPLE_PYTHON_SHIM_PATH" ] \
        && { [ -z "$known_shim_resolved" ] || [ "$candidate" != "$known_shim_resolved" ]; } \
        && { [ -z "$known_shim_resolved" ] || [ "$resolved" != "$known_shim_resolved" ]; }; then
        return 0
    fi
    APPLE_PYTHON_SHIM_CONFIRMED=1
    [ -x "$XCODE_SELECT_PATH" ] || return 2
    developer_output=$(run_bounded 5 /usr/bin/env -i PATH="$SAFE_PATH" LC_ALL=C \
        "$XCODE_SELECT_PATH" -p 2>&1)
    developer_status=$?
    if [ "$developer_status" -eq 0 ]; then
        case "$developer_output" in
            /*) [ -d "$developer_output" ] || return 2 ;;
            *) return 2 ;;
        esac
        developer_directory=$(cd -P "$developer_output" 2>/dev/null && pwd -P) || return 2
        developer_python=$(resolve_file "$developer_directory/usr/bin/python3") || return 2
        case "$developer_python" in
            "$developer_directory"/*) ;;
            *) return 2 ;;
        esac
        [ -f "$developer_python" ] && [ -x "$developer_python" ] && [ ! -L "$developer_python" ] \
            || return 2
        APPLE_PYTHON_EXPECTED_RUNTIME_IDENTITY=$(file_identity "$developer_python") || return 2
        APPLE_PYTHON_EXPECTED_RUNTIME=$developer_python
        return 0
    fi
    if [ "$developer_status" -eq 2 ]; then
        case "$developer_output" in
            *[Uu]nable\ to\ get\ active\ developer\ directory*) return 1 ;;
        esac
    fi
    return 2
}

venv_identity() {
    executable=$1
    output=$(run_bounded 10 /usr/bin/env -i PATH="$SAFE_PATH" HOME="${HOME:-/}" \
        "$executable" -I -B -c 'import os,platform,sys; p=os.path.abspath(sys.argv[1]); a=os.path.abspath(sys.prefix); expected=os.path.realpath(sys.argv[2]); actual=os.path.realpath(sys.executable); fam=sys.argv[3]; arch=(platform.machine().lower() in ("x86_64", "amd64") and platform.architecture()[0] == "64bit") if fam == "linux" else (platform.machine().lower() in ("arm64", "aarch64")); print("valid" if a == p and actual == expected and sys.version_info >= (3,13) and arch else "wrong_prefix" if a != p or actual != expected else "incompatible")' "$CLI_VENV" "$executable" "$PLATFORM_FAMILY" 2>/dev/null)
    status=$?
    [ "$status" -eq 0 ] || return 2
    case "$output" in
        valid) return 0 ;;
        incompatible) return 1 ;;
        wrong_prefix) return 3 ;;
        *) return 2 ;;
    esac
}

safe_venv_layout() {
    [ ! -L "$CLI_VENV/pyvenv.cfg" ] && [ -f "$CLI_VENV/pyvenv.cfg" ] \
        || return 1
    for directory in "$CLI_VENV/bin" "$CLI_VENV/lib"; do
        [ ! -L "$directory" ] && [ -d "$directory" ] || return 1
    done
    [ ! -L "$CLI_PYTHON" ] || [ -f "$CLI_PYTHON" ] || return 1
    PYTHON_SITE=$(run_bounded 10 /usr/bin/env -i PATH="$SAFE_PATH" HOME="${HOME:-/}" \
        "$CLI_PYTHON" -I -B -c 'import sysconfig; print(sysconfig.get_path("purelib"))' 2>/dev/null) \
        || return 1
    site_parent=${PYTHON_SITE%/site-packages}
    [ ! -L "$site_parent" ] && [ -d "$site_parent" ] \
        && [ ! -L "$PYTHON_SITE" ] && [ -d "$PYTHON_SITE" ] || return 1
    site_parent_real=$(cd -P "$site_parent" 2>/dev/null && pwd -P) || return 1
    cli_lib_real=$(cd -P "$CLI_VENV/lib" 2>/dev/null && pwd -P) || return 1
    case "$site_parent_real/site-packages" in
        "$cli_lib_real"/python*/site-packages) ;;
        *) return 1 ;;
    esac
    return 0
}

cli_venv_snapshot() {
    if [ ! -e "$CLI_VENV" ] && [ ! -L "$CLI_VENV" ]; then
        printf '%s\n' missing
        return 0
    fi
    safe_directory_or_missing "$CLI_VENV" || return 1
    safe_venv_layout || return 1
    venv_identity "$CLI_PYTHON" || return 1
    for path in "$CLI_VENV" "$CLI_VENV/pyvenv.cfg" "$CLI_VENV/bin" \
        "$CLI_VENV/lib" "$CLI_PYTHON"; do
        path_identity=$(stat_path_identity "$path") || return 1
        printf '%s\n' "$path_identity"
    done
    cfg_digest=$(sha256_file "$CLI_VENV/pyvenv.cfg") || return 1
    printf '%s\n' "${cfg_digest%% *}"
    if [ -L "$CLI_PYTHON" ]; then
        python_link=$(/usr/bin/readlink "$CLI_PYTHON" 2>/dev/null) || return 1
        printf 'link:%s\n' "$python_link"
    else
        printf '%s\n' regular
    fi
}

INITIAL_CLI_VENV_SNAPSHOT=$(cli_venv_snapshot) \
    || fail "$EXIT_FAILED" "The existing CLI virtual environment identity is unsafe." "既有 CLI 虛擬環境身分不安全。"

assert_selected_uv() {
    [ -n "$UV_BIN" ] && [ -n "$UV_IDENTITY" ] || return 1
    current_uv_identity=$(file_identity "$UV_BIN") || return 1
    [ "$current_uv_identity" = "$UV_IDENTITY" ] || return 1
    probe_uv_capabilities "$UV_BIN" || return 1
    return 0
}

capture_python_identity() {
    selected=$1
    selected_resolved=$(resolve_file "$selected") || return 1
    selected_identity=$(file_identity "$selected_resolved") || return 1
    printf '%s\n%s\n' "$selected_resolved" "$selected_identity"
}

prepare_api_base_python_handoff() {
    API_BASE_PYTHON_HANDOFF=""
    API_BASE_PYTHON_IDENTITY_HANDOFF=""
    handoff_candidate=""
    handoff_identity=""

    if [ -n "${PYTHON_PATH:-}" ] && [ "$PYTHON_PATH" != "$CLI_PYTHON" ]; then
        handoff_candidate=$PYTHON_PATH
        handoff_identity=${PYTHON_IDENTITY:-}
        [ -n "$handoff_identity" ] \
            || fail "$EXIT_FAILED" "The selected base Python identity is unavailable." "無法取得所選 base Python 的身分。"
        assert_selected_python "$handoff_candidate" \
            || fail "$EXIT_FAILED" "The selected base Python changed before $TARGET_NAME handoff." "$TARGET_NAME 啟動前所選 base Python 已改變。"
    else
        # A ready CLI venv is not an API venv or base interpreter. Derive its
        # base executable, then independently verify the base-runtime contract.
        handoff_candidate=$(/usr/bin/env -i PATH="$SAFE_PATH" HOME="${HOME:-/}" \
            "$CLI_PYTHON" -I -S -B -c 'import sys; print(getattr(sys, "_base_executable", ""))' 2>/dev/null) \
            || handoff_candidate=""
        [ -n "$handoff_candidate" ] \
            || fail "$EXIT_FAILED" "The CLI base Python could not be identified safely." "無法安全識別 CLI 使用的 base Python。"
        handoff_candidate=$(resolve_file "$handoff_candidate" 2>/dev/null) \
            || fail "$EXIT_FAILED" "The CLI base Python path is unsafe." "CLI base Python 路徑不安全。"
        case "$handoff_candidate" in
            "$CLI_VENV"/*|"$ROOT/apps/api/.venv"/*)
                fail "$EXIT_FAILED" "The CLI base Python resolves inside a virtual environment." "CLI base Python 實際指向虛擬環境。" ;;
        esac
        python_version_ok "$handoff_candidate"
        [ "$?" -eq 0 ] \
            || fail "$EXIT_FAILED" "The CLI base Python version, architecture, or runtime identity is incompatible." "CLI base Python 的版本、架構或 runtime 身分不相容。"
        if [ "$APPLE_PYTHON_SHIM_CONFIRMED" -eq 1 ]; then
            [ -n "$PYTHON_VERIFIED_EXECUTABLE" ] \
                || fail "$EXIT_FAILED" "The Apple Python handoff target could not be verified." "無法驗證 Apple Python handoff 目標。"
            handoff_candidate=$PYTHON_VERIFIED_EXECUTABLE
            python_version_ok "$handoff_candidate"
            [ "$?" -eq 0 ] && [ "$PYTHON_VERIFIED_EXECUTABLE" = "$handoff_candidate" ] \
                || fail "$EXIT_FAILED" "The Apple Python runtime changed before $TARGET_NAME handoff." "$TARGET_NAME 啟動前 Apple Python runtime 已變更。"
        fi
        handoff_identity=$(capture_python_identity "$handoff_candidate") \
            || fail "$EXIT_FAILED" "The CLI base Python identity cannot be verified." "無法驗證 CLI base Python 身分。"
    fi

    API_BASE_PYTHON_HANDOFF=$handoff_candidate
    API_BASE_PYTHON_IDENTITY_HANDOFF=$handoff_identity
}

launch_target() {
    [ -d "$TARGET_PACKAGE_DIR" ] && [ ! -L "$TARGET_PACKAGE_DIR" ] \
        && safe_regular_file "$TARGET_SOURCE" \
        || fail "$EXIT_INCOMPLETE" "The requested CLI entry became unavailable or unsafe before handoff." "交接前要求的 CLI 入口已不存在或不安全。"
    prepare_api_base_python_handoff
    if [ "$BOOTSTRAP_TARGET" = "wizard" ]; then
        cleanup_tmp \
            || fail "$EXIT_FAILED" "Bootstrap temporary files could not be safely removed; Wizard handoff was stopped." "無法安全清除 Bootstrap 暫存檔；已停止啟動精靈。"
    else
        cleanup_tmp \
            || fail "$EXIT_FAILED" "Bootstrap temporary files could not be safely removed; Launcher handoff was stopped." "無法安全清除 Bootstrap 暫存檔；已停止啟動 Launcher。"
    fi
    EMBAID_SETUP_API_BASE_PYTHON="$API_BASE_PYTHON_HANDOFF" \
    EMBAID_SETUP_API_BASE_PYTHON_IDENTITY="$API_BASE_PYTHON_IDENTITY_HANDOFF" \
    PATH="${UV_HANDOFF_DIR:+$UV_HANDOFF_DIR:}$SAFE_PATH" \
        exec "$CLI_PYTHON" -I -B -m "$TARGET_MODULE" --root "$ROOT" "${FORWARDED_ARGS[@]}"
}

assert_selected_python() {
    selected=$1
    if [ "$selected" = "$CLI_PYTHON" ]; then
        current_venv_snapshot=$(cli_venv_snapshot) || return 1
        [ "$current_venv_snapshot" = "$INITIAL_CLI_VENV_SNAPSHOT" ] || return 1
        venv_identity "$CLI_PYTHON" || return 1
        return 0
    fi
    python_version_ok "$selected" || return 1
    current_python_identity=$(capture_python_identity "$selected") || return 1
    [ "$current_python_identity" = "$PYTHON_IDENTITY" ]
}

validate_repository() {
    executable=$1
    validation_output=$(run_bounded 20 /usr/bin/env -i PATH="$SAFE_PATH" HOME="${HOME:-/}" \
        "$executable" -I -B -c '
import hashlib, json, os, sys, tomllib
from pathlib import Path
sys.path.insert(0, sys.argv[2])
from setup_cli.wizard_orchestrator import repository_root
from setup_cli.installation.requirements import read_repository_requirements
root = Path(sys.argv[1])
try:
    checked = repository_root(root)
    if checked != root:
        raise ValueError("root identity changed")
    read_repository_requirements(root)
    cli = tomllib.loads((root / "tools/setup_cli/pyproject.toml").read_text(encoding="utf-8"))
    if cli.get("project", {}).get("requires-python") != ">=3.13":
        raise ValueError("unsupported CLI Python requirement")
    lock_path = root / "tools/setup_cli/uv.lock"
    if not os.path.isfile(lock_path) or os.path.islink(lock_path):
        raise ValueError("unsafe CLI lockfile")
    lock = tomllib.loads(lock_path.read_text(encoding="utf-8"))
    if not isinstance(lock.get("version"), int) or not isinstance(lock.get("package"), list):
        raise ValueError("invalid CLI lockfile structure")
    digest = hashlib.sha256()
    for name in ("package.json", "apps/api/pyproject.toml", "tools/setup_cli/pyproject.toml", ".nvmrc", "tools/setup_cli/uv.lock"):
        path = root / name
        digest.update(name.encode("utf-8") + b"\0")
        if path.exists():
            if path.is_symlink() or not path.is_file():
                raise ValueError("unsafe manifest")
            digest.update(path.read_bytes())
        else:
            digest.update(b"<missing>")
        digest.update(b"\0")
except Exception:
    raise SystemExit(1)
print("valid:" + digest.hexdigest())
' "$ROOT" "$CLI_DIR" 2>/dev/null)
    status=$?
    [ "$status" -eq 0 ] || return 1
    case "$validation_output" in
        valid:*) REPOSITORY_SNAPSHOT=${validation_output#valid:}; return 0 ;;
        *) return 1 ;;
    esac
}

cli_runtime_ready() {
    executable=$1
    target=$2
    output=$(run_bounded 15 /usr/bin/env -i PATH="$SAFE_PATH" HOME="${HOME:-/}" \
        "$executable" -I -B -c '
import importlib, io, sys
from pathlib import Path
targets = {
    "wizard": ("setup_cli.doctor", "setup_cli.wizard"),
    "launcher": ("setup_cli.launcher",),
}
modules = targets.get(sys.argv[2])
if modules is None:
    print("error")
    raise SystemExit(0)
try:
    from setup_cli.installation.bootstrap import cli_bootstrap_ready
    from setup_cli.installation.context import ExecutionContext
    from rich.console import Console
    Console(file=io.StringIO(), width=40)
except ModuleNotFoundError as error:
    if error.name in {"rich", "setup_cli"}:
        print("dependencies_missing")
        raise SystemExit(0)
    print("error")
    raise SystemExit(0)
except Exception:
    print("error")
    raise SystemExit(0)
context = ExecutionContext(Path(sys.argv[1]))
if not cli_bootstrap_ready(context):
    print("error")
    raise SystemExit(0)
try:
    for module in modules:
        importlib.import_module(module)
except ModuleNotFoundError as error:
    if error.name == "rich":
        print("dependencies_missing")
    else:
        print("error")
except Exception:
    print("error")
else:
    print("ready")
' "$ROOT" "$target" 2>/dev/null)
    status=$?
    [ "$status" -eq 0 ] || return 2
    case "$output" in
        ready) return 0 ;;
        dependencies_missing) return 1 ;;
        *) return 2 ;;
    esac
}

# A previously bootstrapped repository-local uv is made visible to the selected CLI
# only after the same bounded capability probe used by the Bootstrap path.
if [ -f "$UV_MANAGED_BIN" ] && [ ! -L "$UV_MANAGED_BIN" ] && [ -x "$UV_MANAGED_BIN" ]; then
    if probe_uv_capabilities "$UV_MANAGED_BIN"; then
        UV_HANDOFF_DIR=$UV_MANAGED_DIR
    fi
fi

# Check the existing CLI before probing or requiring uv. A ready locked environment
# can run the requested CLI target without Bootstrap needing uv at all.
if [ -d "$CLI_VENV" ]; then
    safe_venv_layout \
        || fail "$EXIT_FAILED" "The existing CLI virtual environment has unsafe or incomplete write directories; it will not be replaced." "既有 CLI venv 的寫入目錄不安全或不完整；不會自動替換。"
    venv_identity "$CLI_PYTHON"
    early_identity_status=$?
    case "$early_identity_status" in
        0)
            cli_runtime_ready "$CLI_PYTHON" "$BOOTSTRAP_TARGET"
            early_ready_status=$?
            case "$early_ready_status" in
                0)
                    validate_repository "$CLI_PYTHON" \
                        || fail "$EXIT_FAILED" "Repository identity or version manifests are invalid or unsafe." "Repository 身分或版本 manifest 無效或不安全。"
                    if [ "$DRY_RUN" -eq 1 ]; then
                        say "CLI is ready; handing off to the read-only $TARGET_NAME dry-run." "CLI 已就緒；交由既有唯讀 $TARGET_NAME dry-run。"
                    fi
                    launch_target
                    ;;
                1) : ;; # Missing CLI package dependencies may be repaired by the locked sync.
                *) fail "$EXIT_FAILED" "The existing CLI environment failed readiness checks; it will not be replaced." "既有 CLI 環境未通過就緒檢查；不會自動替換。" ;;
            esac
            ;;
        1) fail "$EXIT_INCOMPLETE" "The existing CLI interpreter is incompatible; repair it manually. It will not be recreated." "既有 CLI interpreter 不相容；請手動修復，不會自動重建。" ;;
        3) fail "$EXIT_FAILED" "The existing CLI virtual environment points to another Python environment." "既有 CLI 虛擬環境指向其他 Python 環境。" ;;
        *) fail "$EXIT_FAILED" "The existing CLI interpreter could not be inspected." "無法檢查既有 CLI interpreter。" ;;
    esac
fi

UV_BIN=""
UV_STATUS="Missing"
UV_PROBE_ERROR=0
if [ -e "$UV_MANAGED_BIN" ] || [ -L "$UV_MANAGED_BIN" ]; then
    [ ! -L "$UV_MANAGED_BIN" ] && [ -f "$UV_MANAGED_BIN" ] && [ -x "$UV_MANAGED_BIN" ] \
        || fail "$EXIT_FAILED" "The existing managed uv executable is unsafe." "既有管理版 uv executable 不安全。"
    UV_BIN=$UV_MANAGED_BIN
else
    UV_CANDIDATE=$(type -P uv 2>/dev/null || true)
    if [ -n "$UV_CANDIDATE" ]; then
        UV_BIN=$(resolve_file "$UV_CANDIDATE") \
            || fail "$EXIT_FAILED" "The discovered uv executable path is unsafe." "找到的 uv executable 路徑不安全。"
        [ -f "$UV_BIN" ] && [ -x "$UV_BIN" ] \
            || fail "$EXIT_FAILED" "The discovered uv executable is invalid." "找到的 uv executable 無效。"
    fi
fi

if [ -n "$UV_BIN" ]; then
    if probe_uv_capabilities "$UV_BIN"; then
        UV_STATUS="Available"
        UV_IDENTITY=$(file_identity "$UV_BIN") \
            || fail "$EXIT_FAILED" "The selected uv identity cannot be recorded." "無法記錄所選 uv 身分。"
        if [ "$UV_BIN" = "$UV_MANAGED_BIN" ]; then
            UV_HANDOFF_DIR=$UV_MANAGED_DIR
        fi
    else
        UV_STATUS=$UV_PROBE_KIND
        UV_PROBE_ERROR=1
    fi
fi
if [ "$UV_PROBE_ERROR" -ne 0 ]; then
    if [ "$UV_STATUS" = "Incompatible" ]; then
        fail "$EXIT_INCOMPLETE" "The discovered uv lacks required locked-sync or Python-management options; no fallback was attempted." "找到的 uv 缺少必要鎖定同步或 Python 管理選項；未改用其他安裝方式。"
    fi
    fail "$EXIT_FAILED" "uv was found but could not be executed or verified; no installation fallback was attempted." "已找到 uv，但無法執行或驗證；未改用其他安裝方式。"
fi

PYTHON_STATUS="Missing"
PYTHON_PATH=""
PYTHON_PROBE_ERROR=0
CLI_VENV_STATUS="Missing"
CLI_READY=0

if [ -d "$CLI_VENV" ]; then
    venv_identity "$CLI_PYTHON"
    identity_status=$?
    case "$identity_status" in
        0)
            PYTHON_PATH=$CLI_PYTHON
            PYTHON_STATUS="Available"
            cli_runtime_ready "$CLI_PYTHON" "$BOOTSTRAP_TARGET"
            ready_status=$?
            case "$ready_status" in
                0)
                    CLI_READY=1
                    CLI_VENV_STATUS="Available"
                    ;;
                1)
                    CLI_VENV_STATUS="Incomplete"
                    ;;
                *)
                    fail "$EXIT_FAILED" "The CLI virtual environment failed readiness checks; it will not be replaced." "CLI 虛擬環境未通過就緒檢查；不會自動替換。"
                    ;;
            esac
            ;;
        1) fail "$EXIT_INCOMPLETE" "The existing CLI interpreter is incompatible; install or repair it manually. It will not be recreated." "既有 CLI interpreter 不相容；請手動修復，不會自動重建。" ;;
        3) fail "$EXIT_FAILED" "The existing CLI virtual environment points to another Python environment." "既有 CLI 虛擬環境指向其他 Python 環境。" ;;
        *) fail "$EXIT_FAILED" "The existing CLI interpreter could not be inspected." "無法檢查既有 CLI interpreter。" ;;
    esac
else
    PYTHON_CANDIDATES=()
    for name in python3.13 python3; do
        candidate=$(type -P "$name" 2>/dev/null || true)
        if [ -n "$candidate" ]; then
            duplicate=0
            for existing in "${PYTHON_CANDIDATES[@]}"; do
                [ "$existing" = "$candidate" ] && duplicate=1
            done
            [ "$duplicate" -eq 1 ] || PYTHON_CANDIDATES+=("$candidate")
        fi
    done
    for candidate in "${PYTHON_CANDIDATES[@]}"; do
        resolved=$(resolve_file "$candidate") || {
            PYTHON_PROBE_ERROR=1
            continue
        }
        case "$resolved" in
            "$ROOT/apps/api/.venv"/*) continue ;;
        esac
        apple_python_probe_state "$candidate" "$resolved"
        apple_shim_status=$?
        case "$apple_shim_status" in
            1)
                # A working xcode-select confirmed that Apple's Python shim is
                # unavailable until developer tools are installed. Do not run it.
                PYTHON_STATUS="Missing"
                continue
                ;;
            2)
                PYTHON_PROBE_ERROR=1
                continue
                ;;
        esac
        # Probe through the selected path so a venv's pyvenv.cfg identity is
        # preserved even when its Python binary is a normal symlink.
        python_version_ok "$candidate"
        version_status=$?
        if [ "$version_status" -eq 0 ]; then
            if [ "$APPLE_PYTHON_SHIM_CONFIRMED" -eq 1 ]; then
                [ -n "$PYTHON_VERIFIED_EXECUTABLE" ] \
                    || fail "$EXIT_FAILED" "The Apple Python runtime target could not be verified." "無法驗證 Apple Python runtime 目標。"
                PYTHON_PATH=$PYTHON_VERIFIED_EXECUTABLE
            else
                PYTHON_PATH=$candidate
            fi
            PYTHON_STATUS="Available"
            break
        elif [ "$version_status" -eq 1 ]; then
            PYTHON_STATUS="Incompatible"
        elif [ "$version_status" -eq 3 ]; then
            # A valid venv is not a base runtime. In particular, never use the
            # product API environment as the source for the CLI venv.
            PYTHON_STATUS="Incompatible"
        else
            PYTHON_PROBE_ERROR=1
        fi
    done

    if [ -z "$PYTHON_PATH" ] && [ "$PYTHON_PROBE_ERROR" -eq 0 ] && [ "$UV_STATUS" = "Available" ]; then
        safe_directory_or_missing "$PYTHON_INSTALL_DIR" \
            || fail "$EXIT_FAILED" "The managed Python directory is unsafe." "管理版 Python 目錄不安全。"
        if [ -d "$PYTHON_INSTALL_DIR" ]; then
            safe_directory_or_missing "$PYTHON_INSTALL_DIR/bin" \
                || fail "$EXIT_FAILED" "The managed Python bin directory is unsafe." "管理版 Python bin 目錄不安全。"
        fi
        MANAGED_PYTHON_OUTPUT=$(run_bounded 20 /usr/bin/env -i \
            PATH="$SAFE_PATH" HOME="$HOME" UV_NO_CACHE=1 UV_NO_ENV_FILE=1 \
            UV_PYTHON_INSTALL_DIR="$PYTHON_INSTALL_DIR" UV_PYTHON_DOWNLOADS=never \
            "$UV_BIN" python find --managed-python --no-project 3.13 --no-python-downloads --no-config 2>&1)
        managed_find_status=$?
        if [ "$managed_find_status" -eq 0 ]; then
            managed_candidate=$(printf '%s\n' "$MANAGED_PYTHON_OUTPUT" | /usr/bin/tail -n 1)
            managed_resolved=$(resolve_file "$managed_candidate") || fail "$EXIT_FAILED" "The managed Python path is unsafe." "管理版 Python 路徑不安全。"
            case "$managed_resolved" in
                "$PYTHON_INSTALL_DIR"/*) ;;
                *) fail "$EXIT_FAILED" "uv selected Python outside the authorized managed directory." "uv 選到授權管理目錄以外的 Python。" ;;
            esac
            python_version_ok "$managed_resolved"
            managed_version_status=$?
            [ "$managed_version_status" -eq 0 ] || fail "$EXIT_FAILED" "The managed Python executable failed version verification." "管理版 Python executable 未通過版本驗證。"
            case "$PYTHON_PREFIX" in
                "$PYTHON_INSTALL_DIR"/*) ;;
                *) fail "$EXIT_FAILED" "The managed Python prefix is outside the authorized directory." "管理版 Python prefix 位於授權目錄之外。" ;;
            esac
            PYTHON_PATH=$managed_resolved
            PYTHON_STATUS="Available"
        elif [[ "$MANAGED_PYTHON_OUTPUT" == *"No interpreter found for Python"* ]]; then
            : # Explicitly confirmed absent from this managed directory.
        else
            fail "$EXIT_FAILED" "uv could not determine managed Python availability." "uv 無法確認管理版 Python 狀態。"
        fi
    fi
    if [ -z "$PYTHON_PATH" ] && [ "$PYTHON_PROBE_ERROR" -ne 0 ]; then
        fail "$EXIT_FAILED" "A discovered Python executable could not be verified; it will not be treated as missing." "找到 Python executable 但無法驗證；不會將其視為缺少。"
    fi
    if [ -z "$PYTHON_PATH" ] && [ "$PYTHON_STATUS" != "Incompatible" ]; then
        PYTHON_STATUS="Missing"
    fi
fi

PYTHON_IDENTITY=""
if [ -n "$PYTHON_PATH" ] && [ "$PYTHON_PATH" != "$CLI_PYTHON" ]; then
    PYTHON_IDENTITY=$(capture_python_identity "$PYTHON_PATH") \
        || fail "$EXIT_FAILED" "The selected Python identity cannot be recorded." "無法記錄所選 Python 身分。"
fi

manifest_bytes_snapshot() {
    for manifest in "$ROOT/package.json" "$ROOT/apps/api/pyproject.toml" \
        "$ROOT/tools/setup_cli/pyproject.toml" "$ROOT/tools/setup_cli/uv.lock"; do
        safe_regular_file "$manifest" || return 1
        hash_line=$(sha256_file "$manifest") || return 1
        printf '%s\n' "${hash_line%% *}"
    done
    if [ -f "$ROOT/.nvmrc" ]; then
        safe_regular_file "$ROOT/.nvmrc" || return 1
        hash_line=$(sha256_file "$ROOT/.nvmrc") || return 1
        printf '%s\n' "${hash_line%% *}"
    else
        printf '%s\n' absent
    fi
}
MANIFEST_SNAPSHOT=$(manifest_bytes_snapshot) \
    || fail "$EXIT_FAILED" "Repository manifests cannot be safely inspected." "無法安全檢查 Repository manifests。"
REPOSITORY_SNAPSHOT=""
if [ -n "$PYTHON_PATH" ]; then
    validate_repository "$PYTHON_PATH" \
        || fail "$EXIT_FAILED" "Repository identity or version manifests are invalid or unsafe." "Repository 身分或版本 manifest 無效或不安全。"
fi
INITIAL_REPOSITORY_SNAPSHOT=$REPOSITORY_SNAPSHOT

recheck_authorized_inputs() {
    for directory in "$ROOT/apps" "$ROOT/apps/api" "$ROOT/apps/widget" \
        "$ROOT/tools" "$ROOT/tools/setup_cli" "$TARGET_PACKAGE_DIR" "$ROOT/.setup" \
        "$ROOT/.setup/bootstrap-uv" "$ROOT/.setup/python" "$CLI_VENV"; do
        safe_directory_or_missing "$directory" || return 1
    done
    [ -d "$TARGET_PACKAGE_DIR" ] && [ ! -L "$TARGET_PACKAGE_DIR" ] \
        && safe_regular_file "$TARGET_SOURCE" || return 1
    current_manifests=$(manifest_bytes_snapshot) || return 1
    [ "$current_manifests" = "$MANIFEST_SNAPSHOT" ] || return 1
    if [ "${1:-1}" -eq 1 ]; then
        current_venv_snapshot=$(cli_venv_snapshot) || return 1
        [ "$current_venv_snapshot" = "$INITIAL_CLI_VENV_SNAPSHOT" ] || return 1
    fi
    if [ "${2:-1}" -eq 1 ]; then
        current_managed_python_snapshot=$(managed_python_dir_snapshot) || return 1
        [ "$current_managed_python_snapshot" = "$EXPECTED_MANAGED_PYTHON_SNAPSHOT" ] || return 1
    fi
    if [ -n "$INITIAL_REPOSITORY_SNAPSHOT" ]; then
        validate_repository "$PYTHON_PATH" || return 1
        [ "$REPOSITORY_SNAPSHOT" = "$INITIAL_REPOSITORY_SNAPSHOT" ] || return 1
    fi
    return 0
}

SYNC_REQUIRED=0
if [ "$CLI_READY" -ne 1 ]; then
    SYNC_REQUIRED=1
fi

print_plan() {
    say "Bootstrap preflight ($PLATFORM_LABEL_EN)" "Bootstrap 預檢（${PLATFORM_LABEL_ZH}）"
    if [ -n "$REPOSITORY_SNAPSHOT" ]; then
        say "Repository: Validated" "Repository：已驗證"
    else
        say "Repository: Structure checked; full manifest validation pending Python availability" \
            "Repository：目錄結構已檢查；完整 manifest 驗證待 Python 可用後進行"
    fi
    say "uv: $UV_STATUS" "uv：$UV_STATUS"
    say "CLI Python (>=3.13): $PYTHON_STATUS" "CLI Python（>=3.13）：$PYTHON_STATUS"
    if [ "$CLI_READY" -eq 1 ]; then
        say "CLI environment and entry points: Available" "CLI 環境與入口：可用"
    elif [ "$SYNC_REQUIRED" -eq 1 ]; then
        say "CLI environment and locked dependencies: Require preparation" "CLI 環境與鎖定依賴：需要準備"
    fi
    if [ "$UV_STATUS" = "Missing" ]; then
        if [ "$PLATFORM_FAMILY" = "linux" ]; then
            say "  Prepare uv $UV_BOOTSTRAP_VERSION from the fixed Astral Linux x86_64 release; verify SHA-256; store under .setup/bootstrap-uv/." \
                "  從固定的 Astral Linux x86_64 發行版準備 uv ${UV_BOOTSTRAP_VERSION}、驗證 SHA-256，存於 .setup/bootstrap-uv/。"
        else
            say "  Prepare uv $UV_BOOTSTRAP_VERSION from the fixed Astral Apple Silicon release; verify SHA-256; store under .setup/bootstrap-uv/." \
                "  從固定的 Astral Apple Silicon 發行版準備 uv ${UV_BOOTSTRAP_VERSION}、驗證 SHA-256，存於 .setup/bootstrap-uv/。"
        fi
    fi
    if [ -z "$PYTHON_PATH" ]; then
        say "  Download CPython 3.13 with uv into .setup/python/ (separate from apps/api/.venv)." \
            "  使用 uv 下載 CPython 3.13 至 .setup/python/（與 apps/api/.venv 分離）。"
    fi
    if [ "$SYNC_REQUIRED" -eq 1 ]; then
        say "  Run uv sync --project tools/setup_cli --locked into tools/setup_cli/.venv." \
            "  執行 uv sync --project tools/setup_cli --locked，目標為 tools/setup_cli/.venv。"
    fi
    if [ "$PLATFORM_FAMILY" = "linux" ]; then
        say "System packages and system Python are not modified by Bootstrap; no sudo is used." \
            "Bootstrap 不會修改系統套件或系統 Python，也不會使用 sudo。"
    else
        say "Homebrew is not required by Bootstrap and will not be installed." "Bootstrap 不需要 Homebrew，也不會安裝 Homebrew。"
    fi
}

if [ "$CLI_READY" -eq 1 ]; then
    if [ "$DRY_RUN" -eq 1 ]; then
        print_plan
        say "CLI is ready; handing off to the read-only $TARGET_NAME dry-run." "CLI 已就緒；交由既有唯讀 $TARGET_NAME dry-run。"
    fi
    launch_target
fi

print_plan
if [ "$DRY_RUN" -eq 1 ]; then
    fail "$EXIT_INCOMPLETE" "Dry-run only: Bootstrap is incomplete; no files, tools, or environments were changed." "唯讀預演：Bootstrap 尚未就緒；未變更檔案、工具或環境。"
fi

if [ ! -t 0 ] || [ ! -t 1 ]; then
    fail "$EXIT_INCOMPLETE" "Bootstrap requires an interactive terminal for authorization; no changes were made." "Bootstrap 授權需要互動終端；未執行任何變更。"
fi

confirm() {
    prompt_en=$1
    prompt_zh=$2
    if [ "$LANGUAGE" = "zh-TW" ]; then
        printf '%s [y/N]: ' "$prompt_zh"
    else
        printf '%s [y/N]: ' "$prompt_en"
    fi
    while :; do
        # Bash 3.2 reports an empty `read -t` timeout and EOF with the same
        # status (1). Measure the wait around the builtin: an EOF is reported
        # immediately, while the configured timeout takes about one second.
        # Keep `read` in this shell so its existing INT/TERM traps stay active.
        prompt_read_started=$(/usr/bin/perl -MTime::HiRes=clock_gettime,CLOCK_MONOTONIC \
            -e 'printf "%.6f", clock_gettime(CLOCK_MONOTONIC)') \
            || return 2
        answer=""
        IFS= read -r -t 1 answer
        read_status=$?
        [ "$read_status" -eq 0 ] && break
        if [ "$read_status" -eq 1 ]; then
            # Partial input followed by EOF is incomplete authorization too.
            [ -z "$answer" ] || return 2
            if /usr/bin/perl -MTime::HiRes=clock_gettime,CLOCK_MONOTONIC -e \
                'exit((clock_gettime(CLOCK_MONOTONIC) - $ARGV[0] < 0.5) ? 0 : 1)' \
                "$prompt_read_started"; then
                return 2
            fi
            # A full timeout is only a poll. Keep waiting; canonical terminal
            # input remains buffered until the user completes the line.
            continue
        fi
        # Bash uses a status above 128 for a signal-interrupted timed read.
        # Allow the installed shell trap to preserve 130/143 and clean up.
        [ "$read_status" -gt 128 ] && continue
        return 2
    done
    case "$answer" in
        y|Y|yes|YES|Yes) return 0 ;;
        *) return 1 ;;
    esac
}

confirm "Approve this Bootstrap plan?" "是否授權這份 Bootstrap 計畫？"
confirm_status=$?
[ "$confirm_status" -eq 0 ] || {
    [ "$confirm_status" -eq 2 ] && exit "$EXIT_CANCELLED"
    fail "$EXIT_CANCELLED" "Bootstrap plan was declined; no changes were made." "Bootstrap 計畫遭拒；未執行任何變更。"
}
if [ "$UV_STATUS" = "Missing" ]; then
    confirm "Download the verified uv $UV_BOOTSTRAP_VERSION binary from Astral and place it in this repository's .setup directory?" \
        "是否從 Astral 下載已驗證的 uv ${UV_BOOTSTRAP_VERSION}，並放入 Repository 的 .setup 目錄？"
    confirm_status=$?
    [ "$confirm_status" -eq 0 ] || {
        [ "$confirm_status" -eq 2 ] && exit "$EXIT_CANCELLED"
        fail "$EXIT_CANCELLED" "Required uv preparation was declined; no changes were made." "必要的 uv 準備遭拒；未執行任何變更。"
    }
fi
if [ -z "$PYTHON_PATH" ]; then
    confirm "Download CPython 3.13 with the verified uv executable into .setup/python/?" \
        "是否使用已驗證的 uv 將 CPython 3.13 下載至 .setup/python/？"
    confirm_status=$?
    [ "$confirm_status" -eq 0 ] || {
        [ "$confirm_status" -eq 2 ] && exit "$EXIT_CANCELLED"
        fail "$EXIT_CANCELLED" "Required Python preparation was declined; no changes were made." "必要的 Python 準備遭拒；未執行任何變更。"
    }
fi
if [ "$SYNC_REQUIRED" -eq 1 ]; then
    confirm "Synchronize the locked CLI dependencies into tools/setup_cli/.venv? This may download packages and reconcile this dedicated CLI environment." \
        "是否將鎖定依賴同步至 tools/setup_cli/.venv？這會下載套件並調整專用 CLI 環境。"
    confirm_status=$?
    [ "$confirm_status" -eq 0 ] || {
        [ "$confirm_status" -eq 2 ] && exit "$EXIT_CANCELLED"
        fail "$EXIT_CANCELLED" "Required CLI synchronization was declined; no changes were made." "必要的 CLI 同步遭拒；未執行任何變更。"
    }
fi

recheck_authorized_inputs \
    || fail "$EXIT_INCOMPLETE" "Repository manifests or paths changed during authorization; inspect and authorize a fresh run." "授權期間 Repository manifest 或路徑已變更；請重新檢查並授權。"

# Revalidate repository identity and locked inputs immediately before mutation.
safe_regular_file "$LOCKFILE" || fail "$EXIT_FAILED" "The CLI lockfile changed type after preflight." "CLI lockfile 在預檢後改變檔案類型。"
LOCK_NOW=$(sha256_file "$LOCKFILE") || fail "$EXIT_FAILED" "The CLI lockfile cannot be rechecked." "無法重新檢查 CLI lockfile。"
LOCK_NOW=${LOCK_NOW%% *}
[ "$LOCK_NOW" = "$LOCK_SNAPSHOT" ] || fail "$EXIT_INCOMPLETE" "The CLI lockfile changed after preflight; inspect and authorize a fresh run." "CLI lockfile 在預檢後已變更；請重新檢查並授權。"

if [ "$UV_STATUS" = "Missing" ]; then
    safe_directory_or_missing "$ROOT/.setup" || fail "$EXIT_FAILED" "Repository .setup path became unsafe." "Repository 的 .setup 路徑變得不安全。"
    safe_directory_or_missing "$ROOT/.setup/bootstrap-uv" || fail "$EXIT_FAILED" "The uv destination became unsafe." "uv 目的地變得不安全。"
    [ ! -e "$UV_MANAGED_DIR" ] && [ ! -L "$UV_MANAGED_DIR" ] \
        || fail "$EXIT_INCOMPLETE" "The uv destination appeared after preflight; nothing was overwritten." "uv 目的地在預檢後出現；未覆寫任何內容。"
    [ -x /usr/bin/curl ] && sha256_tool_available && [ -x /usr/bin/tar ] && [ -x /usr/bin/stat ] \
        || fail "$EXIT_INCOMPLETE" "Secure uv download prerequisites are unavailable; install uv manually from the official Astral release." "安全下載 uv 所需工具不可用；請從 Astral 官方發行版手動準備 uv。"
    if [ -n "$PYTHON_PATH" ]; then
        assert_selected_python "$PYTHON_PATH" \
            || fail "$EXIT_INCOMPLETE" "The selected Python changed during authorization; no uv install was started." "授權期間所選 Python 已變更；未開始安裝 uv。"
    fi
    MUTATION_STARTED=1
    if [ ! -e "$ROOT/.setup" ]; then
        /bin/mkdir "$ROOT/.setup" \
            || fail "$EXIT_FAILED" "Cannot prepare the repository-local setup directory." "無法準備 Repository 本機 setup 目錄。"
        SETUP_DIR_CREATED=1
        SETUP_DIR_ID=$(directory_identity "$ROOT/.setup") \
            || fail "$EXIT_FAILED" "Cannot verify the newly created setup directory." "無法驗證新建的 setup 目錄。"
        /bin/chmod 700 "$ROOT/.setup" \
            || fail "$EXIT_FAILED" "Cannot secure the repository-local setup directory." "無法保護 Repository 本機 setup 目錄。"
    fi
    [ ! -L "$ROOT/.setup" ] && [ -d "$ROOT/.setup" ] \
        || fail "$EXIT_FAILED" "Repository .setup path is unsafe." "Repository 的 .setup 路徑不安全。"
    TMP_DIR=$(/usr/bin/mktemp -d "$ROOT/.setup/.bootstrap-uv-download.XXXXXX") \
        || fail "$EXIT_FAILED" "Cannot create a private uv download directory." "無法建立私有 uv 下載目錄。"
    TMP_DIR_ID=$(directory_identity "$TMP_DIR") \
        || fail "$EXIT_FAILED" "The temporary download directory identity cannot be verified." "無法驗證暫存下載目錄身分。"
    /bin/chmod 700 "$TMP_DIR" || fail "$EXIT_FAILED" "Cannot secure the temporary download directory." "無法保護暫存下載目錄。"
    UV_URL="https://github.com/astral-sh/uv/releases/download/$UV_BOOTSTRAP_VERSION/$UV_ARCHIVE_NAME"
    # -q must be the first curl option so no user curlrc can alter TLS, proxy,
    # redirect, output, or retry behavior. The checksum remains authoritative.
    run_interruptible /usr/bin/curl -q --fail --location --proto '=https' --proto-redir '=https' --tlsv1.2 \
        --connect-timeout 15 --max-time 1800 --speed-limit 1024 --speed-time 60 \
        --max-filesize 104857600 \
        --output "$TMP_DIR/$UV_ARCHIVE_NAME" "$UV_URL"
    download_status=$?
    exit_if_interrupted "$download_status"
    [ "$download_status" -ne 28 ] \
        || fail "$EXIT_FAILED" "The uv release download timed out. Check the network connection and rerun Bootstrap; no automatic retry was attempted." "uv 發行版下載逾時。請檢查網路連線後重新執行 Bootstrap；未自動重試。"
    [ "$download_status" -eq 0 ] \
        || fail "$EXIT_FAILED" "The verified uv release could not be downloaded." "無法下載指定 uv 發行版。"
    recheck_authorized_inputs \
        || fail "$EXIT_INCOMPLETE" "Repository paths or manifests changed during download; no later preparation was started." "下載期間 Repository 路徑或 manifest 已變更；未繼續後續準備。"
    safe_regular_file "$TMP_DIR/$UV_ARCHIVE_NAME" \
        || fail "$EXIT_FAILED" "The downloaded uv archive is not a regular file." "下載的 uv 壓縮檔不是一般檔案。"
    archive_links=$(stat_link_count "$TMP_DIR/$UV_ARCHIVE_NAME") \
        || fail "$EXIT_FAILED" "The downloaded uv archive identity cannot be checked." "無法檢查下載 uv 壓縮檔身分。"
    [ "$archive_links" = "1" ] \
        || fail "$EXIT_FAILED" "The downloaded uv archive has an unsafe hard-link identity." "下載的 uv 壓縮檔 hard link 身分不安全。"
    actual_sha=$(sha256_file "$TMP_DIR/$UV_ARCHIVE_NAME") \
        || fail "$EXIT_FAILED" "The uv archive checksum could not be verified." "無法驗證 uv 壓縮檔 checksum。"
    actual_sha=${actual_sha%% *}
    [ "$actual_sha" = "$UV_BOOTSTRAP_SHA256" ] \
        || fail "$EXIT_FAILED" "The uv archive checksum did not match; it was not installed." "uv 壓縮檔 checksum 不符；未安裝。"
    /usr/bin/env -i PATH=/usr/bin:/bin /usr/bin/tar -tvzf "$TMP_DIR/$UV_ARCHIVE_NAME" > "$TMP_DIR/archive.details" 2>/dev/null \
        || fail "$EXIT_FAILED" "The verified uv archive could not be inspected." "無法檢查已驗證的 uv 壓縮檔。"
    archive_uv_count=0
    archive_uvx_count=0
    archive_root_count=0
    while IFS= read -r detail; do
        [ -n "$detail" ] || fail "$EXIT_FAILED" "The uv archive metadata is invalid." "uv 壓縮檔 metadata 無效。"
        member_type=${detail:0:1}
        member=${detail##* }
        case "$member" in
            "$UV_ARCHIVE_PREFIX"/)
                [ "$member_type" = "d" ] \
                    || fail "$EXIT_FAILED" "The uv archive root is not a directory." "uv 壓縮檔根路徑不是目錄。"
                archive_root_count=$((archive_root_count + 1))
                ;;
            "$UV_ARCHIVE_PREFIX"/uv)
                [ "$member_type" = "-" ] \
                    || fail "$EXIT_FAILED" "The uv archive executable is not a regular file." "uv 壓縮檔 executable 不是一般檔案。"
                case "$detail" in *x*) ;; *) fail "$EXIT_FAILED" "The uv archive executable is not marked executable." "uv 壓縮檔 executable 未標記為可執行。" ;; esac
                archive_uv_count=$((archive_uv_count + 1))
                ;;
            "$UV_ARCHIVE_PREFIX"/uvx)
                [ "$member_type" = "-" ] \
                    || fail "$EXIT_FAILED" "The uv archive contains an unsafe uvx entry." "uv 壓縮檔含有不安全的 uvx 項目。"
                archive_uvx_count=$((archive_uvx_count + 1))
                ;;
            *) fail "$EXIT_FAILED" "The uv archive contains an unexpected path; it was not extracted." "uv 壓縮檔包含非預期路徑；未解壓。" ;;
        esac
        [ "$archive_uv_count" -le 1 ] && [ "$archive_uvx_count" -le 1 ] && [ "$archive_root_count" -le 1 ] \
            || fail "$EXIT_FAILED" "The uv archive contains duplicate members." "uv 壓縮檔含有重複項目。"
    done < "$TMP_DIR/archive.details"
    [ "$archive_uv_count" -eq 1 ] \
        || fail "$EXIT_FAILED" "The expected uv executable is missing from the archive." "壓縮檔缺少預期的 uv executable。"
    /bin/mkdir "$TMP_DIR/extracted" || fail "$EXIT_FAILED" "Cannot prepare the uv extraction directory." "無法準備 uv 解壓目錄。"
    /usr/bin/env -i PATH=/usr/bin:/bin /usr/bin/tar -xzf "$TMP_DIR/$UV_ARCHIVE_NAME" -C "$TMP_DIR/extracted" -o "$UV_ARCHIVE_MEMBER" \
        || fail "$EXIT_FAILED" "The uv archive could not be extracted safely." "無法安全解壓 uv 壓縮檔。"
    [ ! -L "$TMP_DIR/extracted/$UV_ARCHIVE_MEMBER" ] && [ -f "$TMP_DIR/extracted/$UV_ARCHIVE_MEMBER" ] \
        || fail "$EXIT_FAILED" "The expected uv executable is missing from the archive." "壓縮檔缺少預期的 uv executable。"
    extracted_links=$(stat_link_count "$TMP_DIR/extracted/$UV_ARCHIVE_MEMBER") \
        || fail "$EXIT_FAILED" "The extracted uv executable identity cannot be checked." "無法檢查解壓後 uv executable 身分。"
    [ "$extracted_links" = "1" ] \
        || fail "$EXIT_FAILED" "The extracted uv executable is an unsafe hard link." "解壓後 uv executable 是不安全的 hard link。"
    /bin/chmod 755 "$TMP_DIR/extracted/$UV_ARCHIVE_MEMBER" \
        || fail "$EXIT_FAILED" "Cannot set safe permissions on uv." "無法設定 uv 安全權限。"
    STAGED_UV="$TMP_DIR/extracted/$UV_ARCHIVE_MEMBER"
    probe_uv_capabilities "$STAGED_UV" \
        || fail "$EXIT_FAILED" "The downloaded uv did not pass its isolated version and capability checks." "下載的 uv 未通過隔離版本與功能檢查。"
    uv_version_matches_pin "$STAGED_UV" \
        || fail "$EXIT_FAILED" "The staged uv version did not match the pinned release." "暫存 uv 版本與固定發行版不符。"
    safe_directory_or_missing "$UV_MANAGED_DIR" \
        || fail "$EXIT_FAILED" "The uv destination became unsafe before publication." "發布前 uv 目的地變得不安全。"
    [ ! -e "$UV_MANAGED_DIR" ] && [ ! -L "$UV_MANAGED_DIR" ] \
        || fail "$EXIT_INCOMPLETE" "The uv destination appeared during verification; nothing was overwritten." "驗證期間 uv 目的地出現；未覆寫任何內容。"
    /bin/mkdir "$UV_MANAGED_DIR" \
        || fail "$EXIT_INCOMPLETE" "The uv destination appeared during installation; nothing was overwritten." "安裝期間 uv 目的地出現；未覆寫任何內容。"
    UV_DEST_CREATED=1
    UV_MANAGED_DIR_ID=$(directory_identity "$UV_MANAGED_DIR") \
        || fail "$EXIT_FAILED" "The new uv destination identity cannot be verified." "無法驗證新建 uv 目的地身分。"
    /bin/ln "$TMP_DIR/extracted/$UV_ARCHIVE_MEMBER" "$UV_MANAGED_BIN" \
        || fail "$EXIT_FAILED" "Cannot install the verified uv binary without overwriting an existing file." "無法在不覆寫現有檔案的情況下安裝已驗證 uv。"
    UV_CREATED_IDENTITY=$(file_identity "$UV_MANAGED_BIN") \
        || fail "$EXIT_FAILED" "The published uv identity cannot be verified." "無法驗證已發布 uv 身分。"
    probe_uv_capabilities "$UV_MANAGED_BIN" \
        || fail "$EXIT_FAILED" "The published uv failed its capability check." "已發布 uv 未通過功能檢查。"
    uv_version_matches_pin "$UV_MANAGED_BIN" \
        || fail "$EXIT_FAILED" "The published uv version did not match the verified release." "已發布 uv 版本與驗證發行版不符。"
    UV_PUBLISHED=1
    UV_BIN=$UV_MANAGED_BIN
    UV_STATUS="Available"
    UV_IDENTITY=$UV_CREATED_IDENTITY
    UV_HANDOFF_DIR=$UV_MANAGED_DIR
fi

if [ -z "$PYTHON_PATH" ]; then
    safe_directory_or_missing "$ROOT/.setup" || fail "$EXIT_FAILED" "Repository .setup path became unsafe." "Repository 的 .setup 路徑變得不安全。"
    safe_directory_or_missing "$PYTHON_INSTALL_DIR" || fail "$EXIT_FAILED" "The managed Python destination became unsafe." "管理版 Python 目的地變得不安全。"
    current_managed_python_snapshot=$(managed_python_dir_snapshot) \
        || fail "$EXIT_FAILED" "The managed Python directory became unsafe before installation." "安裝前管理版 Python 目錄變得不安全。"
    [ "$current_managed_python_snapshot" = "$INITIAL_MANAGED_PYTHON_SNAPSHOT" ] \
        || fail "$EXIT_INCOMPLETE" "The Python destination changed after authorization; review a fresh Bootstrap plan." "Python 目的地在授權後變更；請重新檢查 Bootstrap 計畫。"
    if [ -d "$PYTHON_INSTALL_DIR" ]; then
        safe_directory_or_missing "$PYTHON_INSTALL_DIR/bin" \
            || fail "$EXIT_FAILED" "The managed Python bin directory is unsafe." "管理版 Python bin 目錄不安全。"
    fi
    assert_selected_uv \
        || fail "$EXIT_INCOMPLETE" "The authorized uv executable changed before Python preparation." "Python 準備前已授權 uv executable 發生變更。"
    recheck_authorized_inputs \
        || fail "$EXIT_INCOMPLETE" "Repository paths or manifests changed before Python preparation." "Python 準備前 Repository 路徑或 manifest 已變更。"
    MUTATION_STARTED=1
    run_interruptible /usr/bin/env -i PATH="$SAFE_PATH" HOME="$HOME" UV_NO_CACHE=1 UV_NO_ENV_FILE=1 \
        UV_PYTHON_INSTALL_DIR="$PYTHON_INSTALL_DIR" \
        UV_PYTHON_BIN_DIR="$PYTHON_INSTALL_DIR/bin" UV_PYTHON_INSTALL_BIN=1 \
        UV_PYTHON_DOWNLOADS=automatic \
        "$UV_BIN" python install 3.13 --no-config
    python_install_status=$?
    exit_if_interrupted "$python_install_status"
    [ "$python_install_status" -eq 0 ] \
        || fail "$EXIT_FAILED" "uv could not prepare CPython 3.13. Existing files were left in place." "uv 無法準備 CPython 3.13；既有檔案已保留。"
    managed_output=$(/usr/bin/env -i PATH="$SAFE_PATH" HOME="$HOME" UV_NO_CACHE=1 UV_NO_ENV_FILE=1 \
        UV_PYTHON_INSTALL_DIR="$PYTHON_INSTALL_DIR" UV_PYTHON_DOWNLOADS=never \
        "$UV_BIN" python find --managed-python --no-project 3.13 --no-python-downloads --no-config 2>/dev/null) \
        || fail "$EXIT_FAILED" "The downloaded Python could not be rediscovered." "無法重新找到下載的 Python。"
    managed_candidate=$(printf '%s\n' "$managed_output" | /usr/bin/tail -n 1)
    PYTHON_PATH=$(resolve_file "$managed_candidate") \
        || fail "$EXIT_FAILED" "The downloaded Python path is unsafe." "下載的 Python 路徑不安全。"
    case "$PYTHON_PATH" in
        "$PYTHON_INSTALL_DIR"/*) ;;
        *) fail "$EXIT_FAILED" "uv selected Python outside the authorized storage directory." "uv 選到授權儲存目錄以外的 Python。" ;;
    esac
    python_version_ok "$PYTHON_PATH"
    [ "$?" -eq 0 ] || fail "$EXIT_FAILED" "The downloaded Python did not pass its version check." "下載的 Python 未通過版本檢查。"
    case "$PYTHON_PREFIX" in
        "$PYTHON_INSTALL_DIR"/*) ;;
        *) fail "$EXIT_FAILED" "The downloaded Python prefix is outside the authorized directory." "下載的 Python prefix 位於授權目錄之外。" ;;
    esac
    safe_directory_or_missing "$PYTHON_INSTALL_DIR/bin" \
        || fail "$EXIT_FAILED" "The downloaded Python bin path is unsafe." "下載的 Python bin 路徑不安全。"
    PYTHON_IDENTITY=$(capture_python_identity "$PYTHON_PATH") \
        || fail "$EXIT_FAILED" "The downloaded Python identity cannot be recorded." "無法記錄下載 Python 身分。"
    EXPECTED_MANAGED_PYTHON_SNAPSHOT=$(managed_python_dir_snapshot) \
        || fail "$EXIT_FAILED" "The prepared Python directory identity is unsafe." "準備後的 Python 目錄身分不安全。"
fi

if [ "$PYTHON_PATH" != "$CLI_PYTHON" ]; then
    assert_selected_python "$PYTHON_PATH" \
        || fail "$EXIT_INCOMPLETE" "The selected Python changed before CLI synchronization." "CLI 同步前所選 Python 已變更。"
fi

validate_repository "$PYTHON_PATH" \
    || fail "$EXIT_FAILED" "Repository identity or version manifests are invalid or unsafe." "Repository 身分或版本 manifest 無效或不安全。"
[ "$(manifest_bytes_snapshot)" = "$MANIFEST_SNAPSHOT" ] \
    || fail "$EXIT_INCOMPLETE" "Repository manifests changed while preparing Python; inspect and authorize a fresh run." "準備 Python 期間 Repository manifest 已變更；請重新檢查並授權。"

if [ "$SYNC_REQUIRED" -eq 1 ]; then
    safe_directory_or_missing "$CLI_VENV" || fail "$EXIT_FAILED" "The CLI virtual environment path became unsafe." "CLI 虛擬環境路徑變得不安全。"
    if [ -d "$CLI_VENV" ]; then
        safe_venv_layout \
            || fail "$EXIT_INCOMPLETE" "The existing CLI environment has unsafe write paths; no sync was started." "既有 CLI 環境寫入路徑不安全；未開始同步。"
        venv_identity "$CLI_PYTHON"
        [ "$?" -eq 0 ] || fail "$EXIT_INCOMPLETE" "The existing CLI virtual environment changed after preflight; it was not replaced." "既有 CLI 虛擬環境在預檢後改變；未替換。"
        PYTHON_FOR_SYNC=$CLI_PYTHON
    else
        [ "$CLI_VENV_EXISTED" -eq 0 ] \
            || fail "$EXIT_INCOMPLETE" "The previously existing CLI environment disappeared; no sync was started." "原有 CLI 環境已消失；未開始同步。"
        [ ! -e "$CLI_VENV" ] && [ ! -L "$CLI_VENV" ] \
            || fail "$EXIT_INCOMPLETE" "A CLI environment appeared after authorization; no sync was started." "授權後出現 CLI 環境；未開始同步。"
        PYTHON_FOR_SYNC=$PYTHON_PATH
    fi
    assert_selected_uv \
        || fail "$EXIT_INCOMPLETE" "The authorized uv executable changed before CLI synchronization." "CLI 同步前已授權 uv executable 發生變更。"
    assert_selected_python "$PYTHON_FOR_SYNC" \
        || fail "$EXIT_INCOMPLETE" "The authorized Python executable changed before CLI synchronization." "CLI 同步前已授權 Python executable 發生變更。"
    LOCK_NOW=$(sha256_file "$LOCKFILE") || fail "$EXIT_FAILED" "The CLI lockfile cannot be rechecked before sync." "同步前無法重新檢查 CLI lockfile。"
    LOCK_NOW=${LOCK_NOW%% *}
    [ "$LOCK_NOW" = "$LOCK_SNAPSHOT" ] || fail "$EXIT_INCOMPLETE" "The CLI lockfile changed before sync; no sync was started." "CLI lockfile 在同步前變更；未開始同步。"
    recheck_authorized_inputs 1 1 \
        || fail "$EXIT_INCOMPLETE" "Repository manifests changed before CLI sync; inspect and authorize a fresh run." "CLI 同步前 Repository manifest 已變更；請重新檢查並授權。"
    MUTATION_STARTED=1
    run_interruptible /usr/bin/env -i PATH="$SAFE_PATH" HOME="$HOME" UV_NO_CACHE=1 UV_NO_ENV_FILE=1 \
        UV_PROJECT_ENVIRONMENT="$CLI_VENV" UV_PYTHON="$PYTHON_FOR_SYNC" \
        UV_PYTHON_DOWNLOADS=never \
        "$UV_BIN" sync --project "$CLI_DIR" --locked --python "$PYTHON_FOR_SYNC" --no-python-downloads --no-config
    sync_status=$?
    exit_if_interrupted "$sync_status"
    [ "$sync_status" -eq 0 ] \
        || fail "$EXIT_FAILED" "Locked CLI dependency synchronization failed. The environment was not removed or rebuilt." "CLI 鎖定依賴同步失敗；未刪除或重建環境。"
fi

LOCK_NOW=$(sha256_file "$LOCKFILE") \
    || fail "$EXIT_FAILED" "The CLI lockfile could not be verified after preparation." "準備完成後無法驗證 CLI lockfile。"
LOCK_NOW=${LOCK_NOW%% *}
[ "$LOCK_NOW" = "$LOCK_SNAPSHOT" ] \
    || fail "$EXIT_FAILED" "The CLI lockfile changed during preparation; inspect it before retrying." "準備期間 CLI lockfile 發生變更；請檢查後再重試。"
recheck_authorized_inputs 0 1 \
    || fail "$EXIT_INCOMPLETE" "Repository manifests or paths changed during preparation; inspect and authorize a fresh run." "準備期間 Repository manifest 或路徑已變更；請重新檢查並授權。"

[ -d "$CLI_VENV" ] && [ ! -L "$CLI_VENV" ] && [ -f "$CLI_PYTHON" ] && [ -x "$CLI_PYTHON" ] \
    || fail "$EXIT_FAILED" "The CLI virtual environment is not valid after synchronization." "同步後 CLI 虛擬環境無效。"
safe_venv_layout \
    || fail "$EXIT_FAILED" "The synchronized CLI virtual environment has unsafe internal write paths." "同步後 CLI 虛擬環境內部寫入路徑不安全。"
venv_identity "$CLI_PYTHON"
[ "$?" -eq 0 ] || fail "$EXIT_FAILED" "The synchronized CLI interpreter identity or version is invalid." "同步後 CLI interpreter 身分或版本無效。"
cli_runtime_ready "$CLI_PYTHON" "$BOOTSTRAP_TARGET"
ready_status=$?
[ "$ready_status" -eq 0 ] || fail "$EXIT_FAILED" "The requested CLI entry point or Rich runtime is not ready after synchronization." "同步後要求的 CLI 入口或 Rich runtime 尚未就緒。"

if [ "$BOOTSTRAP_TARGET" = "wizard" ]; then
    say "Bootstrap is ready. Starting the existing Wizard; its plan and individual authorizations are separate." \
        "Bootstrap 已就緒。現在啟動既有安裝精靈；精靈會另外確認完整計畫及個別授權。"
else
    say "Bootstrap is ready. Starting the Launcher entry; application authorization remains separate." \
        "Bootstrap 已就緒。現在啟動 Launcher 入口；應用程式操作仍須另外授權。"
fi
launch_target
