<#
.SYNOPSIS
  Start the Auralis application: the local gateway and the website, then open the website in the browser.

.DESCRIPTION
  powershell -ExecutionPolicy Bypass -File scripts\windows\Start-Auralis.ps1               # mode from auralis.local.env
  powershell -ExecutionPolicy Bypass -File scripts\windows\Start-Auralis.ps1 -Mode Bench   # USB wearable, test fixtures only
  powershell -ExecutionPolicy Bypass -File scripts\windows\Start-Auralis.ps1 -Mode Demo    # website only, synthetic data

  Modes:
    Research  the normal research application. The gateway runs with its security and ethics restrictions: no physical
              device collection (PHYSICAL_COLLECTION_AUTHORISED is False).
    Bench     the USB bench link: the gateway probes the wearable's USB serial port and admits only the diagnostic bench
              firmware. BENCH ONLY: connect test fixtures, never a person. Records are labelled bench data.
    Demo      only the website. Choose "Explore the demonstration" on its sign-in page; every screen is labelled
              simulated, and nothing comes from a gateway.

  The gateway opens in its own window: keep it open. It prints the one-time enrolment code that the sign-in page asks
  for. Stop everything with Stop-Auralis.ps1. Firmware is never flashed by this script.
#>
[CmdletBinding()]
param(
    [ValidateSet('Research', 'Bench', 'Demo')]
    [string]$Mode,
    [switch]$NoBrowser,
    [int]$TimeoutSec = 90
)
. (Join-Path $PSScriptRoot 'AuralisCommon.ps1')

# ---------------------------------------------------------------------------------------------- configuration
$local = Read-LocalSettings
if (-not $Mode) {
    $Mode = 'Research'
    if ($local.ContainsKey('AURALIS_MODE')) {
        switch ($local['AURALIS_MODE'].ToLowerInvariant()) {
            'research' { $Mode = 'Research' }
            'bench'    { $Mode = 'Bench' }
            'demo'     { $Mode = 'Demo' }
            default    { Write-Bad "auralis.local.env: AURALIS_MODE must be research, bench or demo, not '$($local['AURALIS_MODE'])'"; exit 1 }
        }
    }
}
Write-Step "Starting Auralis ($Mode mode)"

if ($local.ContainsKey('AURALIS_BACKEND_BENCH_USB_SERIAL_PORT') -and $Mode -ne 'Bench') {
    Write-Warn2 'auralis.local.env names a COM port; it is used only in bench mode'
}
if ($Mode -eq 'Bench' -and $local.ContainsKey('AURALIS_BACKEND_BENCH_USB_SERIAL_PORT')) {
    $port = $local['AURALIS_BACKEND_BENCH_USB_SERIAL_PORT']
    if ($port -notmatch '^\S{1,64}$') { Write-Bad "auralis.local.env: AURALIS_BACKEND_BENCH_USB_SERIAL_PORT '$port' is not a port name"; exit 1 }
}

if ($Mode -ne 'Demo' -and -not (Test-Path $Script:VenvPy)) { Write-Bad 'The gateway is not set up. Run Setup-Auralis.ps1 first.'; exit 1 }
if (-not (Test-Path (Join-Path $Script:Dashboard 'node_modules'))) { Write-Bad 'The website is not set up. Run Setup-Auralis.ps1 first.'; exit 1 }
if (-not (Test-Path (Join-Path $Script:Dashboard 'dist\index.html'))) {
    Write-Step 'Building the website (first start)'
    Push-Location $Script:Dashboard
    try { & npm.cmd run build; if ($LASTEXITCODE -ne 0) { throw 'npm run build failed' } } finally { Pop-Location }
}
if ($Mode -ne 'Demo' -and (Test-PortListening $Script:ApiPort)) { Write-Bad "Port $($Script:ApiPort) is in use: the gateway may already run. Stop-Auralis.ps1 stops it."; exit 1 }
if (Test-PortListening $Script:WebPort) { Write-Bad "Port $($Script:WebPort) is in use: the website may already run. Stop-Auralis.ps1 stops it."; exit 1 }

# ---------------------------------------------------------------------------------------------- gateway
if ($Mode -ne 'Demo') {
    Write-Step 'Starting the gateway (its own window; enrolment codes appear there)'
    # Settings for the gateway process only: inherited by the window started below, never written to a file.
    $env:AURALIS_BACKEND_STORAGE_ENABLED = 'true'
    $env:AURALIS_BACKEND_CORS_ALLOWED_ORIGINS = "[`"$($Script:WebUrl)`"]"
    if ($local.ContainsKey('AURALIS_BACKEND_LOG_LEVEL')) { $env:AURALIS_BACKEND_LOG_LEVEL = $local['AURALIS_BACKEND_LOG_LEVEL'] }
    if ($Mode -eq 'Bench') {
        $env:AURALIS_BACKEND_BENCH_USB_SERIAL = 'true'
        if ($local.ContainsKey('AURALIS_BACKEND_BENCH_USB_SERIAL_PORT')) { $env:AURALIS_BACKEND_BENCH_USB_SERIAL_PORT = $local['AURALIS_BACKEND_BENCH_USB_SERIAL_PORT'] }
        else { Remove-Item Env:\AURALIS_BACKEND_BENCH_USB_SERIAL_PORT -ErrorAction SilentlyContinue }
        Write-Warn2 'BENCH MODE: test fixtures only (resistors, a reflective target). Never connect a person.'
    } else {
        Remove-Item Env:\AURALIS_BACKEND_BENCH_USB_SERIAL -ErrorAction SilentlyContinue
        Remove-Item Env:\AURALIS_BACKEND_BENCH_USB_SERIAL_PORT -ErrorAction SilentlyContinue
    }
    $title = "Auralis gateway ($Mode)"
    # Single quotes in a folder name are doubled so the command line stays one literal path.
    $backendLit = $Script:Backend.Replace("'", "''")
    $pyLit = $Script:VenvPy.Replace("'", "''")
    $cmd = "`$Host.UI.RawUI.WindowTitle = '$title'; Set-Location -LiteralPath '$backendLit'; & '$pyLit' -m auralis_backend serve; Write-Host ''; Write-Host 'The gateway has stopped. Close this window.'"
    $gw = Start-Process -FilePath 'powershell.exe' -ArgumentList @('-NoExit', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-Command', $cmd) -PassThru
    Save-Pid 'gateway' $gw.Id
}

# ---------------------------------------------------------------------------------------------- website
Write-Step "Starting the website on $($Script:WebUrl)"
$webLog = Join-Path $Script:RunDir 'website.log'
if (-not (Test-Path $Script:RunDir)) { New-Item -ItemType Directory -Path $Script:RunDir | Out-Null }
$web = Start-Process -FilePath 'cmd.exe' -ArgumentList @('/c', "npm.cmd run start > `"$webLog`" 2>&1") -WorkingDirectory $Script:Dashboard -WindowStyle Hidden -PassThru
Save-Pid 'website' $web.Id

# ---------------------------------------------------------------------------------------------- readiness
$deadline = (Get-Date).AddSeconds($TimeoutSec)
$gatewayReady = ($Mode -eq 'Demo')
$siteReady = $false
while ((Get-Date) -lt $deadline -and -not ($gatewayReady -and $siteReady)) {
    if (-not $gatewayReady) {
        $r = Get-Http "$($Script:ApiUrl)/health/ready"
        if ($r.Status -eq 200) { $gatewayReady = $true; Write-Ok 'gateway ready' }
    }
    if (-not $siteReady) {
        $s = Get-Http "$($Script:WebUrl)/"
        if ($s.Status -eq 200) { $siteReady = $true; Write-Ok 'website ready' }
    }
    if (-not ($gatewayReady -and $siteReady)) { Start-Sleep -Milliseconds 700 }
}
if (-not $gatewayReady) { Write-Bad "The gateway did not become ready within $TimeoutSec s. Read its window for the reason (for example a missing dependency or a refused setting)."; exit 1 }
if (-not $siteReady) { Write-Bad "The website did not start within $TimeoutSec s. See $webLog."; exit 1 }

if ($Mode -ne 'Demo') {
    $ready = Get-Http "$($Script:ApiUrl)/health/ready"
    try {
        $transport = (ConvertFrom-Json $ready.Body).components | Where-Object { $_.name -eq 'ble_transport' } | Select-Object -First 1
        if ($transport) { Write-Ok "device link: $($transport.state)" }
        if ($Mode -eq 'Bench' -and $transport.state -ne 'usb_serial_bench') { Write-Warn2 'The gateway is not running the USB bench link; read its window.' }
    } catch { Write-Warn2 'could not read the gateway readiness details' }
}

$target = "$($Script:WebUrl)/#/sign-in"
Write-Step 'Auralis is running'
Write-Host "    Website:  $target"
if ($Mode -ne 'Demo') {
    Write-Host '    Sign in:  press "Request a code", then type the code shown in the gateway window.'
    Write-Host '    Consent:  agree to "Store what the wearable sends" before connecting the wearable.'
}
if ($Mode -eq 'Bench') {
    Write-Host '    Wearable: plug in the USB data cable, close any serial monitor, open Device, Scan USB Ports, Connect Device.'
}
if ($Mode -eq 'Demo') { Write-Host '    Demo:     choose "Explore the demonstration" on the sign-in page.' }
Write-Host '    Stop:     powershell -ExecutionPolicy Bypass -File scripts\windows\Stop-Auralis.ps1'
if (-not $NoBrowser) { Start-Process $target }
exit 0
