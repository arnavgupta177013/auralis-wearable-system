<#
.SYNOPSIS
  Check the Auralis installation and the running services, and list the USB serial ports.

.DESCRIPTION
  powershell -ExecutionPolicy Bypass -File scripts\windows\Check-Auralis.ps1          # everything
  powershell -ExecutionPolicy Bypass -File scripts\windows\Check-Auralis.ps1 -Ports   # only the USB serial ports

  Read-only: it starts, stops, opens and changes nothing (listing ports opens none of them). Exit code 0 when the
  services that should be running answer, 1 otherwise.
#>
[CmdletBinding()]
param([switch]$Ports)
. (Join-Path $PSScriptRoot 'AuralisCommon.ps1')

function Show-Ports {
    Write-Step 'USB serial ports (the XIAO ESP32-C3 has USB vendor 303A)'
    $listed = $false
    if (Test-Path $Script:VenvPy) {
        # pyserial's own list, the one the gateway uses (VID, PID, serial number, description).
        $code = 'import serial.tools.list_ports as L' + "`n" + 'for p in sorted(L.comports(), key=lambda p: p.device):' + "`n" + '    print("%s|%s|%s|%s|%s" % (p.device, "%04X" % p.vid if p.vid is not None else "", "%04X" % p.pid if p.pid is not None else "", p.serial_number or "", p.description or ""))'
        try {
            $lines = & $Script:VenvPy -c $code 2>$null
            if ($LASTEXITCODE -eq 0) {
                $listed = $true
                if (-not $lines) { Write-Warn2 'no serial port is listed. Check the cable: some USB cables only charge.' }
                foreach ($l in $lines) {
                    $f = ([string]$l).Split('|')
                    $tag = ''
                    if ($f[1] -eq '303A') { $tag = '  <- Espressif (XIAO ESP32-C3)' }
                    Write-Host ("    {0,-8} VID {1,-4} PID {2,-4} SN {3,-14} {4}{5}" -f $f[0], $f[1], $f[2], $f[3], $f[4], $tag)
                }
            }
        } catch { $listed = $false }
    }
    if (-not $listed) {
        # Without the gateway's environment: the operating system's list.
        Get-CimInstance Win32_PnPEntity -Filter "PNPClass = 'Ports'" -ErrorAction SilentlyContinue | ForEach-Object {
            $tag = ''
            if ($_.DeviceID -match 'VID_303A') { $tag = '  <- Espressif (XIAO ESP32-C3)' }
            Write-Host "    $($_.Name)$tag"
        }
    }
    Write-Host '    A serial monitor (Arduino IDE, arduino-cli monitor, PuTTY) holding the port keeps the gateway out: close it.'
}

if ($Ports) { Show-Ports; exit 0 }

$problems = 0
Write-Step "Installation ($($Script:Root))"
if (Test-Path $Script:VenvPy) {
    $v = & $Script:VenvPy -c "import sys; print('%d.%d.%d' % sys.version_info[:3])"
    Write-Ok "gateway environment, Python $v"
    try { & $Script:VenvPy -c "import serial" 2>$null; if ($LASTEXITCODE -eq 0) { Write-Ok 'pyserial installed (USB bench link)' } else { Write-Warn2 'pyserial missing: bench mode will refuse to start (Setup-Auralis.ps1)' } } catch { Write-Warn2 'pyserial missing: bench mode will refuse to start (Setup-Auralis.ps1)' }
} else { Write-Bad 'gateway environment missing (Setup-Auralis.ps1)'; $problems++ }
if (Get-CommandPath 'node') { Write-Ok "Node.js $(& node -v)" } else { Write-Bad 'Node.js missing'; $problems++ }
if (Test-Path (Join-Path $Script:Dashboard 'node_modules')) { Write-Ok 'website dependencies installed' } else { Write-Bad 'website dependencies missing (Setup-Auralis.ps1)'; $problems++ }
if (Test-Path (Join-Path $Script:Dashboard 'dist\index.html')) { Write-Ok 'website built (software\dashboard\dist)' } else { Write-Warn2 'website not built yet (Start-Auralis.ps1 builds it)' }
try { $local = Read-LocalSettings; $m = 'research'; if ($local.ContainsKey('AURALIS_MODE')) { $m = $local['AURALIS_MODE'] }; Write-Ok "local settings: mode $m" } catch { Write-Bad $_.Exception.Message; $problems++ }
$tc = $null
if ($env:LOCALAPPDATA) { $tc = Join-Path $env:LOCALAPPDATA 'auralis-toolchain\arduino-cli\1.6.0\arduino-cli.exe' }
if ($tc -and (Test-Path $tc)) { Write-Ok 'firmware toolchain present' } else { Write-Warn2 'firmware toolchain not installed (Setup-Auralis.ps1 -Toolchain); only needed to build firmware' }

Write-Step 'Services'
$live = Get-Http "$($Script:ApiUrl)/health/live"
if ($live.Status -eq 200) {
    Write-Ok "gateway answers on $($Script:ApiUrl)"
    $ready = Get-Http "$($Script:ApiUrl)/health/ready"
    try {
        $body = ConvertFrom-Json $ready.Body
        Write-Ok "gateway status: $($body.status)"
        foreach ($c in $body.components) {
            if ($c.required -or $c.name -eq 'ble_transport') {
                $state = ''
                if ($c.PSObject.Properties.Name -contains 'state' -and $c.state) { $state = " ($($c.state))" }
                Write-Host ("    {0,-22} {1}{2}" -f $c.name, $c.status, $state)
            }
        }
        if ($body.status -ne 'ready') { $problems++ }
    } catch { Write-Warn2 'readiness details could not be read' }
} else { Write-Warn2 "gateway not running on $($Script:ApiUrl) (Start-Auralis.ps1)" }
$site = Get-Http "$($Script:WebUrl)/"
if ($site.Status -eq 200) { Write-Ok "website answers on $($Script:WebUrl)" } else { Write-Warn2 "website not running on $($Script:WebUrl) (Start-Auralis.ps1)" }
if ((Get-SavedPid 'gateway') -and $live.Status -ne 200) { Write-Bad 'Start-Auralis.ps1 started a gateway that no longer answers: read its window'; $problems++ }
if ((Get-SavedPid 'website') -and $site.Status -ne 200) { Write-Bad "Start-Auralis.ps1 started a website that no longer answers: see .auralis-run\website.log"; $problems++ }

Show-Ports
if ($problems -gt 0) { Write-Step "$problems problem(s) found"; exit 1 }
Write-Step 'No problem found'
exit 0
