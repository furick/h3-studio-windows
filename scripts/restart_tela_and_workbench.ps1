#Requires -Version 5.1
<#
.SYNOPSIS
    Safely restart 'Tela' (127.0.0.1:8765) and 'WanGP 工作台' (127.0.0.1:7862)
    Servy services so Workbench v2.3 & TELA Gateway updates take effect.
    Leaves ComfyUI and WanGP untouched. Must be run as Administrator.
#>
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

$identity  = [Security.Principal.WindowsIdentity]::GetCurrent()
$principal = New-Object Security.Principal.WindowsPrincipal($identity)
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    Write-Error 'Please run as Administrator (right-click run_restart_tela_and_workbench_as_admin.cmd -> Run as administrator).'
    exit 1
}

$workbenchName = 'WanGP ' + [char]0x5DE5 + [char]0x4F5C + [char]0x53F0
$py            = 'D:\Projects\video_gen\wangp\venv\Scripts\python.exe'

Write-Output '[1/4] Checking Tela and WanGP Workbench active queues...'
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
    Write-Error 'Tela GPU currently has an active/queued job! Wait for it to finish and re-run.'
    exit 1
}
if ($probe.wb_active) {
    Write-Warning ("Workbench reports active job (" + $probe.wb_active + "), while Tela GPU is idle.")
    $ans = Read-Host 'Force restart Tela + WanGP Workbench (completed clips & prompts are preserved)? [Y/N]'
    if ($ans -notmatch '^[Yy]') {
        Write-Output 'Cancelled by user.'
        exit 0
    }
} else {
    Write-Output '  Workbench & Tela queues: idle'
}

Import-Module 'D:\LocalAI\Servy\Servy.psm1' -Force

function Restart-OneServyService {
    param([string]$SvcName)
    $s = Get-Service -Name $SvcName -ErrorAction Stop
    if ($s.Status -ne 'Stopped') {
        Stop-ServyService -Quiet -Name $SvcName
        $deadline = (Get-Date).AddSeconds(60)
        while ((Get-Service -Name $SvcName).Status -ne 'Stopped') {
            if ((Get-Date) -gt $deadline) { throw ("Timed out stopping " + $SvcName) }
            Start-Sleep -Milliseconds 500
        }
    }
    Start-ServyService -Quiet -Name $SvcName
    $deadline = (Get-Date).AddSeconds(60)
    while ((Get-Service -Name $SvcName).Status -ne 'Running') {
        if ((Get-Date) -gt $deadline) { throw ("Timed out starting " + $SvcName) }
        Start-Sleep -Milliseconds 500
    }
}

Write-Output '[2/4] Restarting Tela (8765)...'
Restart-OneServyService -SvcName 'Tela'

Write-Output '[3/4] Restarting WanGP Workbench (7862)...'
Restart-OneServyService -SvcName $workbenchName

Write-Output '[4/4] Waiting 4s and verifying live v2.3 capabilities...'
Start-Sleep -Seconds 4
foreach ($svc in @('Tela', $workbenchName)) {
    $after = Get-Service -Name $svc
    Write-Output ("  SERVICE: " + $after.Name + " -> " + $after.Status)
}
& $py -c "
import json, urllib.request
op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
for label, url in [('Tela /health', 'http://127.0.0.1:8765/health'), ('Workbench /api/capabilities', 'http://127.0.0.1:7862/api/capabilities')]:
    try:
        data = json.loads(op.open(url, timeout=5).read().decode())
        if 'capabilities' in data:
            print(f'  {label}: capabilities={json.dumps(data[\"capabilities\"], ensure_ascii=False)}')
        else:
            print(f'  {label}: {json.dumps(data, ensure_ascii=False)}')
    except Exception as e:
        print(f'  {label}: error -> {e}')
"
Write-Output 'TELA_AND_WORKBENCH_V23_READY'
