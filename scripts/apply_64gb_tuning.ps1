#Requires -Version 5.1
<#
.SYNOPSIS
    Apply 64 GB RAM tuning across ComfyUI (--async-offload --high-ram via Servy),
    WanGP (Profile 0 AutoRAM_AutoVRAM via wgp_config.json), and WanGP Workbench
    (Qwen3.8-27B ctx=16384 via vlm_runtime.py). Must be run as Administrator.
#>
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

$identity  = [Security.Principal.WindowsIdentity]::GetCurrent()
$principal = New-Object Security.Principal.WindowsPrincipal($identity)
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    Write-Error 'Please run as Administrator (right-click run_apply_64gb_tuning_as_admin.cmd -> Run as administrator).'
    exit 1
}

$workbenchName = 'WanGP ' + [char]0x5DE5 + [char]0x4F5C + [char]0x53F0
$comfyJson     = 'D:\Projects\video_gen\services\configs\ComfyUI.json'
$wgpConfig     = 'D:\Projects\video_gen\wangp\frame-workflow\validation-runtime\wgp_config.json'
$py            = 'D:\Projects\video_gen\wangp\venv\Scripts\python.exe'

function Stop-ServiceSafe([string]$Name) {
    $s = Get-Service -Name $Name -ErrorAction Stop
    if ($s.Status -ne 'Stopped') {
        Write-Output ("  Stopping " + $Name + "...")
        Stop-ServyService -Quiet -Name $Name
        $deadline = (Get-Date).AddSeconds(120)
        while ((Get-Service -Name $Name).Status -ne 'Stopped') {
            if ((Get-Date) -gt $deadline) {
                throw ("Timed out waiting for service to stop: " + $Name)
            }
            Start-Sleep -Milliseconds 500
        }
    }
    Write-Output ("  Stopped: " + $Name)
}

function Start-ServiceSafe([string]$Name) {
    $s = Get-Service -Name $Name -ErrorAction Stop
    if ($s.Status -ne 'Running') {
        Write-Output ("  Starting " + $Name + "...")
        Start-ServyService -Quiet -Name $Name
        $deadline = (Get-Date).AddSeconds(60)
        while ((Get-Service -Name $Name).Status -ne 'Running') {
            if ((Get-Date) -gt $deadline) {
                throw ("Timed out waiting for service to start: " + $Name)
            }
            Start-Sleep -Milliseconds 500
        }
    }
    Write-Output ("  Running: " + $Name)
}

Write-Output '[1/4] Validating config files and checking active GPU queues...'
& $py -c "
import json, urllib.request
from pathlib import Path

comfy = json.loads(Path(r'D:\Projects\video_gen\services\configs\ComfyUI.json').read_text(encoding='utf-8'))
params = comfy.get('Parameters', '')
assert '--async-offload' in params and '--high-ram' in params, f'Unexpected ComfyUI Parameters: {params}'
print('  ComfyUI.json Parameters OK:', params)

wgp = json.loads(Path(r'D:\Projects\video_gen\wangp\frame-workflow\validation-runtime\wgp_config.json').read_text(encoding='utf-8'))
assert wgp.get('profile') == 0 and wgp.get('video_profile') == 0 and wgp.get('image_profile') == 0, 'wgp_config.json profile != 0'
print('  wgp_config.json profile=0 (AutoRAM_AutoVRAM) OK')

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
        print(f'  {label} queue: idle')
    except SystemExit:
        raise
    except Exception as e:
        print(f'  {label} queue probe note: {e}')
"
if ($LASTEXITCODE -ne 0) {
    Write-Error 'Pre-flight check failed (active GPU job or invalid config). Aborting.'
    exit 1
}

Import-Module 'D:\LocalAI\Servy\Servy.psm1' -Force

Write-Output '[2/4] Updating ComfyUI Servy parameters (--async-offload --high-ram) and restarting ComfyUI...'
Stop-ServiceSafe 'ComfyUI'
Import-ServyServiceConfig -Quiet -ConfigFileType json -Path $comfyJson -Install
$comfyInfo = Show-ServyService -Quiet -Name 'ComfyUI' 2>&1
foreach ($line in $comfyInfo) {
    if ($line -match '^\s*(Name|Parameters|Startup Dir)\s*:') {
        Write-Output ("  " + $line.Trim())
    }
}
Start-ServiceSafe 'ComfyUI'

Write-Output '[3/4] Restarting WanGP (Profile 0) and WanGP Workbench (ctx=16384) in dependency order...'
Stop-ServiceSafe $workbenchName
Stop-ServiceSafe 'WanGP'
Start-ServiceSafe 'WanGP'
Start-ServiceSafe $workbenchName

Write-Output '[4/4] Waiting 6s and verifying all 4 services...'
Start-Sleep -Seconds 6
foreach ($svc in @('ComfyUI', 'WanGP', $workbenchName, 'Tela')) {
    $s = Get-Service -Name $svc -ErrorAction SilentlyContinue
    if ($s) {
        Write-Output ("  SERVICE: " + $s.Name + " -> " + $s.Status)
    } else {
        Write-Warning ("  SERVICE MISSING: " + $svc)
    }
}

Write-Output 'APPLY_64GB_TUNING_OK'
