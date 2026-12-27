#Requires -Version 5.1
<#
.SYNOPSIS
    Install the Tela Servy service (127.0.0.1:8765) and reload ComfyUI + WanGP Workbench
    so ComfyUI loads the new tela_comfyui custom nodes and the workbench serves dual-engine UI.
    Must be run as Administrator.
#>
$ErrorActionPreference = 'Stop'

$identity  = [Security.Principal.WindowsIdentity]::GetCurrent()
$principal = New-Object Security.Principal.WindowsPrincipal($identity)
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    Write-Error 'Please run this script as Administrator (right-click run_install_tela_as_admin.cmd -> Run as administrator).'
    exit 1
}

$servyCli = 'D:\LocalAI\Servy\servy-cli.exe'
$telaJson = 'D:\Projects\video_gen\services\configs\Tela.json'
$workbenchName = 'WanGP ' + [char]0x5DE5 + [char]0x4F5C + [char]0x53F0

New-Item -ItemType Directory -Force -Path 'D:\Projects\video_gen\services\logs\Tela' | Out-Null

# 1. Pre-check active queues on ComfyUI and Workbench before restarting them
Write-Output '[1/4] Checking ComfyUI and Workbench queues...'
$py = 'D:\Projects\video_gen\wangp\venv\Scripts\python.exe'
& $py -c "
import json, urllib.request
op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
try:
    q = json.loads(op.open('http://127.0.0.1:8188/queue', timeout=3).read().decode())
    running = len(q.get('queue_running', []))
    pending = len(q.get('queue_pending', []))
    print(f'ComfyUI queue: running={running}, pending={pending}')
    if running or pending:
        raise SystemExit('ComfyUI has active jobs! Aborting restart.')
except SystemExit:
    raise
except Exception as e:
    print('ComfyUI check note:', e)
try:
    h = json.loads(op.open('http://127.0.0.1:7862/api/health', timeout=3).read().decode())
    print('Workbench active:', h.get('active'))
    if h.get('active'):
        raise SystemExit('Workbench has an active job! Aborting restart.')
except SystemExit:
    raise
except Exception as e:
    print('Workbench check note:', e)
"
if ($LASTEXITCODE -ne 0) {
    Write-Error 'Active GPU job detected. Wait for current jobs to finish and re-run.'
    exit 1
}

# 2. Install or update Tela service via Servy
Write-Output '[2/4] Installing/updating Tela Servy service...'
$existing = Get-Service -Name 'Tela' -ErrorAction SilentlyContinue
if ($existing) {
    if ($existing.Status -ne 'Stopped') {
        & $servyCli stop --name='Tela'
        Start-Sleep -Seconds 2
    }
    & $servyCli uninstall --name='Tela'
    Start-Sleep -Seconds 1
}
& $servyCli import --config=json --path=$telaJson --install
if ($LASTEXITCODE -ne 0) {
    Write-Error "Failed to import/install Tela service (exit $LASTEXITCODE)"
    exit 1
}
& $servyCli start --name='Tela'
if ($LASTEXITCODE -ne 0) {
    Write-Error "Failed to start Tela service (exit $LASTEXITCODE)"
    exit 1
}

# 3. Restart ComfyUI and WanGP Workbench to pick up custom nodes and dual-engine UI
Write-Output '[3/4] Restarting ComfyUI and WanGP Workbench...'
& $servyCli restart --name='ComfyUI'
if ($LASTEXITCODE -ne 0) { Write-Warning "ComfyUI restart returned $LASTEXITCODE" }
& $servyCli restart --name=$workbenchName
if ($LASTEXITCODE -ne 0) { Write-Warning "Workbench restart returned $LASTEXITCODE" }

# 4. Wait & verify all 4 services
Write-Output '[4/4] Verifying all 4 services...'
Start-Sleep -Seconds 5
foreach ($svc in @('ComfyUI', 'WanGP', $workbenchName, 'Tela')) {
    $s = Get-Service -Name $svc -ErrorAction SilentlyContinue
    if ($s) {
        Write-Output ("  SERVICE: " + $s.Name + " -> " + $s.Status)
    } else {
        Write-Warning ("  SERVICE MISSING: " + $svc)
    }
}

Write-Output 'TELA_SERVICES_READY'
