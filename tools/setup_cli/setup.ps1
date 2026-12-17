# Minimal native Windows 10/11 (64-bit x64) bootstrap for the existing setup CLI.
# Compatible with Windows PowerShell 5.1+ and PowerShell 7+ (pwsh).
# Invoke without changing system Execution Policy:
#   powershell -NoProfile -ExecutionPolicy Bypass -File tools\setup_cli\setup.ps1

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

try {
    [Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
} catch {
    # Ignore console encoding errors when no console handle is attached.
}

$UV_BOOTSTRAP_VERSION = '0.13.13'
$UV_BOOTSTRAP_SHA256 = 'b656d0fee47bfac6d2656743c74131b248aaadcfa7359fa0b0c05b07d8ed576a'
$UV_ARCHIVE_NAME = 'uv-x86_64-pc-windows-msvc.zip'
$UV_URL = "https://github.com/astral-sh/uv/releases/download/$UV_BOOTSTRAP_VERSION/$UV_ARCHIVE_NAME"
$UV_MAX_BYTES = 104857600

$EXIT_SUCCESS = 0
$EXIT_FAILED = 1
$EXIT_INCOMPLETE = 2
$EXIT_CANCELLED = 130

# Overridable platform metadata hooks for deterministic automated testing.
$HOST_OVERRIDE_OS = ''
$HOST_OVERRIDE_MAJOR = ''
$HOST_OVERRIDE_BUILD = ''
$HOST_OVERRIDE_PRODUCT_TYPE = ''
$HOST_OVERRIDE_ARCH = ''
$HOST_OVERRIDE_IS64 = ''
$HOST_OVERRIDE_CURL_PATH = ''
$HOST_OVERRIDE_SYSTEM_FALLBACKS = $null
$HOST_OVERRIDE_INTERACTIVE = ''

$Language = 'en'
$DryRun = $false
$ForwardedArgs = New-Object System.Collections.Generic.List[string]

$TmpDir = ''
$MutationStarted = $false
$SetupDirCreated = $false
$UvDestCreated = $false
$UvPublished = $false
$UvHandOffDir = ''
$CliVenvExisted = $false

function Show-HelpText {
@'
EmbAId Agent Bootstrap / 安裝環境準備

Usage:
  powershell -NoProfile -ExecutionPolicy Bypass -File tools\setup_cli\setup.ps1 [OPTIONS]
  pwsh -NoProfile -File tools\setup_cli\setup.ps1 [OPTIONS]

Options:
  --lang en|zh-TW       Wizard language / 精靈語言
  --mode quick|custom   Setup mode / 安裝模式
  --dry-run             Read-only preflight and Wizard preview / 唯讀預演
  --verbose             Show safe diagnostic details / 顯示安全診斷資訊
  --help                Show this help / 顯示說明

Bootstrap supports native Windows 10 and Windows 11 (64-bit x64).
WSL, Windows Server, Windows on ARM, and 32-bit Windows/Python are outside the supported scope.
It never requests administrator elevation, modifies PowerShell Execution Policy, modifies system PATH
or registry settings, or grants authorization to the Installation Wizard.
Bootstrap 僅支援原生 Windows 10 與 Windows 11（64 位元 x64）；
不支援 WSL、Windows Server、Windows on ARM 與 32 位元 Windows/Python。
不會要求系統管理員權限、不會修改 PowerShell Execution Policy、系統 PATH 或登錄檔，也不會替後續安裝精靈授權。
'@
}

function Write-Bilingual {
    param(
        [string]$En,
        [string]$Zh,
        [switch]$ToStderr
    )
    $text = if ($Language -eq 'zh-TW') { $Zh } else { $En }
    if ($ToStderr) {
        [Console]::Error.WriteLine($text)
    } else {
        [Console]::Out.WriteLine($text)
    }
}

function Fail-Bootstrap {
    param(
        [int]$Code,
        [string]$En,
        [string]$Zh
    )
    Write-Bilingual -En $En -Zh $Zh -ToStderr
    Cleanup-BootstrapTemp | Out-Null
    exit $Code
}

function Test-ReparsePoint {
    param([string]$Path)
    if (-not (Test-Path -LiteralPath $Path)) {
        return $false
    }
    try {
        $item = Get-Item -LiteralPath $Path -Force
        return (($item.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0)
    } catch {
        return $true
    }
}

function Test-SafeDirectoryOrMissing {
    param([string]$Path)
    if (-not (Test-Path -LiteralPath $Path)) {
        return $true
    }
    try {
        $item = Get-Item -LiteralPath $Path -Force
        if (($item.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0) {
            return $false
        }
        return $item.PSIsContainer
    } catch {
        return $false
    }
}

function Test-SafeExistingDirectory {
    param([string]$Path)
    if (-not (Test-Path -LiteralPath $Path)) {
        return $false
    }
    try {
        $item = Get-Item -LiteralPath $Path -Force
        if (($item.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0) {
            return $false
        }
        return $item.PSIsContainer
    } catch {
        return $false
    }
}

function Test-SafeRegularFile {
    param([string]$Path)
    if (-not (Test-Path -LiteralPath $Path)) {
        return $false
    }
    try {
        $item = Get-Item -LiteralPath $Path -Force
        if (($item.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0) {
            return $false
        }
        return (-not $item.PSIsContainer)
    } catch {
        return $false
    }
}

function Get-FileSha256 {
    param([string]$Path)
    if (-not (Test-SafeRegularFile $Path)) {
        return $null
    }
    $sha = $null
    $stream = $null
    try {
        $sha = [System.Security.Cryptography.SHA256]::Create()
        $stream = [System.IO.File]::OpenRead($Path)
        $hashBytes = $sha.ComputeHash($stream)
        return ([System.BitConverter]::ToString($hashBytes).Replace('-', '').ToLowerInvariant())
    } catch {
        return $null
    } finally {
        if ($null -ne $stream) { try { $stream.Dispose() } catch {} }
        if ($null -ne $sha) { try { $sha.Dispose() } catch {} }
    }
}

function Format-Win32Arg {
    param([string]$Value)
    if ($null -eq $Value -or $Value.Length -eq 0) {
        return '""'
    }
    if ($Value -notmatch '[\s"]') {
        return $Value
    }
    $sb = New-Object System.Text.StringBuilder
    [void]$sb.Append('"')
    $backslashes = 0
    for ($i = 0; $i -lt $Value.Length; $i++) {
        $ch = $Value[$i]
        if ($ch -eq '\') {
            $backslashes++
        } elseif ($ch -eq '"') {
            [void]$sb.Append('\', ($backslashes * 2) + 1)
            [void]$sb.Append('"')
            $backslashes = 0
        } else {
            if ($backslashes -gt 0) {
                [void]$sb.Append('\', $backslashes)
                $backslashes = 0
            }
            [void]$sb.Append($ch)
        }
    }
    if ($backslashes -gt 0) {
        [void]$sb.Append('\', $backslashes * 2)
    }
    [void]$sb.Append('"')
    return $sb.ToString()
}

function Format-Win32Argv {
    param([string[]]$Arguments)
    return (($Arguments | ForEach-Object { Format-Win32Arg $_ }) -join ' ')
}

function Invoke-BoundedProcess {
    param(
        [string]$FilePath,
        [string[]]$Arguments,
        [string]$WorkingDirectory,
        [hashtable]$Environment,
        [int]$TimeoutSeconds = 15
    )
    $psi = New-Object System.Diagnostics.ProcessStartInfo
    $psi.FileName = $FilePath
    $psi.Arguments = Format-Win32Argv $Arguments
    $psi.WorkingDirectory = $WorkingDirectory
    $psi.UseShellExecute = $false
    $psi.CreateNoWindow = $true
    $psi.RedirectStandardInput = $true
    $psi.RedirectStandardOutput = $true
    $psi.RedirectStandardError = $true
    $psi.StandardOutputEncoding = [System.Text.UTF8Encoding]::new($false)
    $psi.StandardErrorEncoding = [System.Text.UTF8Encoding]::new($false)

    $psi.EnvironmentVariables.Clear()
    foreach ($entry in $Environment.GetEnumerator()) {
        $psi.EnvironmentVariables[$entry.Key] = [string]$entry.Value
    }

    $proc = New-Object System.Diagnostics.Process
    $proc.StartInfo = $psi
    try {
        if (-not $proc.Start()) {
            return [PSCustomObject]@{ ExitCode = -1; Stdout = ''; Stderr = ''; TimedOut = $false; Started = $false }
        }
        try { $proc.StandardInput.Close() } catch {}
        $stdoutTask = $proc.StandardOutput.ReadToEndAsync()
        $stderrTask = $proc.StandardError.ReadToEndAsync()
        $exited = $proc.WaitForExit($TimeoutSeconds * 1000)
        if (-not $exited) {
            try { $proc.Kill() } catch {}
            try { $proc.WaitForExit(2000) | Out-Null } catch {}
            return [PSCustomObject]@{ ExitCode = -1; Stdout = ''; Stderr = ''; TimedOut = $true; Started = $true }
        }
        $proc.WaitForExit()
        $stdout = if ($stdoutTask.Wait(2000)) { $stdoutTask.Result } else { '' }
        $stderr = if ($stderrTask.Wait(2000)) { $stderrTask.Result } else { '' }
        return [PSCustomObject]@{
            ExitCode = $proc.ExitCode
            Stdout   = $stdout
            Stderr   = $stderr
            TimedOut = $false
            Started  = $true
        }
    } catch {
        return [PSCustomObject]@{ ExitCode = -1; Stdout = ''; Stderr = ''; TimedOut = $false; Started = $false }
    } finally {
        try { $proc.Dispose() } catch {}
    }
}

function Cleanup-BootstrapTemp {
    $ok = $true
    if ($TmpDir) {
        $expectedPrefix = (Join-Path (Join-Path $Root '.setup') '.bootstrap-uv-download.')
        if ($TmpDir.StartsWith($expectedPrefix, [System.StringComparison]::OrdinalIgnoreCase)) {
            if (Test-Path -LiteralPath $TmpDir) {
                if (Test-SafeExistingDirectory $TmpDir) {
                    try {
                        Remove-Item -LiteralPath $TmpDir -Recurse -Force
                    } catch {
                        $ok = $false
                    }
                } else {
                    $ok = $false
                }
            }
        } else {
            $ok = $false
        }
        if (-not (Test-Path -LiteralPath $TmpDir)) {
            $script:TmpDir = ''
        } else {
            $ok = $false
        }
    }
    if ($UvDestCreated -and -not $UvPublished) {
        if (Test-SafeExistingDirectory $UvManagedDir) {
            try {
                if (Test-SafeRegularFile $UvManagedBin) {
                    Remove-Item -LiteralPath $UvManagedBin -Force
                }
                if ((Get-ChildItem -LiteralPath $UvManagedDir -Force | Measure-Object).Count -eq 0) {
                    Remove-Item -LiteralPath $UvManagedDir -Force
                    $script:UvDestCreated = $false
                }
            } catch {
                $ok = $false
            }
        }
    }
    if ($SetupDirCreated -and -not $UvPublished) {
        $setupDir = Join-Path $Root '.setup'
        if (Test-SafeExistingDirectory $setupDir) {
            try {
                if ((Get-ChildItem -LiteralPath $setupDir -Force | Measure-Object).Count -eq 0) {
                    Remove-Item -LiteralPath $setupDir -Force
                    $script:SetupDirCreated = $false
                }
            } catch {
                $ok = $false
            }
        }
    }
    if (-not $ok) {
        Write-Bilingual `
            -En 'Bootstrap could not verify or remove every temporary resource; inspect .setup before retrying.' `
            -Zh 'Bootstrap 無法確認或清除所有暫存資源；重試前請檢查 .setup。' `
            -ToStderr
    }
    return $ok
}

# Help takes precedence and performs no repository or platform probing.
foreach ($arg in $args) {
    if ($arg -eq '--help' -or $arg -eq '-h') {
        [Console]::Out.WriteLine((Show-HelpText))
        exit $EXIT_SUCCESS
    }
}

$seenLang = $false
$seenMode = $false
$seenDryRun = $false
$seenVerbose = $false
$idx = 0
while ($idx -lt $args.Count) {
    $current = [string]$args[$idx]
    switch ($current) {
        '--lang' {
            if ($seenLang) { Fail-Bootstrap $EXIT_INCOMPLETE 'Duplicate --lang option.' '--lang 不可重複指定。' }
            if ($idx + 1 -ge $args.Count) { Fail-Bootstrap $EXIT_INCOMPLETE '--lang needs a value: en or zh-TW.' '--lang 需要 en 或 zh-TW。' }
            $val = [string]$args[$idx + 1]
            if ($val -ne 'en' -and $val -ne 'zh-TW') { Fail-Bootstrap $EXIT_INCOMPLETE 'Invalid --lang value.' '--lang 值無效。' }
            $Language = $val
            $ForwardedArgs.Add('--lang')
            $ForwardedArgs.Add($val)
            $seenLang = $true
            $idx += 2
        }
        '--mode' {
            if ($seenMode) { Fail-Bootstrap $EXIT_INCOMPLETE 'Duplicate --mode option.' '--mode 不可重複指定。' }
            if ($idx + 1 -ge $args.Count) { Fail-Bootstrap $EXIT_INCOMPLETE '--mode needs quick or custom.' '--mode 需要 quick 或 custom。' }
            $val = [string]$args[$idx + 1]
            if ($val -ne 'quick' -and $val -ne 'custom') { Fail-Bootstrap $EXIT_INCOMPLETE 'Invalid --mode value.' '--mode 值無效。' }
            $ForwardedArgs.Add('--mode')
            $ForwardedArgs.Add($val)
            $seenMode = $true
            $idx += 2
        }
        '--dry-run' {
            if ($seenDryRun) { Fail-Bootstrap $EXIT_INCOMPLETE 'Duplicate --dry-run option.' '--dry-run 不可重複指定。' }
            $DryRun = $true
            $ForwardedArgs.Add('--dry-run')
            $seenDryRun = $true
            $idx += 1
        }
        '--verbose' {
            if ($seenVerbose) { Fail-Bootstrap $EXIT_INCOMPLETE 'Duplicate --verbose option.' '--verbose 不可重複指定。' }
            $ForwardedArgs.Add('--verbose')
            $seenVerbose = $true
            $idx += 1
        }
        default {
            Fail-Bootstrap $EXIT_INCOMPLETE 'Invalid option.' '無效參數。'
        }
    }
}

$ScriptPath = $MyInvocation.MyCommand.Path
if (-not $ScriptPath) {
    Fail-Bootstrap $EXIT_FAILED 'Cannot locate Bootstrap script.' '無法定位 Bootstrap 腳本。'
}
if (Test-ReparsePoint $ScriptPath) {
    Fail-Bootstrap $EXIT_FAILED 'Bootstrap script may not be a symlink or reparse point.' 'Bootstrap 腳本不可為符號連結或重新解析點。'
}
$ScriptDir = Split-Path -Parent $ScriptPath
$ToolsDir = Split-Path -Parent $ScriptDir
$Root = Split-Path -Parent $ToolsDir
if (-not $Root -or -not (Test-SafeExistingDirectory $Root)) {
    Fail-Bootstrap $EXIT_FAILED 'Cannot resolve repository root safely.' '無法安全解析 Repository 根目錄。'
}
$Root = (Get-Item -LiteralPath $Root -Force).FullName

foreach ($relDir in @('apps', 'apps\api', 'apps\widget', 'tools', 'tools\setup_cli')) {
    $fullDir = Join-Path $Root $relDir
    if (-not (Test-SafeDirectoryOrMissing $fullDir)) {
        Fail-Bootstrap $EXIT_FAILED 'Repository contains an unsafe required directory.' 'Repository 必要目錄不安全。'
    }
    if (-not (Test-SafeExistingDirectory $fullDir)) {
        Fail-Bootstrap $EXIT_FAILED 'Repository structure is incomplete.' 'Repository 目錄結構不完整。'
    }
}

foreach ($relManifest in @('package.json', 'apps\api\pyproject.toml', 'tools\setup_cli\pyproject.toml', 'tools\setup_cli\uv.lock')) {
    $fullManifest = Join-Path $Root $relManifest
    if (-not (Test-SafeRegularFile $fullManifest)) {
        Fail-Bootstrap $EXIT_FAILED 'Repository manifest or CLI lockfile is missing or unsafe.' 'Repository manifest 或 CLI lockfile 缺少或不安全。'
    }
}
$NvmrcPath = Join-Path $Root '.nvmrc'
if (Test-Path -LiteralPath $NvmrcPath) {
    if (-not (Test-SafeRegularFile $NvmrcPath)) {
        Fail-Bootstrap $EXIT_FAILED 'Repository .nvmrc is not a safe regular file.' '.nvmrc 不是安全的一般檔案。'
    }
}

# Verify supported native Windows 10/11 (64-bit x64) host profile.
function Test-SupportedWindowsHost {
    if ($env:WSL_DISTRO_NAME -or $env:WSL_INTEROP) {
        return $false
    }
    $osPlatform = if ($HOST_OVERRIDE_OS) { $HOST_OVERRIDE_OS } else { [string][System.Environment]::OSVersion.Platform }
    if ($osPlatform -ne 'Win32NT') {
        return $false
    }
    $is64 = if ($HOST_OVERRIDE_IS64) { $HOST_OVERRIDE_IS64 -eq 'true' } else { [System.Environment]::Is64BitOperatingSystem }
    if (-not $is64) {
        return $false
    }
    $arch = if ($HOST_OVERRIDE_ARCH) {
        $HOST_OVERRIDE_ARCH
    } elseif ($env:PROCESSOR_ARCHITEW6432) {
        $env:PROCESSOR_ARCHITEW6432
    } else {
        $env:PROCESSOR_ARCHITECTURE
    }
    if (-not $arch -or ($arch.ToLowerInvariant() -notin @('amd64', 'x86_64', 'x64'))) {
        return $false
    }
    $major = 0
    $build = 0
    if ($HOST_OVERRIDE_MAJOR) {
        [void][int]::TryParse($HOST_OVERRIDE_MAJOR, [ref]$major)
    } else {
        $major = [System.Environment]::OSVersion.Version.Major
    }
    if ($HOST_OVERRIDE_BUILD) {
        [void][int]::TryParse($HOST_OVERRIDE_BUILD, [ref]$build)
    } else {
        $build = [System.Environment]::OSVersion.Version.Build
    }
    if ($major -ne 10 -or $build -lt 10240) {
        return $false
    }
    $productType = ''
    if ($HOST_OVERRIDE_PRODUCT_TYPE) {
        $productType = $HOST_OVERRIDE_PRODUCT_TYPE
    } else {
        try {
            $productType = [string](Get-ItemProperty -Path 'HKLM:\SYSTEM\CurrentControlSet\Control\ProductOptions' -Name ProductType -ErrorAction Stop).ProductType
        } catch {
            return $false
        }
    }
    if ($productType -ne 'WinNT') {
        return $false
    }
    return $true
}

if (-not (Test-SupportedWindowsHost)) {
    Fail-Bootstrap $EXIT_INCOMPLETE `
        'Unsupported platform. Bootstrap supports native Windows 10 and Windows 11 (64-bit x64); no changes were made.' `
        '平台不支援。Bootstrap 僅支援原生 Windows 10 與 Windows 11（64 位元 x64）；未執行任何變更。'
}

$BuildNum = if ($HOST_OVERRIDE_BUILD) { [int]$HOST_OVERRIDE_BUILD } else { [System.Environment]::OSVersion.Version.Build }
$WinVersionLabel = if ($BuildNum -ge 22000) { 'Windows 11' } else { 'Windows 10' }
$PlatformLabelEn = "$WinVersionLabel (64-bit x64)"
$PlatformLabelZh = "$WinVersionLabel（64 位元 x64）"

$CliDir = Join-Path $Root 'tools\setup_cli'
$CliVenv = Join-Path $CliDir '.venv'
$CliPython = Join-Path $CliVenv 'Scripts\python.exe'
$SetupDir = Join-Path $Root '.setup'
$UvManagedDir = Join-Path $SetupDir 'bootstrap-uv'
$UvManagedBin = Join-Path $UvManagedDir 'uv.exe'
$PythonInstallDir = Join-Path $SetupDir 'python'
$Lockfile = Join-Path $CliDir 'uv.lock'

if (-not (Test-SafeDirectoryOrMissing $SetupDir)) {
    Fail-Bootstrap $EXIT_FAILED 'Repository .setup path is unsafe.' 'Repository 的 .setup 路徑不安全。'
}
if (-not (Test-SafeDirectoryOrMissing $UvManagedDir)) {
    Fail-Bootstrap $EXIT_FAILED 'The managed uv destination is unsafe.' 'uv 管理安裝路徑不安全。'
}
if (-not (Test-SafeDirectoryOrMissing $PythonInstallDir)) {
    Fail-Bootstrap $EXIT_FAILED 'The managed Python destination is unsafe.' 'Python 管理安裝路徑不安全。'
}
if (-not (Test-SafeDirectoryOrMissing $CliVenv)) {
    Fail-Bootstrap $EXIT_FAILED 'The CLI virtual environment path is unsafe; it will not be replaced.' 'CLI 虛擬環境路徑不安全；不會覆蓋或重建。'
}
if (Test-SafeExistingDirectory $CliVenv) {
    $CliVenvExisted = $true
    if (Test-Path -LiteralPath (Join-Path $CliVenv 'bin')) {
        Fail-Bootstrap $EXIT_FAILED 'The existing CLI virtual environment mixes POSIX and Windows layouts; it will not be replaced.' '既有 CLI 虛擬環境混用 POSIX 與 Windows 結構；不會自動替換。'
    }
    if (-not (Test-SafeExistingDirectory (Join-Path $CliVenv 'Scripts'))) {
        Fail-Bootstrap $EXIT_FAILED 'The existing CLI virtual environment is incomplete; it will not be recreated.' '既有 CLI 虛擬環境不完整；不會自動重建。'
    }
    if (-not (Test-SafeRegularFile $CliPython)) {
        Fail-Bootstrap $EXIT_FAILED 'The existing CLI interpreter is missing or unsafe; it will not be replaced.' '既有 CLI interpreter 缺少或不安全；不會自動替換。'
    }
}

$LockSnapshot = Get-FileSha256 $Lockfile
if (-not $LockSnapshot) {
    Fail-Bootstrap $EXIT_FAILED 'The CLI lockfile cannot be safely inspected.' '無法安全檢查 CLI lockfile。'
}

# Build safe PATH preserving caller order (absolute existing non-reparse dirs, excluding caller CWD).
$CallerCwd = (Get-Location).ProviderPath
$SafePathList = New-Object System.Collections.Generic.List[string]
$SeenPaths = New-Object 'System.Collections.Generic.HashSet[string]' ([System.StringComparer]::OrdinalIgnoreCase)

function Add-SafePathEntry {
    param([string]$Entry)
    if ([string]::IsNullOrWhiteSpace($Entry)) { return }
    $trimmed = $Entry.Trim().Trim('"')
    if (-not $trimmed) { return }
    try {
        if (-not [System.IO.Path]::IsPathRooted($trimmed)) { return }
        if ($trimmed.StartsWith('\') -and -not $trimmed.StartsWith('\\')) { return }
        if (-not (Test-SafeExistingDirectory $trimmed)) { return }
        $full = [System.IO.Path]::GetFullPath($trimmed).TrimEnd('\')
        $cwdNorm = [System.IO.Path]::GetFullPath($CallerCwd).TrimEnd('\')
        if ($full.Equals($cwdNorm, [System.StringComparison]::OrdinalIgnoreCase)) { return }
        if ($SeenPaths.Add($full)) {
            $SafePathList.Add($full)
        }
    } catch {
        return
    }
}

if ($env:PATH) {
    foreach ($part in ($env:PATH -split ';')) {
        Add-SafePathEntry $part
    }
}
$SystemFallbacks = if ($null -ne $HOST_OVERRIDE_SYSTEM_FALLBACKS) {
    $HOST_OVERRIDE_SYSTEM_FALLBACKS
} else {
    @(
        (Join-Path $env:SystemRoot 'System32'),
        $env:SystemRoot
    )
}
foreach ($fallback in $SystemFallbacks) {
    Add-SafePathEntry $fallback
}
if ($SafePathList.Count -eq 0) {
    Fail-Bootstrap $EXIT_FAILED 'No safe executable search path is available.' '沒有可用的安全 executable 搜尋路徑。'
}
$SafePath = ($SafePathList -join ';')

function New-IsolatedEnv {
    param([hashtable]$Extra = @{})
    $envMap = @{}
    foreach ($key in @(
        'SystemRoot', 'WINDIR', 'SystemDrive', 'ComSpec', 'TEMP', 'TMP',
        'USERPROFILE', 'HOMEDRIVE', 'HOMEPATH', 'APPDATA', 'LOCALAPPDATA',
        'ProgramData', 'ProgramFiles', 'ProgramFiles(x86)', 'PATHEXT',
        'OS', 'NUMBER_OF_PROCESSORS', 'PROCESSOR_ARCHITECTURE',
        'SSL_CERT_FILE', 'SSL_CERT_DIR'
    )) {
        $val = [System.Environment]::GetEnvironmentVariable($key)
        if ($null -ne $val -and $val -ne '') {
            $envMap[$key] = $val
        }
    }
    $envMap['PATH'] = $SafePath
    $envMap['UV_NO_CONFIG'] = '1'
    $envMap['UV_NO_ENV_FILE'] = '1'
    $envMap['PYTHONUTF8'] = '1'
    foreach ($kv in $Extra.GetEnumerator()) {
        $envMap[$kv.Key] = [string]$kv.Value
    }
    return $envMap
}

function Test-IsWindowsStoreAlias {
    param([string]$CandidatePath)
    if (-not $CandidatePath) { return $false }
    $normalized = $CandidatePath.Replace('/', '\').ToLowerInvariant()
    return $normalized.Contains('\microsoft\windowsapps\')
}

function Find-ExecutableInSafePath {
    param([string]$FileName)
    foreach ($dir in $SafePathList) {
        $candidate = Join-Path $dir $FileName
        if (Test-Path -LiteralPath $candidate) {
            try {
                $item = Get-Item -LiteralPath $candidate -Force
                if (-not $item.PSIsContainer) {
                    return $item.FullName
                }
            } catch {
                continue
            }
        }
    }
    return $null
}

function Find-AllExecutablesInSafePath {
    param([string[]]$FileNames)
    $found = New-Object System.Collections.Generic.List[string]
    $seen = New-Object 'System.Collections.Generic.HashSet[string]' ([System.StringComparer]::OrdinalIgnoreCase)
    foreach ($name in $FileNames) {
        foreach ($dir in $SafePathList) {
            $candidate = Join-Path $dir $name
            if (Test-Path -LiteralPath $candidate) {
                try {
                    $item = Get-Item -LiteralPath $candidate -Force
                    if (-not $item.PSIsContainer -and $seen.Add($item.FullName)) {
                        $found.Add($item.FullName)
                    }
                } catch {
                    continue
                }
            }
        }
    }
    return $found.ToArray()
}

function Get-ManifestSnapshot {
    $parts = New-Object System.Collections.Generic.List[string]
    foreach ($rel in @('package.json', 'apps\api\pyproject.toml', 'tools\setup_cli\pyproject.toml', 'tools\setup_cli\uv.lock')) {
        $h = Get-FileSha256 (Join-Path $Root $rel)
        if (-not $h) { return $null }
        $parts.Add($h)
    }
    if (Test-Path -LiteralPath $NvmrcPath) {
        $h = Get-FileSha256 $NvmrcPath
        if (-not $h) { return $null }
        $parts.Add($h)
    } else {
        $parts.Add('absent')
    }
    return ($parts -join "`n")
}

function Test-UvCapabilities {
    param([string]$UvExe)
    $script:UvProbeKind = 'Error'
    if (-not (Test-SafeRegularFile $UvExe)) { return $false }
    $envMap = New-IsolatedEnv
    $ver = Invoke-BoundedProcess -FilePath $UvExe -Arguments @('--version') -WorkingDirectory $Root -Environment $envMap -TimeoutSeconds 10
    if (-not $ver.Started -or $ver.TimedOut -or $ver.ExitCode -ne 0) { return $false }
    if ($ver.Stdout.Trim() -notmatch '^uv\s+([0-9]+\.[0-9]+\.[0-9]+)(\s+\(.*\))?$') { return $false }
    $syncHelp = Invoke-BoundedProcess -FilePath $UvExe -Arguments @('sync', '--help') -WorkingDirectory $Root -Environment $envMap -TimeoutSeconds 10
    if ($syncHelp.ExitCode -ne 0 -or $syncHelp.TimedOut) { return $false }
    $findHelp = Invoke-BoundedProcess -FilePath $UvExe -Arguments @('python', 'find', '--help') -WorkingDirectory $Root -Environment $envMap -TimeoutSeconds 10
    if ($findHelp.ExitCode -ne 0 -or $findHelp.TimedOut) { return $false }
    $installHelp = Invoke-BoundedProcess -FilePath $UvExe -Arguments @('python', 'install', '--help') -WorkingDirectory $Root -Environment $envMap -TimeoutSeconds 10
    if ($installHelp.ExitCode -ne 0 -or $installHelp.TimedOut) { return $false }
    $script:UvProbeKind = 'Incompatible'
    return (
        $syncHelp.Stdout.Contains('--locked') -and
        $syncHelp.Stdout.Contains('--no-python-downloads') -and
        $syncHelp.Stdout.Contains('--no-config') -and
        $syncHelp.Stdout.Contains('--python') -and
        $findHelp.Stdout.Contains('--managed-python') -and
        $findHelp.Stdout.Contains('--no-python-downloads') -and
        $findHelp.Stdout.Contains('--no-config') -and
        $installHelp.Stdout.Contains('--no-config')
    )
}

function Test-UvVersionMatchesPin {
    param([string]$UvExe)
    $ver = Invoke-BoundedProcess -FilePath $UvExe -Arguments @('--version') -WorkingDirectory $Root -Environment (New-IsolatedEnv) -TimeoutSeconds 10
    if (-not $ver.Started -or $ver.TimedOut -or $ver.ExitCode -ne 0) { return $false }
    if ($ver.Stdout.Trim() -match '^uv\s+([0-9]+\.[0-9]+\.[0-9]+)(\s+\(.*\))?$') {
        return ($Matches[1] -eq $UV_BOOTSTRAP_VERSION)
    }
    return $false
}

function Test-PythonCandidate {
    param([string]$PythonExe)
    # Returns: 0 = compatible base Python >= 3.13 x64, 1 = incompatible version/arch, 2 = probe error, 3 = venv (not base)
    $script:LastPythonPrefix = ''
    $script:LastPythonIdentity = ''
    $script:LastPythonResolved = ''
    if (-not (Test-SafeRegularFile $PythonExe)) { return 2 }
    $probeCode = @'
import os, pathlib, platform, stat, sys
expected = pathlib.Path(sys.argv[1]).resolve(strict=True)
reported = pathlib.Path(sys.executable).resolve(strict=True)
prefix = pathlib.Path(sys.prefix).resolve(strict=True)
base_prefix = pathlib.Path(sys.base_prefix).resolve(strict=True)
info = reported.stat()
identity = f"{info.st_dev}:{info.st_ino}:{format(stat.S_IMODE(info.st_mode), 'o')}:{info.st_size}:{int(info.st_mtime)}"
print(f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}")
print(str(reported))
print(str(expected))
print(str(prefix))
print(str(base_prefix))
print(f"{platform.machine().lower()}/{platform.architecture()[0]}")
print(identity)
print("__EMBAID_PYTHON_PROBE_END__")
'@
    $res = Invoke-BoundedProcess -FilePath $PythonExe -Arguments @('-I', '-B', '-X', 'utf8', '-c', $probeCode, $PythonExe) -WorkingDirectory $Root -Environment (New-IsolatedEnv) -TimeoutSeconds 10
    if (-not $res.Started -or $res.TimedOut -or $res.ExitCode -ne 0) { return 2 }
    $lines = @($res.Stdout -split "`r?`n" | Where-Object { $_ -ne '' })
    if ($lines.Count -ne 8 -or $lines[7] -ne '__EMBAID_PYTHON_PROBE_END__') { return 2 }
    $verStr = $lines[0]
    $reported = $lines[1]
    $expected = $lines[2]
    $prefix = $lines[3]
    $basePrefix = $lines[4]
    $archPair = $lines[5]
    $identityStat = $lines[6]
    if (-not $reported.Equals($expected, [System.StringComparison]::OrdinalIgnoreCase)) { return 2 }
    if (-not $prefix.Equals($basePrefix, [System.StringComparison]::OrdinalIgnoreCase)) { return 3 }
    if ($archPair -notin @('amd64/64bit', 'x86_64/64bit')) { return 1 }
    if ($verStr -notmatch '^([0-9]+)\.([0-9]+)\.([0-9]+)$') { return 2 }
    $major = [int]$Matches[1]
    $minor = [int]$Matches[2]
    if ($major -lt 3 -or ($major -eq 3 -and $minor -lt 13)) { return 1 }
    $script:LastPythonPrefix = $prefix
    $script:LastPythonResolved = $reported
    $script:LastPythonIdentity = "$reported`n$identityStat"
    return 0
}

function Test-SafeVenvLayout {
    if (-not (Test-SafeRegularFile (Join-Path $CliVenv 'pyvenv.cfg'))) { return $false }
    if (Test-Path -LiteralPath (Join-Path $CliVenv 'bin')) { return $false }
    foreach ($sub in @('Scripts', 'Lib', 'Lib\site-packages')) {
        if (-not (Test-SafeExistingDirectory (Join-Path $CliVenv $sub))) { return $false }
    }
    if (-not (Test-SafeRegularFile $CliPython)) { return $false }
    return $true
}

function Test-CliVenvIdentity {
    # Returns: 0 = valid, 1 = incompatible version/arch, 2 = error, 3 = wrong_prefix
    $code = @'
import os, pathlib, platform, sys
venv = pathlib.Path(sys.argv[1]).resolve(strict=True)
expected_exe = pathlib.Path(sys.argv[2])
actual_prefix = pathlib.Path(sys.prefix).resolve(strict=True)
actual_exe = pathlib.Path(sys.executable)
norm = lambda p: os.path.normcase(os.path.abspath(os.fspath(p)))
expected_entry = expected_exe.parent.resolve(strict=True) / expected_exe.name
actual_entry = actual_exe.parent.resolve(strict=True) / actual_exe.name
arch_ok = platform.machine().lower() in ("amd64", "x86_64") and platform.architecture()[0] == "64bit"
if norm(actual_prefix) != norm(venv) or norm(actual_entry) != norm(expected_entry):
    print("wrong_prefix")
elif sys.version_info >= (3, 13) and arch_ok:
    print("valid")
else:
    print("incompatible")
'@
    $res = Invoke-BoundedProcess -FilePath $CliPython -Arguments @('-I', '-B', '-X', 'utf8', '-c', $code, $CliVenv, $CliPython) -WorkingDirectory $Root -Environment (New-IsolatedEnv) -TimeoutSeconds 10
    if (-not $res.Started -or $res.TimedOut -or $res.ExitCode -ne 0) { return 2 }
    switch ($res.Stdout.Trim()) {
        'valid'        { return 0 }
        'incompatible' { return 1 }
        'wrong_prefix' { return 3 }
        default        { return 2 }
    }
}

function Test-CliRuntimeReady {
    # Returns: 0 = ready, 1 = dependencies_missing, 2 = error
    $code = @'
import io, sys
from pathlib import Path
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
    import setup_cli.doctor
    import setup_cli.wizard
except ModuleNotFoundError as error:
    if error.name == "rich":
        print("dependencies_missing")
    else:
        print("error")
else:
    print("ready")
'@
    $res = Invoke-BoundedProcess -FilePath $CliPython -Arguments @('-I', '-B', '-X', 'utf8', '-c', $code, $Root) -WorkingDirectory $Root -Environment (New-IsolatedEnv) -TimeoutSeconds 15
    if (-not $res.Started -or $res.TimedOut -or $res.ExitCode -ne 0) { return 2 }
    switch ($res.Stdout.Trim()) {
        'ready'                { return 0 }
        'dependencies_missing' { return 1 }
        default                { return 2 }
    }
}

function Test-RepositoryWithPython {
    param([string]$PythonExe)
    $code = @'
import hashlib, os, sys, tomllib
from pathlib import Path
sys.path.insert(0, sys.argv[2])
from setup_cli.wizard_orchestrator import repository_root
from setup_cli.installation.requirements import read_repository_requirements
root = Path(sys.argv[1])
try:
    checked = repository_root(root)
    if os.path.normcase(os.path.abspath(checked)) != os.path.normcase(os.path.abspath(root)):
        raise ValueError("root identity changed")
    read_repository_requirements(root)
    cli = tomllib.loads((root / "tools/setup_cli/pyproject.toml").read_text(encoding="utf-8-sig"))
    if cli.get("project", {}).get("requires-python") != ">=3.13":
        raise ValueError("unsupported CLI Python requirement")
    lock_path = root / "tools/setup_cli/uv.lock"
    if not lock_path.is_file() or lock_path.is_symlink():
        raise ValueError("unsafe CLI lockfile")
    lock = tomllib.loads(lock_path.read_text(encoding="utf-8-sig"))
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
'@
    $res = Invoke-BoundedProcess -FilePath $PythonExe -Arguments @('-I', '-B', '-X', 'utf8', '-c', $code, $Root, $CliDir) -WorkingDirectory $Root -Environment (New-IsolatedEnv) -TimeoutSeconds 20
    if (-not $res.Started -or $res.TimedOut -or $res.ExitCode -ne 0) { return $null }
    $out = $res.Stdout.Trim()
    if ($out.StartsWith('valid:')) {
        return $out.Substring(6)
    }
    return $null
}

function Invoke-WizardHandoff {
    param(
        [string]$BasePython,
        [string]$BasePythonIdentity
    )
    $handoffPy = $BasePython
    $handoffId = $BasePythonIdentity
    if (-not $handoffPy -or $handoffPy.Equals($CliPython, [System.StringComparison]::OrdinalIgnoreCase)) {
        $baseCode = 'import sys; print(getattr(sys, "_base_executable", ""))'
        $baseRes = Invoke-BoundedProcess -FilePath $CliPython -Arguments @('-I', '-S', '-B', '-X', 'utf8', '-c', $baseCode) -WorkingDirectory $Root -Environment (New-IsolatedEnv) -TimeoutSeconds 10
        if (-not $baseRes.Started -or $baseRes.TimedOut -or $baseRes.ExitCode -ne 0) {
            Fail-Bootstrap $EXIT_FAILED 'The CLI base Python could not be identified safely.' '無法安全識別 CLI 使用的 base Python。'
        }
        $derived = $baseRes.Stdout.Trim()
        if (-not $derived) {
            Fail-Bootstrap $EXIT_FAILED 'The CLI base Python could not be identified safely.' '無法安全識別 CLI 使用的 base Python。'
        }
        $apiVenvPrefix = (Join-Path $Root 'apps\api\.venv') + '\'
        $cliVenvPrefix = $CliVenv + '\'
        if ($derived.StartsWith($apiVenvPrefix, [System.StringComparison]::OrdinalIgnoreCase) -or
            $derived.StartsWith($cliVenvPrefix, [System.StringComparison]::OrdinalIgnoreCase)) {
            Fail-Bootstrap $EXIT_FAILED 'The CLI base Python resolves inside a virtual environment.' 'CLI base Python 實際指向虛擬環境。'
        }
        $rc = Test-PythonCandidate $derived
        if ($rc -ne 0) {
            Fail-Bootstrap $EXIT_FAILED 'The CLI base Python version, architecture, or runtime identity is incompatible.' 'CLI base Python 的版本、架構或 runtime 身分不相容。'
        }
        $handoffPy = $script:LastPythonResolved
        $handoffId = $script:LastPythonIdentity
    } else {
        $rc = Test-PythonCandidate $handoffPy
        if ($rc -ne 0 -or $script:LastPythonIdentity -ne $handoffId) {
            Fail-Bootstrap $EXIT_FAILED 'The selected base Python changed before Wizard handoff.' 'Wizard 啟動前所選 base Python 已改變。'
        }
    }

    if (-not (Cleanup-BootstrapTemp)) {
        Fail-Bootstrap $EXIT_FAILED 'Bootstrap temporary files could not be safely removed; Wizard handoff was stopped.' '無法安全清除 Bootstrap 暫存檔；已停止啟動精靈。'
    }

    $origBasePy = $env:EMBAID_SETUP_API_BASE_PYTHON
    $origBaseId = $env:EMBAID_SETUP_API_BASE_PYTHON_IDENTITY
    $origPath = $env:PATH
    try {
        $env:EMBAID_SETUP_API_BASE_PYTHON = $handoffPy
        $env:EMBAID_SETUP_API_BASE_PYTHON_IDENTITY = $handoffId
        if ($UvHandOffDir) {
            $env:PATH = "$UvHandOffDir;$SafePath"
        } else {
            $env:PATH = $SafePath
        }
        $wizardArgs = New-Object System.Collections.Generic.List[string]
        $wizardArgs.Add('-I')
        $wizardArgs.Add('-B')
        $wizardArgs.Add('-X')
        $wizardArgs.Add('utf8')
        $wizardArgs.Add('-m')
        $wizardArgs.Add('setup_cli.wizard')
        $wizardArgs.Add('--root')
        $wizardArgs.Add($Root)
        foreach ($fa in $ForwardedArgs) {
            $wizardArgs.Add($fa)
        }
        & $CliPython @wizardArgs
        $wizardCode = $LASTEXITCODE
        if ($null -eq $wizardCode) { $wizardCode = $EXIT_FAILED }
        exit $wizardCode
    } finally {
        $env:EMBAID_SETUP_API_BASE_PYTHON = $origBasePy
        $env:EMBAID_SETUP_API_BASE_PYTHON_IDENTITY = $origBaseId
        $env:PATH = $origPath
    }
}

# Expose a previously bootstrapped repository-local uv only if it passes capability probing.
if (Test-SafeRegularFile $UvManagedBin) {
    if (Test-UvCapabilities $UvManagedBin) {
        $UvHandOffDir = $UvManagedDir
    }
}

# Fast-path: if the existing CLI venv is already valid and ready, hand off directly without requiring uv.
if (Test-SafeExistingDirectory $CliVenv) {
    if (-not (Test-SafeVenvLayout)) {
        Fail-Bootstrap $EXIT_FAILED 'The existing CLI virtual environment has unsafe or incomplete directories; it will not be replaced.' '既有 CLI venv 的目錄結構不安全或不完整；不會自動替換。'
    }
    $earlyId = Test-CliVenvIdentity
    switch ($earlyId) {
        0 {
            $earlyReady = Test-CliRuntimeReady
            switch ($earlyReady) {
                0 {
                    $repoSnap = Test-RepositoryWithPython $CliPython
                    if (-not $repoSnap) {
                        Fail-Bootstrap $EXIT_FAILED 'Repository identity or version manifests are invalid or unsafe.' 'Repository 身分或版本 manifest 無效或不安全。'
                    }
                    if ($DryRun) {
                        Write-Bilingual `
                            -En 'CLI is ready; handing off to the read-only Wizard dry-run.' `
                            -Zh 'CLI 已就緒；交由既有唯讀 Wizard dry-run。'
                    }
                    Invoke-WizardHandoff -BasePython '' -BasePythonIdentity ''
                }
                1 { } # Missing CLI dependencies may be repaired by locked sync.
                default {
                    Fail-Bootstrap $EXIT_FAILED 'The existing CLI environment failed readiness checks; it will not be replaced.' '既有 CLI 環境未通過就緒檢查；不會自動替換。'
                }
            }
        }
        1 { Fail-Bootstrap $EXIT_INCOMPLETE 'The existing CLI interpreter is incompatible; repair it manually. It will not be recreated.' '既有 CLI interpreter 不相容；請手動修復，不會自動重建。' }
        3 { Fail-Bootstrap $EXIT_FAILED 'The existing CLI virtual environment points to another Python environment.' '既有 CLI 虛擬環境指向其他 Python 環境。' }
        default { Fail-Bootstrap $EXIT_FAILED 'The existing CLI interpreter could not be inspected.' '無法檢查既有 CLI interpreter。' }
    }
}

# Discover uv (repository-local managed uv first, then safe PATH).
$UvBin = ''
$UvStatus = 'Missing'
$UvProbeError = $false
if (Test-Path -LiteralPath $UvManagedBin) {
    if (-not (Test-SafeRegularFile $UvManagedBin)) {
        Fail-Bootstrap $EXIT_FAILED 'The existing managed uv executable is unsafe.' '既有管理版 uv executable 不安全。'
    }
    $UvBin = $UvManagedBin
} else {
    $uvCandidate = Find-ExecutableInSafePath 'uv.exe'
    if ($uvCandidate) {
        if (-not (Test-SafeRegularFile $uvCandidate)) {
            Fail-Bootstrap $EXIT_FAILED 'The discovered uv executable path is unsafe.' '找到的 uv executable 路徑不安全。'
        }
        $UvBin = $uvCandidate
    }
}
if ($UvBin) {
    if (Test-UvCapabilities $UvBin) {
        $UvStatus = 'Available'
        $UvIdentity = Get-FileSha256 $UvBin
        if (-not $UvIdentity) {
            Fail-Bootstrap $EXIT_FAILED 'The selected uv identity cannot be recorded.' '無法記錄所選 uv 身分。'
        }
        if ($UvBin.Equals($UvManagedBin, [System.StringComparison]::OrdinalIgnoreCase)) {
            $UvHandOffDir = $UvManagedDir
        }
    } else {
        $UvStatus = $script:UvProbeKind
        $UvProbeError = $true
    }
}
if ($UvProbeError) {
    if ($UvStatus -eq 'Incompatible') {
        Fail-Bootstrap $EXIT_INCOMPLETE 'The discovered uv lacks required locked-sync or Python-management options; no fallback was attempted.' '找到的 uv 缺少必要鎖定同步或 Python 管理選項；未改用其他安裝方式。'
    }
    Fail-Bootstrap $EXIT_FAILED 'uv was found but could not be executed or verified; no installation fallback was attempted.' '已找到 uv，但無法執行或驗證；未改用其他安裝方式。'
}

# Discover compatible base Python >= 3.13 (64-bit x64), handling Microsoft Store aliases and py.exe launcher.
$PythonStatus = 'Missing'
$PythonPath = ''
$PythonIdentity = ''
$PythonProbeError = $false
$CliReady = $false

if (Test-SafeExistingDirectory $CliVenv) {
    $idStatus = Test-CliVenvIdentity
    switch ($idStatus) {
        0 {
            $PythonPath = $CliPython
            $PythonStatus = 'Available'
            $readyStatus = Test-CliRuntimeReady
            if ($readyStatus -eq 0) {
                $CliReady = $true
            } elseif ($readyStatus -ne 1) {
                Fail-Bootstrap $EXIT_FAILED 'The CLI virtual environment failed readiness checks; it will not be replaced.' 'CLI 虛擬環境未通過就緒檢查；不會自動替換。'
            }
        }
        1 { Fail-Bootstrap $EXIT_INCOMPLETE 'The existing CLI interpreter is incompatible; install or repair it manually. It will not be recreated.' '既有 CLI interpreter 不相容；請手動修復，不會自動重建。' }
        3 { Fail-Bootstrap $EXIT_FAILED 'The existing CLI virtual environment points to another Python environment.' '既有 CLI 虛擬環境指向其他 Python 環境。' }
        default { Fail-Bootstrap $EXIT_FAILED 'The existing CLI interpreter could not be inspected.' '無法檢查既有 CLI interpreter。' }
    }
} else {
    $candidates = New-Object System.Collections.Generic.List[string]
    $seenCandidates = New-Object 'System.Collections.Generic.HashSet[string]' ([System.StringComparer]::OrdinalIgnoreCase)

    foreach ($cand in (Find-AllExecutablesInSafePath @('python.exe', 'python3.exe'))) {
        if (Test-IsWindowsStoreAlias $cand) {
            # Never execute Microsoft Store App Execution Alias stubs.
            continue
        }
        if ($seenCandidates.Add($cand)) {
            $candidates.Add($cand)
        }
    }

    # Query Windows Python Launcher (py.exe) to discover installed non-Store CPython runtimes.
    $pyLauncher = Find-ExecutableInSafePath 'py.exe'
    if ($pyLauncher -and (Test-SafeRegularFile $pyLauncher)) {
        $pyList = Invoke-BoundedProcess -FilePath $pyLauncher -Arguments @('-0p') -WorkingDirectory $Root -Environment (New-IsolatedEnv) -TimeoutSeconds 5
        if ($pyList.Started -and -not $pyList.TimedOut -and $pyList.ExitCode -eq 0) {
            foreach ($rawLine in ($pyList.Stdout -split "`r?`n")) {
                $trimmed = $rawLine.Trim()
                if (-not $trimmed) { continue }
                # Output lines look like: "-V:3.14 *        C:\Program Files\Python314\python.exe"
                # or "-3.13-64         C:\Python313\python.exe"
                if ($trimmed -match '([A-Za-z]:\\.+?python(?:\d+(?:\.\d+)?)?\.exe)\s*$') {
                    $pyExe = $Matches[1].Trim()
                    if (-not (Test-IsWindowsStoreAlias $pyExe) -and (Test-SafeRegularFile $pyExe)) {
                        if ($seenCandidates.Add($pyExe)) {
                            $candidates.Add($pyExe)
                        }
                    }
                }
            }
        }
    }

    $apiVenvPrefix = (Join-Path $Root 'apps\api\.venv') + '\'
    foreach ($cand in $candidates) {
        if ($cand.StartsWith($apiVenvPrefix, [System.StringComparison]::OrdinalIgnoreCase)) {
            continue
        }
        $probeCode = Test-PythonCandidate $cand
        if ($probeCode -eq 0) {
            $PythonPath = $script:LastPythonResolved
            $PythonIdentity = $script:LastPythonIdentity
            $PythonStatus = 'Available'
            break
        } elseif ($probeCode -eq 1 -or $probeCode -eq 3) {
            $PythonStatus = 'Incompatible'
        } else {
            $PythonProbeError = $true
        }
    }

    # Check uv-managed Python in .setup\python if uv is available and no compatible Python was found yet.
    if (-not $PythonPath -and -not $PythonProbeError -and $UvStatus -eq 'Available') {
        $findEnv = New-IsolatedEnv @{
            'UV_NO_CACHE'           = '1'
            'UV_PYTHON_INSTALL_DIR' = $PythonInstallDir
            'UV_PYTHON_DOWNLOADS'   = 'never'
        }
        $managedFind = Invoke-BoundedProcess -FilePath $UvBin -Arguments @('python', 'find', '--managed-python', '--no-project', '3.13', '--no-python-downloads', '--no-config') -WorkingDirectory $Root -Environment $findEnv -TimeoutSeconds 20
        if ($managedFind.Started -and -not $managedFind.TimedOut -and $managedFind.ExitCode -eq 0) {
            $managedLines = @($managedFind.Stdout -split "`r?`n" | Where-Object { $_.Trim() -ne '' })
            if ($managedLines.Count -gt 0) {
                $managedCandidate = $managedLines[-1].Trim()
                $allowedPrefix = [System.IO.Path]::GetFullPath($PythonInstallDir).TrimEnd('\') + '\'
                $managedFull = [System.IO.Path]::GetFullPath($managedCandidate)
                if (-not $managedFull.StartsWith($allowedPrefix, [System.StringComparison]::OrdinalIgnoreCase)) {
                    Fail-Bootstrap $EXIT_FAILED 'uv selected Python outside the authorized managed directory.' 'uv 選到授權管理目錄以外的 Python。'
                }
                if ((Test-PythonCandidate $managedFull) -ne 0) {
                    Fail-Bootstrap $EXIT_FAILED 'The managed Python executable failed version verification.' '管理版 Python executable 未通過版本驗證。'
                }
                $PythonPath = $script:LastPythonResolved
                $PythonIdentity = $script:LastPythonIdentity
                $PythonStatus = 'Available'
            }
        } elseif (($managedFind.Stdout + $managedFind.Stderr) -notmatch 'No interpreter found for Python') {
            Fail-Bootstrap $EXIT_FAILED 'uv could not determine managed Python availability.' 'uv 無法確認管理版 Python 狀態。'
        }
    }

    if (-not $PythonPath -and $PythonProbeError) {
        Fail-Bootstrap $EXIT_FAILED 'A discovered Python executable could not be verified; it will not be treated as missing.' '找到 Python executable 但無法驗證；不會將其視為缺少。'
    }
    if (-not $PythonPath -and $PythonStatus -ne 'Incompatible') {
        $PythonStatus = 'Missing'
    }
}

$ManifestSnapshot = Get-ManifestSnapshot
if (-not $ManifestSnapshot) {
    Fail-Bootstrap $EXIT_FAILED 'Repository manifests cannot be safely inspected.' '無法安全檢查 Repository manifests。'
}

$RepositorySnapshot = ''
if ($PythonPath) {
    $RepositorySnapshot = Test-RepositoryWithPython $PythonPath
    if (-not $RepositorySnapshot) {
        Fail-Bootstrap $EXIT_FAILED 'Repository identity or version manifests are invalid or unsafe.' 'Repository 身分或版本 manifest 無效或不安全。'
    }
}

$SyncRequired = -not $CliReady

function Show-BootstrapPlan {
    Write-Bilingual -En "Bootstrap preflight ($PlatformLabelEn)" -Zh "Bootstrap 預檢（$PlatformLabelZh）"
    if ($RepositorySnapshot) {
        Write-Bilingual -En 'Repository: Validated' -Zh 'Repository：已驗證'
    } else {
        Write-Bilingual `
            -En 'Repository: Structure checked; full manifest validation pending Python availability' `
            -Zh 'Repository：目錄結構已檢查；完整 manifest 驗證待 Python 可用後進行'
    }
    Write-Bilingual -En "uv: $UvStatus" -Zh "uv：$UvStatus"
    Write-Bilingual -En "CLI Python (>=3.13): $PythonStatus" -Zh "CLI Python（>=3.13）：$PythonStatus"
    if ($CliReady) {
        Write-Bilingual -En 'CLI environment and entry points: Available' -Zh 'CLI 環境與入口：可用'
    } elseif ($SyncRequired) {
        Write-Bilingual -En 'CLI environment and locked dependencies: Require preparation' -Zh 'CLI 環境與鎖定依賴：需要準備'
    }
    if ($UvStatus -eq 'Missing') {
        Write-Bilingual `
            -En "  Prepare uv $UV_BOOTSTRAP_VERSION from the fixed Astral Windows x64 release; verify SHA-256; store under .setup\bootstrap-uv\." `
            -Zh "  從固定的 Astral Windows x64 發行版準備 uv $UV_BOOTSTRAP_VERSION、驗證 SHA-256，存於 .setup\bootstrap-uv\。"
    }
    if (-not $PythonPath) {
        Write-Bilingual `
            -En '  Download CPython 3.13 with uv into .setup\python\ (separate from apps\api\.venv).' `
            -Zh '  使用 uv 下載 CPython 3.13 至 .setup\python\（與 apps\api\.venv 分離）。'
    }
    if ($SyncRequired) {
        Write-Bilingual `
            -En '  Run uv sync --project tools\setup_cli --locked into tools\setup_cli\.venv.' `
            -Zh '  執行 uv sync --project tools\setup_cli --locked，目標為 tools\setup_cli\.venv。'
    }
    Write-Bilingual `
        -En 'No administrator elevation, Execution Policy change, or system PATH/registry modification is performed by Bootstrap.' `
        -Zh 'Bootstrap 不會提升系統管理員權限、不會變更 Execution Policy，也不會修改系統 PATH 或登錄檔。'
}

if ($CliReady) {
    if ($DryRun) {
        Show-BootstrapPlan
        Write-Bilingual -En 'CLI is ready; handing off to the read-only Wizard dry-run.' -Zh 'CLI 已就緒；交由既有唯讀 Wizard dry-run。'
    }
    Invoke-WizardHandoff -BasePython $PythonPath -BasePythonIdentity $PythonIdentity
}

Show-BootstrapPlan
if ($DryRun) {
    Fail-Bootstrap $EXIT_INCOMPLETE `
        'Dry-run only: Bootstrap is incomplete; no files, tools, or environments were changed.' `
        '唯讀預演：Bootstrap 尚未就緒；未變更檔案、工具或環境。'
}

$IsInteractive = if ($HOST_OVERRIDE_INTERACTIVE) {
    $HOST_OVERRIDE_INTERACTIVE -eq 'true'
} else {
    (-not [Console]::IsInputRedirected -and -not [Console]::IsOutputRedirected)
}
if (-not $IsInteractive) {
    Fail-Bootstrap $EXIT_INCOMPLETE `
        'Bootstrap requires an interactive terminal for authorization; no changes were made.' `
        'Bootstrap 授權需要互動終端；未執行任何變更。'
}

function Read-Consent {
    param([string]$PromptEn, [string]$PromptZh)
    $prompt = if ($Language -eq 'zh-TW') { "$PromptZh [y/N]: " } else { "$PromptEn [y/N]: " }
    [Console]::Out.Write($prompt)
    $answer = [Console]::In.ReadLine()
    if ($null -eq $answer) {
        return 2
    }
    $trimmed = $answer.Trim().ToLowerInvariant()
    if ($trimmed -in @('y', 'yes', '是')) {
        return 0
    }
    return 1
}

$consent = Read-Consent 'Approve this Bootstrap plan?' '是否授權這份 Bootstrap 計畫？'
if ($consent -ne 0) {
    Fail-Bootstrap $EXIT_CANCELLED 'Bootstrap plan was declined; no changes were made.' 'Bootstrap 計畫遭拒；未執行任何變更。'
}

if ($UvStatus -eq 'Missing') {
    $consent = Read-Consent `
        "Download the verified uv $UV_BOOTSTRAP_VERSION binary from Astral and place it in this repository's .setup directory?" `
        "是否從 Astral 下載已驗證的 uv $UV_BOOTSTRAP_VERSION，並放入 Repository 的 .setup 目錄？"
    if ($consent -ne 0) {
        Fail-Bootstrap $EXIT_CANCELLED 'Required uv preparation was declined; no changes were made.' '必要的 uv 準備遭拒；未執行任何變更。'
    }
}

if (-not $PythonPath) {
    $consent = Read-Consent `
        'Download CPython 3.13 with the verified uv executable into .setup\python\?' `
        '是否使用已驗證的 uv 將 CPython 3.13 下載至 .setup\python\？'
    if ($consent -ne 0) {
        Fail-Bootstrap $EXIT_CANCELLED 'Required Python preparation was declined; no changes were made.' '必要的 Python 準備遭拒；未執行任何變更。'
    }
}

if ($SyncRequired) {
    $consent = Read-Consent `
        'Synchronize the locked CLI dependencies into tools\setup_cli\.venv? This may download packages and reconcile this dedicated CLI environment.' `
        '是否將鎖定依賴同步至 tools\setup_cli\.venv？這會下載套件並調整專用 CLI 環境。'
    if ($consent -ne 0) {
        Fail-Bootstrap $EXIT_CANCELLED 'Required CLI synchronization was declined; no changes were made.' '必要的 CLI 同步遭拒；未執行任何變更。'
    }
}

# Re-check manifests and lockfile after authorization before any mutation.
$CurrentManifests = Get-ManifestSnapshot
$CurrentLock = Get-FileSha256 $Lockfile
if ($CurrentManifests -ne $ManifestSnapshot -or $CurrentLock -ne $LockSnapshot) {
    Fail-Bootstrap $EXIT_INCOMPLETE `
        'Repository manifests or lockfile changed during authorization; inspect and authorize a fresh run.' `
        '授權期間 Repository manifest 或 lockfile 已變更；請重新檢查並授權。'
}

function Find-BootstrapCurl {
    if ($HOST_OVERRIDE_CURL_PATH) {
        if (Test-SafeRegularFile $HOST_OVERRIDE_CURL_PATH) { return $HOST_OVERRIDE_CURL_PATH }
        return $null
    }
    $sysCurl = Join-Path (Join-Path $env:SystemRoot 'System32') 'curl.exe'
    if (Test-SafeRegularFile $sysCurl) {
        return $sysCurl
    }
    return (Find-ExecutableInSafePath 'curl.exe')
}

try {
    if ($UvStatus -eq 'Missing') {
        if (Test-Path -LiteralPath $UvManagedDir) {
            Fail-Bootstrap $EXIT_INCOMPLETE 'The uv destination appeared after preflight; nothing was overwritten.' 'uv 目的地在預檢後出現；未覆寫任何內容。'
        }
        $CurlExe = Find-BootstrapCurl
        if (-not $CurlExe) {
            Fail-Bootstrap $EXIT_INCOMPLETE 'Secure uv download prerequisite (curl.exe) is unavailable; install uv manually from the official Astral release.' '安全下載 uv 所需工具（curl.exe）不可用；請從 Astral 官方發行版手動準備 uv。'
        }
        $MutationStarted = $true
        if (-not (Test-Path -LiteralPath $SetupDir)) {
            New-Item -ItemType Directory -Path $SetupDir | Out-Null
            $SetupDirCreated = $true
        }
        if (-not (Test-SafeExistingDirectory $SetupDir)) {
            Fail-Bootstrap $EXIT_FAILED 'Repository .setup path became unsafe.' 'Repository 的 .setup 路徑變得不安全。'
        }
        $randHex = [System.Guid]::NewGuid().ToString('N')
        $TmpDir = Join-Path $SetupDir ".bootstrap-uv-download.$randHex"
        New-Item -ItemType Directory -Path $TmpDir | Out-Null

        $archivePath = Join-Path $TmpDir $UV_ARCHIVE_NAME
        $curlArgs = @(
            '-q', '--fail', '--location',
            '--proto', '=https', '--proto-redir', '=https', '--tlsv1.2',
            '--connect-timeout', '15', '--max-time', '1800',
            '--speed-limit', '1024', '--speed-time', '60',
            '--max-filesize', [string]$UV_MAX_BYTES,
            '--output', $archivePath,
            $UV_URL
        )
        $dl = Invoke-BoundedProcess -FilePath $CurlExe -Arguments $curlArgs -WorkingDirectory $Root -Environment (New-IsolatedEnv) -TimeoutSeconds 1805
        if ($dl.TimedOut -or $dl.ExitCode -eq 28) {
            Fail-Bootstrap $EXIT_FAILED 'The uv release download timed out. Check the network connection and rerun Bootstrap; no automatic retry was attempted.' 'uv 發行版下載逾時。請檢查網路連線後重新執行 Bootstrap；未自動重試。'
        }
        if (-not $dl.Started -or $dl.ExitCode -ne 0) {
            Fail-Bootstrap $EXIT_FAILED 'The verified uv release could not be downloaded.' '無法下載指定 uv 發行版。'
        }
        if ((Get-ManifestSnapshot) -ne $ManifestSnapshot) {
            Fail-Bootstrap $EXIT_INCOMPLETE 'Repository manifests changed during download; no later preparation was started.' '下載期間 Repository manifest 已變更；未繼續後續準備。'
        }
        $actualSha = Get-FileSha256 $archivePath
        if (-not $actualSha -or $actualSha -ne $UV_BOOTSTRAP_SHA256) {
            Fail-Bootstrap $EXIT_FAILED 'The uv archive checksum did not match; it was not installed.' 'uv 壓縮檔 checksum 不符；未安裝。'
        }

        Add-Type -AssemblyName System.IO.Compression.FileSystem
        $extractDir = Join-Path $TmpDir 'extracted'
        New-Item -ItemType Directory -Path $extractDir | Out-Null
        $allowedMembers = @('uv.exe', 'uvx.exe', 'uvw.exe')
        $seenMembers = New-Object 'System.Collections.Generic.HashSet[string]' ([System.StringComparer]::OrdinalIgnoreCase)
        $stagedUv = Join-Path $extractDir 'uv.exe'
        $zip = $null
        try {
            $zip = [System.IO.Compression.ZipFile]::OpenRead($archivePath)
            $uvEntry = $null
            foreach ($entry in $zip.Entries) {
                $name = $entry.FullName
                if (-not $name -or $name.Contains('/') -or $name.Contains('\') -or $name.Contains('..') -or $name.Contains(':')) {
                    Fail-Bootstrap $EXIT_FAILED 'The uv archive contains an unexpected path; it was not extracted.' 'uv 壓縮檔包含非預期路徑；未解壓。'
                }
                if ($name.ToLowerInvariant() -notin $allowedMembers) {
                    Fail-Bootstrap $EXIT_FAILED 'The uv archive contains an unexpected entry; it was not extracted.' 'uv 壓縮檔包含非預期項目；未解壓。'
                }
                if (-not $seenMembers.Add($name)) {
                    Fail-Bootstrap $EXIT_FAILED 'The uv archive contains duplicate members.' 'uv 壓縮檔含有重複項目。'
                }
                if ($name.Equals('uv.exe', [System.StringComparison]::OrdinalIgnoreCase)) {
                    $uvEntry = $entry
                }
            }
            if ($null -eq $uvEntry) {
                Fail-Bootstrap $EXIT_FAILED 'The expected uv.exe executable is missing from the archive.' '壓縮檔缺少預期的 uv.exe 執行檔。'
            }
            [System.IO.Compression.ZipFileExtensions]::ExtractToFile($uvEntry, $stagedUv, $false)
        } finally {
            if ($null -ne $zip) { $zip.Dispose() }
        }

        if (-not (Test-SafeRegularFile $stagedUv)) {
            Fail-Bootstrap $EXIT_FAILED 'The extracted uv executable could not be verified.' '無法驗證解壓後的 uv 執行檔。'
        }
        if (-not (Test-UvCapabilities $stagedUv)) {
            Fail-Bootstrap $EXIT_FAILED 'The downloaded uv did not pass its isolated capability checks.' '下載的 uv 未通過隔離功能檢查。'
        }
        if (-not (Test-UvVersionMatchesPin $stagedUv)) {
            Fail-Bootstrap $EXIT_FAILED 'The staged uv version did not match the pinned release.' '暫存 uv 版本與固定發行版不符。'
        }

        if (Test-Path -LiteralPath $UvManagedDir) {
            Fail-Bootstrap $EXIT_INCOMPLETE 'The uv destination appeared during download; nothing was overwritten.' '下載期間 uv 目的地已出現；未覆寫任何內容。'
        }
        New-Item -ItemType Directory -Path $UvManagedDir | Out-Null
        $UvDestCreated = $true
        Move-Item -LiteralPath $stagedUv -Destination $UvManagedBin
        $UvPublished = $true
        $UvBin = $UvManagedBin
        $UvHandOffDir = $UvManagedDir
        $UvStatus = 'Available'
    }

    if (-not $PythonPath) {
        $MutationStarted = $true
        if (-not (Test-Path -LiteralPath $SetupDir)) {
            New-Item -ItemType Directory -Path $SetupDir | Out-Null
            $SetupDirCreated = $true
        }
        if (-not (Test-SafeDirectoryOrMissing $PythonInstallDir)) {
            Fail-Bootstrap $EXIT_FAILED 'The managed Python directory is unsafe.' '管理版 Python 目錄不安全。'
        }
        $pyInstallEnv = New-IsolatedEnv @{
            'UV_PYTHON_INSTALL_DIR' = $PythonInstallDir
            'UV_PYTHON_BIN_DIR'     = (Join-Path $PythonInstallDir 'bin')
            'UV_PYTHON_INSTALL_BIN' = '1'
            'UV_PYTHON_DOWNLOADS'   = 'automatic'
            'UV_NO_CACHE'           = '1'
        }
        $pyInstall = Invoke-BoundedProcess -FilePath $UvBin -Arguments @('python', 'install', '3.13', '--no-config') -WorkingDirectory $Root -Environment $pyInstallEnv -TimeoutSeconds 3600
        if (-not $pyInstall.Started -or $pyInstall.TimedOut -or $pyInstall.ExitCode -ne 0) {
            Fail-Bootstrap $EXIT_FAILED 'Managed CPython 3.13 preparation failed.' '管理版 CPython 3.13 準備失敗。'
        }
        $pyFindEnv = New-IsolatedEnv @{
            'UV_PYTHON_INSTALL_DIR' = $PythonInstallDir
            'UV_PYTHON_DOWNLOADS'   = 'never'
            'UV_NO_CACHE'           = '1'
        }
        $pyFind = Invoke-BoundedProcess -FilePath $UvBin -Arguments @('python', 'find', '--managed-python', '--no-project', '3.13', '--no-python-downloads', '--no-config') -WorkingDirectory $Root -Environment $pyFindEnv -TimeoutSeconds 30
        if (-not $pyFind.Started -or $pyFind.TimedOut -or $pyFind.ExitCode -ne 0) {
            Fail-Bootstrap $EXIT_FAILED 'The prepared CPython 3.13 executable could not be located.' '無法定位已準備的 CPython 3.13 執行檔。'
        }
        $findLines = @($pyFind.Stdout -split "`r?`n" | Where-Object { $_.Trim() -ne '' })
        if ($findLines.Count -eq 0) {
            Fail-Bootstrap $EXIT_FAILED 'The prepared CPython 3.13 path is empty.' '已準備的 CPython 3.13 路徑為空。'
        }
        $installedPy = [System.IO.Path]::GetFullPath($findLines[-1].Trim())
        $allowedPrefix = [System.IO.Path]::GetFullPath($PythonInstallDir).TrimEnd('\') + '\'
        if (-not $installedPy.StartsWith($allowedPrefix, [System.StringComparison]::OrdinalIgnoreCase)) {
            Fail-Bootstrap $EXIT_FAILED 'uv selected Python outside the authorized managed directory.' 'uv 選到授權管理目錄以外的 Python。'
        }
        if ((Test-PythonCandidate $installedPy) -ne 0) {
            Fail-Bootstrap $EXIT_FAILED 'The prepared CPython 3.13 executable failed verification.' '已準備的 CPython 3.13 執行檔未通過驗證。'
        }
        $PythonPath = $script:LastPythonResolved
        $PythonIdentity = $script:LastPythonIdentity
        $RepositorySnapshot = Test-RepositoryWithPython $PythonPath
        if (-not $RepositorySnapshot) {
            Fail-Bootstrap $EXIT_FAILED 'Repository identity or version manifests are invalid or unsafe.' 'Repository 身分或版本 manifest 無效或不安全。'
        }
    }

    if ($SyncRequired) {
        $MutationStarted = $true
        if ((Get-ManifestSnapshot) -ne $ManifestSnapshot -or (Get-FileSha256 $Lockfile) -ne $LockSnapshot) {
            Fail-Bootstrap $EXIT_INCOMPLETE 'Repository manifests or lockfile changed before sync; no sync was started.' '同步前 Repository manifest 或 lockfile 已變更；未開始同步。'
        }
        $syncEnv = New-IsolatedEnv @{
            'UV_PROJECT_ENVIRONMENT' = $CliVenv
            'UV_PYTHON_DOWNLOADS'    = 'never'
            'UV_NO_CACHE'            = '1'
        }
        $syncRes = Invoke-BoundedProcess `
            -FilePath $UvBin `
            -Arguments @('sync', '--project', $CliDir, '--locked', '--no-python-downloads', '--no-config', '--python', $PythonPath) `
            -WorkingDirectory $Root `
            -Environment $syncEnv `
            -TimeoutSeconds 3600
        if (-not $syncRes.Started -or $syncRes.TimedOut -or $syncRes.ExitCode -ne 0) {
            Fail-Bootstrap $EXIT_FAILED 'Locked CLI dependency synchronization failed.' 'CLI 鎖定依賴同步失敗。'
        }
        if (-not (Test-SafeVenvLayout) -or (Test-CliVenvIdentity) -ne 0 -or (Test-CliRuntimeReady) -ne 0) {
            Fail-Bootstrap $EXIT_FAILED 'The synchronized CLI environment failed readiness verification.' '同步後的 CLI 環境未通過就緒驗證。'
        }
    }

    Invoke-WizardHandoff -BasePython $PythonPath -BasePythonIdentity $PythonIdentity
} finally {
    Cleanup-BootstrapTemp | Out-Null
}
