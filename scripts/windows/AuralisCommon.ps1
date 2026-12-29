# Shared helpers of the Auralis Windows scripts (dot-sourced; not run on its own).
# Windows PowerShell 5.1 compatible. No secrets, credentials, COM ports or absolute paths are kept here: everything is
# found relative to this file, and the optional local settings live in auralis.local.env next to it (not committed).

Set-StrictMode -Version 2.0
$ErrorActionPreference = 'Stop'

$Script:Root      = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
$Script:Backend   = Join-Path $Script:Root 'software\backend'
$Script:Dashboard = Join-Path $Script:Root 'software\dashboard'
$Script:RunDir    = Join-Path $Script:Root '.auralis-run'
$Script:VenvPy    = Join-Path $Script:Backend '.venv\Scripts\python.exe'
$Script:ApiPort   = 8765          # the gateway's loopback port (ADR-B05); the website is built for it
$Script:WebPort   = 5173          # the page must be served on 127.0.0.1:5173 (cookie host and CORS origin)
$Script:ApiUrl    = "http://127.0.0.1:$($Script:ApiPort)"
$Script:WebUrl    = "http://127.0.0.1:$($Script:WebPort)"
$Script:LocalEnv  = Join-Path $PSScriptRoot 'auralis.local.env'

function Write-Step([string]$Text) { Write-Host "==> $Text" -ForegroundColor Cyan }
function Write-Ok([string]$Text)   { Write-Host "    OK  $Text" -ForegroundColor Green }
function Write-Warn2([string]$Text) { Write-Host "    !!  $Text" -ForegroundColor Yellow }
function Write-Bad([string]$Text)  { Write-Host "    XX  $Text" -ForegroundColor Red }

# Keys auralis.local.env may set. Anything else in the file is refused, so it cannot carry other settings by accident.
$Script:LocalKeys = @('AURALIS_MODE', 'AURALIS_BACKEND_BENCH_USB_SERIAL_PORT', 'AURALIS_BACKEND_LOG_LEVEL')

function Read-LocalSettings {
    $values = @{}
    if (-not (Test-Path $Script:LocalEnv)) { return $values }
    $n = 0
    foreach ($line in Get-Content -LiteralPath $Script:LocalEnv) {
        $n++
        $t = $line.Trim()
        if ($t -eq '' -or $t.StartsWith('#')) { continue }
        $i = $t.IndexOf('=')
        if ($i -lt 1) { throw "auralis.local.env line ${n}: expected KEY=VALUE" }
        $k = $t.Substring(0, $i).Trim(); $v = $t.Substring($i + 1).Trim()
        if ($Script:LocalKeys -notcontains $k) { throw "auralis.local.env line ${n}: '$k' is not a setting these scripts accept ($($Script:LocalKeys -join ', '))" }
        $values[$k] = $v
    }
    return $values
}

function Test-PortListening([int]$Port) {
    try {
        $c = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue
        return [bool]$c
    } catch {
        $out = netstat -ano | Select-String -Pattern "127\.0\.0\.1:$Port\s+.*LISTENING|0\.0\.0\.0:$Port\s+.*LISTENING"
        return [bool]$out
    }
}

function Get-Http([string]$Url, [int]$TimeoutSec = 3) {
    # Returns @{ Status = <int or 0>; Body = <string> } and never throws.
    try {
        $r = Invoke-WebRequest -Uri $Url -UseBasicParsing -TimeoutSec $TimeoutSec
        return @{ Status = [int]$r.StatusCode; Body = [string]$r.Content }
    } catch {
        # A refused connection has no Response property (strict mode would throw on it); an HTTP error has one.
        $code = 0
        $ex = $_.Exception
        if ($ex.PSObject.Properties.Name -contains 'Response' -and $null -ne $ex.Response) {
            try { $code = [int]$ex.Response.StatusCode } catch { $code = 0 }
        }
        return @{ Status = $code; Body = '' }
    }
}

function Save-Pid([string]$Name, [int]$ProcessId) {
    if (-not (Test-Path $Script:RunDir)) { New-Item -ItemType Directory -Path $Script:RunDir | Out-Null }
    Set-Content -LiteralPath (Join-Path $Script:RunDir "$Name.pid") -Value $ProcessId -Encoding ASCII
}

function Get-SavedPid([string]$Name) {
    $f = Join-Path $Script:RunDir "$Name.pid"
    if (-not (Test-Path $f)) { return $null }
    $raw = (Get-Content -LiteralPath $f -TotalCount 1)
    $value = 0
    if ([int]::TryParse([string]$raw, [ref]$value)) { return $value }
    return $null
}

function Remove-SavedPid([string]$Name) {
    $f = Join-Path $Script:RunDir "$Name.pid"
    if (Test-Path $f) { Remove-Item -LiteralPath $f -Force }
}

function Get-CommandPath([string]$Name) {
    $c = Get-Command $Name -ErrorAction SilentlyContinue
    if ($c) { return $c.Source }
    return $null
}
