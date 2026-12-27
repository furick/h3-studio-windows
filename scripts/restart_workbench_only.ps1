#Requires -Version 5.1
<#
.SYNOPSIS
    Safely restart ONLY the 'WanGP 工作台' Servy service (127.0.0.1:7862).
    Aborts if Tela GPU is actively rendering; if Workbench reports a stuck job while
    Tela is idle, prompts before recovering and restarting. Leaves ComfyUI, WanGP,
    and Tela untouched. Must be run as Administrator.
#>
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

$identity  = [Security.Principal.WindowsIdentity]::GetCurrent()
$principal = New-Object Security.Principal.WindowsPrincipal($identity)
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    Write-Error 'Please run as Administrator (right-click run_restart_workbench_only_as_admin.cmd -> Run as administrator).'
    exit 1
}

$workbenchName = 'WanGP ' + [char]0x5DE5 + [char]0x4F5C + [char]0x53F0
$py            = 'D:\Projects\video_gen\wangp\venv\Scripts\python.exe'

Write-Output '[1/3] Checking Tela and WanGP Workbench status...'
$probeJson = & $py -c "
import json, urllib.request
op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
out = {'wb_active': None, 'tela_busy': False}
try:
    h = json.loads(op.open('http://127.0.0.1:7862/api/health', timeout=3).read().decode())
    out['wb_active'] = h.get('active')
except Exception as e:
    out['wb_err'] = str(e)
try:
    t = json.loads(op.open('http://127.0.0.1:8765/health', timeout=3).read().decode())
    out['tela_busy'] = bool((t.get('jobs_in_progress') or 0) > 0 or (t.get('jobs_queued') or 0) > 0)
except Exception as e:
    out['tela_err'] = str(e)
print(json.dumps(out))
"
$probe = $probeJson | ConvertFrom-Json
if ($probe.tela_busy) {
    Write-Error 'Tela GPU currently has an active/queued video job! Wait for it to finish and re-run.'
    exit 1
}
if ($probe.wb_active) {
    Write-Warning ("Workbench reports active job (" + $probe.wb_active + "), while Tela GPU is idle.")
    $ans = Read-Host 'Force restart WanGP Workbench to recover stuck task (completed clips & prompts are preserved)? [Y/N]'
    if ($ans -notmatch '^[Yy]') {
        Write-Output 'Cancelled by user.'
        exit 0
    }
} else {
    Write-Output '  Workbench & Tela queues: idle'
}

Import-Module 'D:\LocalAI\Servy\Servy.psm1' -Force

Write-Output '[2/3] Restarting WanGP Workbench...'
$s = Get-Service -Name $workbenchName -ErrorAction Stop
if ($s.Status -ne 'Stopped') {
    Stop-ServyService -Quiet -Name $workbenchName
    $deadline = (Get-Date).AddSeconds(60)
    while ((Get-Service -Name $workbenchName).Status -ne 'Stopped') {
        if ((Get-Date) -gt $deadline) { throw 'Timed out stopping WanGP Workbench.' }
        Start-Sleep -Milliseconds 500
    }
}
Start-ServyService -Quiet -Name $workbenchName
$deadline = (Get-Date).AddSeconds(60)
while ((Get-Service -Name $workbenchName).Status -ne 'Running') {
    if ((Get-Date) -gt $deadline) { throw 'Timed out starting WanGP Workbench.' }
    Start-Sleep -Milliseconds 500
}

Write-Output '[3/3] Waiting 3s and verifying...'
Start-Sleep -Seconds 3
$after = Get-Service -Name $workbenchName
Write-Output ("  SERVICE: " + $after.Name + " -> " + $after.Status)
Write-Output 'WORKBENCH_ONLY_RESTART_OK'
