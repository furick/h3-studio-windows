#Requires -Version 5.1
<#
.SYNOPSIS
    Resumable download of sfumato-ai/MiniMax-H3-INT4 (FL2VA, Ref2VA, Qwen3-VL 32B INT4)
    into D:\Projects\video_gen\tela\models using curl.exe (zero lock on D:\WanGP).
#>
$ErrorActionPreference = 'Stop'
$proxy = 'http://127.0.0.1:7890'
$root  = 'D:\Projects\video_gen\tela\models'
$log   = 'D:\Projects\video_gen\tela\download_models.log'

New-Item -ItemType Directory -Force -Path "$root\diffusion_models", "$root\text_encoders" | Out-Null

$files = @(
    @{
        Url  = 'https://huggingface.co/sfumato-ai/MiniMax-H3-INT4/resolve/main/dit/minimax-h3-fl2va-int4.safetensors'
        Dest = "$root\diffusion_models\minimax-h3-fl2va-int4.safetensors"
        Name = 'minimax-h3-fl2va-int4.safetensors'
    },
    @{
        Url  = 'https://huggingface.co/sfumato-ai/MiniMax-H3-INT4/resolve/main/dit/minimax-h3-ref2va-int4.safetensors'
        Dest = "$root\diffusion_models\minimax-h3-ref2va-int4.safetensors"
        Name = 'minimax-h3-ref2va-int4.safetensors'
    },
    @{
        Url  = 'https://huggingface.co/sfumato-ai/MiniMax-H3-INT4/resolve/main/text_encoders/qwen3vl_32b_minimax_h3_int4.safetensors'
        Dest = "$root\text_encoders\qwen3vl_32b_minimax_h3_int4.safetensors"
        Name = 'qwen3vl_32b_minimax_h3_int4.safetensors'
    }
)

function Log($m) {
    $line = "[$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')] $m"
    Add-Content -LiteralPath $log -Value $line -Encoding UTF8
    Write-Output $line
}

foreach ($f in $files) {
    $part = $f.Dest + '.part'
    if (Test-Path -LiteralPath $f.Dest) {
        $sz = [math]::Round((Get-Item -LiteralPath $f.Dest).Length / 1GB, 2)
        Log "ALREADY_EXISTS: $($f.Name) ($sz GiB)"
        continue
    }
    Log "DOWNLOADING: $($f.Name) -> $part"
    $ok = $false
    for ($attempt = 1; $attempt -le 5; $attempt++) {
        curl.exe -x $proxy -fSL -C - --retry 3 --retry-delay 5 --connect-timeout 30 -o $part $f.Url
        if ($LASTEXITCODE -eq 0) {
            $ok = $true
            break
        }
        Log "RETRY $attempt/5 for $($f.Name) (exit $LASTEXITCODE)"
        Start-Sleep -Seconds 5
    }
    if (-not $ok) {
        Log "FAILED: $($f.Name)"
        exit 1
    }
    Move-Item -LiteralPath $part -Destination $f.Dest -Force
    $sz = [math]::Round((Get-Item -LiteralPath $f.Dest).Length / 1GB, 2)
    Log "COMPLETED: $($f.Name) ($sz GiB)"
}

Log "ALL_INT4_MODELS_DOWNLOADED"
