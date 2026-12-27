param(
    [string]$Python = "",
    [string]$TargetTriple = ""
)

$ErrorActionPreference = "Stop"
$desktopDir = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$repoRoot = (Resolve-Path (Join-Path $desktopDir "..\..")).Path
$venvPython = Join-Path $repoRoot ".venv\Scripts\python.exe"
if (-not $Python) {
    if (Test-Path $venvPython) { $Python = $venvPython } else { $Python = "py" }
}
if (-not $TargetTriple) {
    if ($env:TAURI_ENV_TARGET_TRIPLE) {
        $TargetTriple = $env:TAURI_ENV_TARGET_TRIPLE
    } elseif ($env:PROCESSOR_ARCHITECTURE -eq "ARM64") {
        $TargetTriple = "aarch64-pc-windows-msvc"
    } else {
        $TargetTriple = "x86_64-pc-windows-msvc"
    }
}

$binariesDir = Join-Path $desktopDir "src-tauri\binaries"
New-Item -ItemType Directory -Force -Path $binariesDir | Out-Null
$buildDir = Join-Path $desktopDir "src-tauri\.sidecar-build"
New-Item -ItemType Directory -Force -Path $buildDir | Out-Null
$entry = Join-Path $PSScriptRoot "sidecar_entry.py"

$pyInstallerArgs = @(
    "--noconfirm",
    "--clean",
    "--onefile",
    "--name", "ccwerner-sidecar",
    "--distpath", $buildDir,
    "--workpath", (Join-Path $buildDir "work"),
    "--specpath", $buildDir,
    "--collect-all", "ccwerner",
    "--collect-all", "langchain",
    "--collect-all", "langchain_core",
    "--collect-all", "langchain_openai",
    "--collect-all", "langgraph",
    "--collect-all", "langgraph_checkpoint",
    "--collect-all", "langgraph_checkpoint_sqlite",
    "--collect-all", "langsmith",
    "--collect-all", "keyring",
    "--collect-all", "pypdf",
    "--collect-all", "docx",
    "--collect-all", "openpyxl",
    "--collect-all", "pptx",
    "--copy-metadata", "ccwerner",
    "--hidden-import", "ccwerner.extensions.worker",
    "--hidden-import", "ccwerner.sidecar.__main__",
    $entry
)

Write-Host "Building CCWerner sidecar with $Python ..."
if ($Python -eq "py") {
    & py -3.13 -m PyInstaller --version *> $null
    if ($LASTEXITCODE -ne 0) {
        & py -3.13 -m pip install pyinstaller
        if ($LASTEXITCODE -ne 0) { throw "Could not install PyInstaller" }
    }
    & py -3.13 -m PyInstaller @pyInstallerArgs
} else {
    & $Python -m PyInstaller --version *> $null
    if ($LASTEXITCODE -ne 0) {
        & $Python -m pip install pyinstaller
        if ($LASTEXITCODE -ne 0) { throw "Could not install PyInstaller" }
    }
    & $Python -m PyInstaller @pyInstallerArgs
}
if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed with exit code $LASTEXITCODE" }

$built = Join-Path $buildDir "ccwerner-sidecar.exe"
if (-not (Test-Path $built)) { throw "PyInstaller did not produce $built" }
$target = Join-Path $binariesDir "ccwerner-sidecar-$TargetTriple.exe"
Copy-Item -Force $built $target
Write-Host "Sidecar ready: $target"
