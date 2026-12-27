#Requires -Version 5.1
<#
.SYNOPSIS
    Consolidates D:\MiniMax-H3, D:\WanGP (with frame-workflow), and D:\LocalAI\Services
    into D:\Projects\video_gen and updates all three Servy-managed Windows services.
.NOTES
    Run in an Administrator PowerShell window:
      powershell -ExecutionPolicy Bypass -File "D:\Projects\video_gen\scripts\migrate_to_video_gen.ps1"
#>
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

$root       = 'D:\Projects\video_gen'
$backupRoot = Join-Path $root '_migration_backup'
$exportDir  = Join-Path $backupRoot 'servy_export_before'
$legacyDir  = Join-Path $backupRoot 'legacy_configs_before'
$logFile    = Join-Path $backupRoot 'migration.log'
$repairPy   = Join-Path $root 'scripts\repair_relocated_paths.py'

New-Item -ItemType Directory -Force -Path $exportDir, $legacyDir | Out-Null
Set-Content -LiteralPath $logFile -Value '' -Encoding UTF8

function Log($msg) {
    $line = "[$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')] $msg"
    Add-Content -LiteralPath $logFile -Value $line -Encoding UTF8
    Write-Host $line
}

try {
    $isAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
    Log "Starting migration. IsAdmin=$isAdmin"
    if (-not $isAdmin) {
        throw 'Please run this script in an Administrator PowerShell window.'
    }

    # 1. Pre-flight check: confirm no active workbench or ComfyUI jobs right now
    try {
        $health = Invoke-RestMethod -Uri 'http://127.0.0.1:7862/api/health' -TimeoutSec 5
        Log ("Workbench health: " + ($health | ConvertTo-Json -Compress))
        if ($null -ne $health.active) {
            throw "Aborting: Workbench has an active job ($($health.active)). Wait until idle."
        }
    } catch {
        if ($_.Exception.Message -like 'Aborting:*') { throw }
        Log "Workbench health probe note (may already be stopped): $($_.Exception.Message)"
    }
    try {
        $cq = Invoke-RestMethod -Uri 'http://127.0.0.1:8188/queue' -TimeoutSec 5
        Log ("ComfyUI queue: " + ($cq | ConvertTo-Json -Compress))
        if ($cq.queue_running.Count -gt 0 -or $cq.queue_pending.Count -gt 0) {
            throw 'Aborting: ComfyUI queue is not empty. Wait until idle.'
        }
    } catch {
        if ($_.Exception.Message -like 'Aborting:*') { throw }
        Log "ComfyUI queue probe note (may already be stopped): $($_.Exception.Message)"
    }

    # 2. Load Servy module & verify all 3 services exist
    Import-Module 'D:\LocalAI\Servy\Servy.psm1' -Force
    $wbName = 'WanGP ' + [char]0x5DE5 + [char]0x4F5C + [char]0x53F0
    $stopOrder = @(
        @{ Name = $wbName;   Slug = 'WanGP-Workbench' },
        @{ Name = 'WanGP';   Slug = 'WanGP' },
        @{ Name = 'ComfyUI'; Slug = 'ComfyUI' }
    )
    $startOrder = @(
        @{ Name = 'ComfyUI'; Slug = 'ComfyUI' },
        @{ Name = 'WanGP';   Slug = 'WanGP' },
        @{ Name = $wbName;   Slug = 'WanGP-Workbench' }
    )

    foreach ($svc in $stopOrder) {
        $s = Get-Service -Name $svc.Name -ErrorAction Stop
        Log "Verified service '$($svc.Name)': Status=$($s.Status), StartType=$($s.StartType)"
    }

    # 3. Back up Servy configs (live export JSON/XML + existing files)
    if (Test-Path -LiteralPath 'D:\LocalAI\Services\configs') {
        Copy-Item -LiteralPath 'D:\LocalAI\Services\configs\*' -Destination $legacyDir -Recurse -Force
        Log "Backed up D:\LocalAI\Services\configs -> $legacyDir"
    }
    foreach ($svc in $stopOrder) {
        $j = Join-Path $exportDir "$($svc.Slug).json"
        $x = Join-Path $exportDir "$($svc.Slug).xml"
        if (-not (Test-Path -LiteralPath $j)) {
            Export-ServyServiceConfig -Quiet -Name $svc.Name -ConfigFileType json -Path $j
            Export-ServyServiceConfig -Quiet -Name $svc.Name -ConfigFileType xml  -Path $x
            Log "Exported live Servy config for '$($svc.Name)' -> $j & $x"
        } else {
            Log "Backup export already exists for '$($svc.Name)' ($j); keeping original."
        }
    }

    # 4. Stop services in dependency order
    foreach ($svc in $stopOrder) {
        $s = Get-Service -Name $svc.Name
        if ($s.Status -ne 'Stopped') {
            Log "Stopping service '$($svc.Name)'..."
            Stop-ServyService -Quiet -Name $svc.Name
            $deadline = (Get-Date).AddSeconds(120)
            while ((Get-Service -Name $svc.Name).Status -ne 'Stopped') {
                if ((Get-Date) -gt $deadline) { throw "Timed out stopping '$($svc.Name)'." }
                Start-Sleep -Milliseconds 500
            }
        }
        Log "Service '$($svc.Name)' is Stopped."
    }

    # 5. Verify no lingering processes holding handles in D:\WanGP or D:\MiniMax-H3
    $deadline = (Get-Date).AddSeconds(25)
    while ($true) {
        $lingering = @(Get-CimInstance Win32_Process | Where-Object {
            $_.ProcessId -ne $PID -and (
                ($_.ExecutablePath -and ($_.ExecutablePath -like 'D:\WanGP*' -or $_.ExecutablePath -like 'D:\MiniMax-H3*')) -or
                ($_.CommandLine -and ($_.CommandLine -like '*D:\WanGP*' -or $_.CommandLine -like '*D:\MiniMax-H3*'))
            )
        })
        if ($lingering.Count -eq 0) { break }
        if ((Get-Date) -gt $deadline) {
            foreach ($p in $lingering) {
                Log "LINGERING PROCESS: PID=$($p.ProcessId) Name=$($p.Name) Exe=$($p.ExecutablePath)"
            }
            throw "Aborting move: $($lingering.Count) lingering process(es) still active."
        }
        Start-Sleep -Seconds 1
    }
    Log 'Confirmed zero lingering processes.'

    # Post-stop clean copy of workbench.sqlite3 (after WAL flush)
    $preMoveDb = 'D:\WanGP\frame-workflow\workbench.sqlite3'
    if (Test-Path -LiteralPath $preMoveDb) {
        Copy-Item -LiteralPath $preMoveDb -Destination (Join-Path $backupRoot 'workbench.sqlite3.post-stop.bak') -Force
        Log 'Saved post-stop snapshot of workbench.sqlite3.'
    }

    # 6. Atomically move directories on D:\ using Win32 [System.IO.Directory]::Move (handles read-only .git & resumes partial moves)
    function Move-TreeSafe([string]$Src, [string]$Dst) {
        if (-not [System.IO.Directory]::Exists($Src)) { return }
        if (-not [System.IO.Directory]::Exists($Dst)) {
            [System.IO.Directory]::Move($Src, $Dst)
            return
        }
        foreach ($entry in [System.IO.Directory]::EnumerateFileSystemEntries($Src)) {
            $name = [System.IO.Path]::GetFileName($entry)
            $target = Join-Path $Dst $name
            $attr = [System.IO.File]::GetAttributes($entry)
            $isDir = ($attr -band [System.IO.FileAttributes]::Directory) -ne 0
            $isReparse = ($attr -band [System.IO.FileAttributes]::ReparsePoint) -ne 0
            if ($isDir -and -not $isReparse) {
                if (-not [System.IO.Directory]::Exists($target)) {
                    [System.IO.Directory]::Move($entry, $target)
                } else {
                    Move-TreeSafe $entry $target
                }
            } elseif ($isDir -and $isReparse) {
                if (-not [System.IO.Directory]::Exists($target)) {
                    [System.IO.Directory]::Move($entry, $target)
                } else {
                    [System.IO.Directory]::Delete($entry)
                }
            } else {
                if (($attr -band [System.IO.FileAttributes]::ReadOnly) -ne 0) {
                    [System.IO.File]::SetAttributes($entry, ($attr -band (-bnot [System.IO.FileAttributes]::ReadOnly)))
                }
                if ([System.IO.File]::Exists($target)) {
                    $tAttr = [System.IO.File]::GetAttributes($target)
                    if (($tAttr -band [System.IO.FileAttributes]::ReadOnly) -ne 0) {
                        [System.IO.File]::SetAttributes($target, ($tAttr -band (-bnot [System.IO.FileAttributes]::ReadOnly)))
                    }
                    [System.IO.File]::Delete($target)
                }
                [System.IO.File]::Move($entry, $target)
            }
        }
        $srcAttr = [System.IO.File]::GetAttributes($Src)
        if (($srcAttr -band ([System.IO.FileAttributes]::ReadOnly -bor [System.IO.FileAttributes]::Hidden)) -ne 0) {
            [System.IO.File]::SetAttributes($Src, [System.IO.FileAttributes]::Directory)
        }
        [System.IO.Directory]::Delete($Src)
    }

    $moves = @(
        @{ Src = 'D:\MiniMax-H3';       Dst = 'D:\Projects\video_gen\comfyui' },
        @{ Src = 'D:\WanGP';            Dst = 'D:\Projects\video_gen\wangp' },
        @{ Src = 'D:\LocalAI\Services'; Dst = 'D:\Projects\video_gen\services' }
    )
    foreach ($m in $moves) {
        if ([System.IO.Directory]::Exists($m.Src)) {
            Log "Moving $($m.Src) -> $($m.Dst)..."
            Move-TreeSafe $m.Src $m.Dst
            Log "Moved $($m.Dst)."
        } elseif ([System.IO.Directory]::Exists($m.Dst)) {
            Log "Already moved: $($m.Dst)"
        } else {
            throw "Neither source nor destination exists: $($m.Src) -> $($m.Dst)"
        }
    }

    # 7. Recreate NTFS junction for cpython-3.11-windows-x86_64-none
    $jLink   = 'D:\Projects\video_gen\wangp\python\cpython-3.11-windows-x86_64-none'
    $jTarget = 'D:\Projects\video_gen\wangp\python\cpython-3.11.14-windows-x86_64-none'
    if ([System.IO.Directory]::Exists($jLink) -or (Test-Path -LiteralPath $jLink)) {
        # Remove only the reparse point itself (never recurse into target!)
        [System.IO.Directory]::Delete($jLink)
        Log "Removed stale junction $jLink"
    }
    New-Item -ItemType Junction -Path $jLink -Target $jTarget | Out-Null
    Log "Created junction $jLink -> $jTarget"

    # 8. Run Python repair script using standalone CPython (zero dependency on venv)
    $standalonePy = Join-Path $jTarget 'python.exe'
    Log "Running $repairPy with $standalonePy..."
    $repairOut = & $standalonePy $repairPy 2>&1
    $repairExit = $LASTEXITCODE
    foreach ($line in $repairOut) { Log $line }
    if ($repairExit -ne 0) {
        throw "repair_relocated_paths.py exited with code $repairExit"
    }

    # 9. Import & install updated Servy configs
    $cfgDir = 'D:\Projects\video_gen\services\configs'
    foreach ($svc in $startOrder) {
        $cfgFile = Join-Path $cfgDir "$($svc.Slug).json"
        Log "Importing & updating Servy service '$($svc.Name)' from $cfgFile..."
        Import-ServyServiceConfig -Quiet -ConfigFileType json -Path $cfgFile -Install
        Log "Updated Servy service '$($svc.Name)'."
    }

    # Verify stored Servy config details in log
    foreach ($svc in $startOrder) {
        Log "--- Show-ServyService '$($svc.Name)' ---"
        $shown = Show-ServyService -Quiet -Name $svc.Name -Decrypt 2>&1
        foreach ($line in $shown) { Log $line }
    }

    # 10. Start services in dependency order
    foreach ($svc in $startOrder) {
        Log "Starting service '$($svc.Name)'..."
        Start-ServyService -Quiet -Name $svc.Name
        $deadline = (Get-Date).AddSeconds(60)
        while ((Get-Service -Name $svc.Name).Status -ne 'Running') {
            if ((Get-Date) -gt $deadline) { throw "Timed out starting '$($svc.Name)'." }
            Start-Sleep -Milliseconds 500
        }
        Log "Service '$($svc.Name)' is Running."
    }

    Log 'MIGRATION_COMPLETE_OK'
    Write-Host ''
    Write-Host '=== Migration completed successfully! ===' -ForegroundColor Green
    Write-Host "Log saved to: $logFile"
}
catch {
    Log "MIGRATION_FAILED: $_"
    Log ($_.ScriptStackTrace)
    Write-Host ''
    Write-Host "MIGRATION FAILED: $_" -ForegroundColor Red
    Write-Host "See log: $logFile"
    exit 1
}
