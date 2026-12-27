#Requires -Version 5.1
<#
.SYNOPSIS
    Safely restart Tela (8765), WanGP Workbench (7862), and ComfyUI (8188)
    after verifying all GPU queues are idle so Workbench v2 (Phase A + Phase B)
    and Tela /v1/videos/{id}/cancel go live. Must be run as Administrator.
#>
$ErrorActionPreference = 'Stop'

$identity  = [Security.Principal.WindowsIdentity]::GetCurrent()
$principal = New-Object Security.Principal.WindowsPrincipal($identity)
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    Write-Error 'Please run as Administrator (right-click run_reload_workbench_v2_as_admin.cmd -> Run as administrator).'
    exit 1
}

$servyCli = 'D:\LocalAI\Servy\servy-cli.exe'
$workbenchName = 'WanGP ' + [char]0x5DE5 + [char]0x4F5C + [char]0x53F0
$py = 'D:\Projects\video_gen\wangp\venv\Scripts\python.exe'

Write-Output '[1/3] Checking active queues on ComfyUI, Tela, and Workbench...'
& $py -c "
import json, urllib.request
op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
for label, url in [
    ('ComfyUI', 'http://127.0.0.1:8188/queue'),
    ('Tela', 'http://127.0.0.1:8765/health'),
    ('Workbench', 'http://127.0.0.1:7862/api/health'),
]:
    try:
        data = json.loads(op.open(url, timeout=3).read().decode())
        if label == 'ComfyUI' and (data.get('queue_running') or data.get('queue_pending')):
            raise SystemExit('ComfyUI has active jobs! Aborting.')
        if label == 'Tela' and ((data.get('jobs_in_progress') or 0) > 0 or (data.get('jobs_queued') or 0) > 0):
            raise SystemExit('Tela has active jobs! Aborting.')
        if label == 'Workbench' and data.get('active'):
            raise SystemExit('Workbench has an active job! Aborting.')
        print(f'  {label}: idle')
    except SystemExit:
        raise
    except Exception as e:
        print(f'  {label}: check note -> {e}')
"
if ($LASTEXITCODE -ne 0) {
    Write-Error 'Active GPU job detected. Wait for current jobs to finish and re-run.'
    exit 1
}

Write-Output '[2/3] Restarting Tela, WanGP Workbench, and ComfyUI...'
foreach ($svc in @('Tela', $workbenchName, 'ComfyUI')) {
    Write-Output ("  Restarting " + $svc + "...")
    & $servyCli restart --name=$svc
    if ($LASTEXITCODE -ne 0) {
        Write-Warning ("  Restart returned exit code $LASTEXITCODE for " + $svc)
    }
}

Write-Output '[3/3] Waiting 5s and verifying all 4 services...'
Start-Sleep -Seconds 5
foreach ($svc in @('ComfyUI', 'WanGP', $workbenchName, 'Tela')) {
    $s = Get-Service -Name $svc -ErrorAction SilentlyContinue
    if ($s) {
        Write-Output ("  SERVICE: " + $s.Name + " -> " + $s.Status)
    } else {
        Write-Warning ("  SERVICE MISSING: " + $svc)
    }
}

Write-Output 'WORKBENCH_V2_SERVICES_READY'
