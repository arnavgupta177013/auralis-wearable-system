<#
.SYNOPSIS
  One-time setup of the Auralis application on this Windows computer: the gateway's Python environment, the website's
  dependencies and build, and the local settings file. Optionally the firmware toolchain (-Toolchain).

.DESCRIPTION
  Run from any folder:
    powershell -ExecutionPolicy Bypass -File scripts\windows\Setup-Auralis.ps1
    powershell -ExecutionPolicy Bypass -File scripts\windows\Setup-Auralis.ps1 -Toolchain   # also arduino-cli + esp32 core

  Needs Python 3.11 (the py launcher) and Node.js 22.22 or later, or 24 or later. It installs the gateway's pinned, hash-checked
  dependencies (requirements\development.txt and requirements\bench.txt) into software\backend\.venv, runs npm ci and
  npm run build in software\dashboard, and creates scripts\windows\auralis.local.env from auralis.env.example if it
  does not exist. It never flashes firmware, never changes board_config.h and never stores a secret.
#>
[CmdletBinding()]
param(
    [switch]$Toolchain,
    [switch]$SkipBuild
)
. (Join-Path $PSScriptRoot 'AuralisCommon.ps1')

Write-Step "Auralis setup in $($Script:Root)"

# ---------------------------------------------------------------------------------------------- prerequisites
$py = Get-CommandPath 'py'
if (-not $py) { Write-Bad 'The Python launcher (py) was not found. Install Python 3.11 from python.org (tick "py launcher").'; exit 1 }
$pyVersion = $null
try { $pyVersion = (& py -3.11 -c "import sys; print('%d.%d' % sys.version_info[:2])" 2>$null) } catch { $pyVersion = $null }
if ($pyVersion -ne '3.11') { Write-Bad 'Python 3.11 is required (py -3.11). Install it from python.org.'; exit 1 }
Write-Ok "Python $pyVersion"
$node = Get-CommandPath 'node'
if (-not $node) { Write-Bad 'Node.js was not found. Install Node.js 24 LTS (or 22.22 or later) from nodejs.org.'; exit 1 }
# The website's tools need Node 22 from 22.22, or 24 or later (software\dashboard\README.md).
$nodeVer = ((& node -p "process.versions.node").Trim()).Split('.')
$nodeMajor = [int]$nodeVer[0]; $nodeMinor = [int]$nodeVer[1]
if (-not (($nodeMajor -eq 22 -and $nodeMinor -ge 22) -or $nodeMajor -ge 24)) { Write-Bad "Node.js 22.22 or later, or 24 or later, is required (found $($nodeVer -join '.'))."; exit 1 }
Write-Ok "Node.js $(& node -v)"
if (-not (Get-CommandPath 'npm.cmd')) { Write-Bad 'npm was not found next to Node.js.'; exit 1 }

# ---------------------------------------------------------------------------------------------- gateway (Python)
Write-Step 'Gateway: Python environment (software\backend\.venv)'
Push-Location $Script:Backend
try {
    if (-not (Test-Path $Script:VenvPy)) {
        & py -3.11 -m venv .venv
        if ($LASTEXITCODE -ne 0) { throw 'creating the virtual environment failed' }
    }
    & $Script:VenvPy -m pip install --require-hashes --no-deps -r requirements\development.txt
    if ($LASTEXITCODE -ne 0) { throw 'installing requirements\development.txt failed' }
    & $Script:VenvPy -m pip install --require-hashes --no-deps -r requirements\bench.txt
    if ($LASTEXITCODE -ne 0) { throw 'installing requirements\bench.txt (pyserial) failed' }
    & $Script:VenvPy -m pip install --no-deps --no-build-isolation -e ..\ble-reference-client -e .
    if ($LASTEXITCODE -ne 0) { throw 'installing the gateway and the BLE reference client failed' }
    & $Script:VenvPy -m pip check
    if ($LASTEXITCODE -ne 0) { throw 'pip check found a dependency problem' }
    Write-Ok 'gateway installed'
} finally { Pop-Location }

# ---------------------------------------------------------------------------------------------- website (Node)
Write-Step 'Website: dependencies and build (software\dashboard)'
Push-Location $Script:Dashboard
try {
    & npm.cmd ci
    if ($LASTEXITCODE -ne 0) { throw 'npm ci failed' }
    if (-not $SkipBuild) {
        & npm.cmd run build
        if ($LASTEXITCODE -ne 0) { throw 'npm run build failed' }
        Write-Ok 'website built into software\dashboard\dist'
    }
} finally { Pop-Location }

# ---------------------------------------------------------------------------------------------- local settings
if (-not (Test-Path $Script:LocalEnv)) {
    Copy-Item -LiteralPath (Join-Path $PSScriptRoot 'auralis.env.example') -Destination $Script:LocalEnv
    Write-Ok 'created scripts\windows\auralis.local.env (AURALIS_MODE=research); edit it to change the default mode'
} else {
    $null = Read-LocalSettings   # refuses a malformed file now rather than at start
    Write-Ok 'scripts\windows\auralis.local.env kept as it is'
}

# ---------------------------------------------------------------------------------------------- firmware toolchain
if ($Toolchain -and -not $env:LOCALAPPDATA) { Write-Bad 'LOCALAPPDATA is not set; the firmware toolchain cannot be placed.'; exit 1 }
if ($Toolchain) {
    Write-Step 'Firmware toolchain: arduino-cli 1.6.0 and the esp32 core 3.1.3 (%LOCALAPPDATA%\auralis-toolchain)'
    $tc = Join-Path $env:LOCALAPPDATA 'auralis-toolchain'
    $cliDir = Join-Path $tc 'arduino-cli\1.6.0'
    $cli = Join-Path $cliDir 'arduino-cli.exe'
    if (-not (Test-Path $cli)) {
        New-Item -ItemType Directory -Force -Path $cliDir | Out-Null
        $zip = Join-Path $tc 'arduino-cli.zip'
        Invoke-WebRequest -UseBasicParsing 'https://github.com/arduino/arduino-cli/releases/download/v1.6.0/arduino-cli_1.6.0_Windows_64bit.zip' -OutFile $zip
        Expand-Archive -LiteralPath $zip -DestinationPath $cliDir -Force
    }
    $cfg = Join-Path $tc 'arduino-cli.yaml'
    if (-not (Test-Path $cfg)) {
        @(
            'board_manager:',
            '  additional_urls:',
            '    - https://espressif.github.io/arduino-esp32/package_esp32_index.json',
            'directories:',
            "  data: $tc\data",
            "  downloads: $tc\downloads",
            "  user: $tc\user"
        ) | Set-Content -LiteralPath $cfg -Encoding ASCII
    }
    & $cli --config-file $cfg core update-index
    & $cli --config-file $cfg core install esp32:esp32@3.1.3
    if ($LASTEXITCODE -ne 0) { throw 'installing the esp32 core failed' }
    Write-Ok 'firmware toolchain ready (firmware_build.py finds it by itself)'
}

Write-Step 'Setup complete'
Write-Host '    Start the application:  powershell -ExecutionPolicy Bypass -File scripts\windows\Start-Auralis.ps1'
Write-Host '    Bench (USB wearable):   powershell -ExecutionPolicy Bypass -File scripts\windows\Start-Auralis.ps1 -Mode Bench'
Write-Host '    Firmware is built and flashed separately, by you: documentation\setup-guides\usb-bench-link.md'
