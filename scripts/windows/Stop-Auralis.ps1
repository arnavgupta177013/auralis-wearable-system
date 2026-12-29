<#
.SYNOPSIS
  Stop the Auralis gateway and website started by Start-Auralis.ps1.

.DESCRIPTION
  powershell -ExecutionPolicy Bypass -File scripts\windows\Stop-Auralis.ps1

  Stops the processes whose ids Start-Auralis.ps1 saved in .auralis-run, with their child processes. A gateway still
  listening on 127.0.0.1:8765 afterwards is stopped only when it is this application's (its command line runs
  auralis_backend); a website on 5173 only when it is this project's vite. Nothing else is touched. The gateway's data
  stays on disk (encrypted); stopping deletes nothing.
#>
[CmdletBinding()]
param()
. (Join-Path $PSScriptRoot 'AuralisCommon.ps1')

function Stop-Tree([int]$ProcessId, [string]$What, [int]$GraceSec = 0) {
    $p = Get-Process -Id $ProcessId -ErrorAction SilentlyContinue
    if (-not $p) { Write-Ok "$What was not running"; return }
    if ($GraceSec -gt 0) {
        # Closing the gateway's window first: Windows sends the console a close event, which the gateway handles
        # as a graceful stop (it closes the device link and the encrypted store). Forced only if it does not end.
        try { & taskkill.exe /PID $ProcessId /T 2>$null | Out-Null } catch { $null = $_ }
        $end = (Get-Date).AddSeconds($GraceSec)
        while ((Get-Date) -lt $end -and (Get-Process -Id $ProcessId -ErrorAction SilentlyContinue)) { Start-Sleep -Milliseconds 300 }
    }
    if (Get-Process -Id $ProcessId -ErrorAction SilentlyContinue) { try { & taskkill.exe /PID $ProcessId /T /F 2>$null | Out-Null } catch { $null = $_ } }
    Write-Ok "$What stopped (process $ProcessId and its children)"
}

function Stop-Listener([int]$Port, [string]$Pattern, [string]$What) {
    $conns = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue
    foreach ($c in $conns) {
        $proc = Get-CimInstance Win32_Process -Filter "ProcessId = $($c.OwningProcess)" -ErrorAction SilentlyContinue
        if ($proc -and $proc.CommandLine -and $proc.CommandLine -match $Pattern) {
            try { & taskkill.exe /PID $c.OwningProcess /T /F 2>$null | Out-Null } catch { $null = $_ }
            Write-Ok "$What on port $Port stopped (process $($c.OwningProcess))"
        } elseif ($proc) {
            Write-Warn2 "port $Port is used by another program ($($proc.Name)); left running"
        }
    }
}

Write-Step 'Stopping Auralis'
$gw = Get-SavedPid 'gateway'
if ($gw) { Stop-Tree $gw 'gateway' 12; Remove-SavedPid 'gateway' } else { Write-Ok 'no gateway started by Start-Auralis.ps1' }
$web = Get-SavedPid 'website'
if ($web) { Stop-Tree $web 'website'; Remove-SavedPid 'website' } else { Write-Ok 'no website started by Start-Auralis.ps1' }
Stop-Listener $Script:ApiPort 'auralis_backend' 'gateway'
Stop-Listener $Script:WebPort 'vite' 'website'
Write-Step 'Stopped'
