#Requires -Version 5.1
<#
.SYNOPSIS
    Resumable download of Workbench v2.3 models into D:\Projects\video_gen\tela\models:
      - Ostris 2D Image VAE (1.11 GB)
      - AnyFlow 2.0 Ref2VA LoRA (4/6/8-step Euler :fold)
      - Pika H3 Flex 6-step Ref2VA LoRA (6-step LCM :fold)
      - MiniMax-H3-Image Pruned INT8 ConvRot (21 GB, 6-step native multi-ref stills)
#>
$ErrorActionPreference = 'Stop'
$proxy = 'http://127.0.0.1:7890'
$root  = 'D:\Projects\video_gen\tela\models'
$log   = 'D:\Projects\video_gen\tela\download_v23_models.log'

New-Item -ItemType Directory -Force -Path "$root\diffusion_models", "$root\vae", "$root\loras" | Out-Null

$files = @(
    @{
        Url  = 'https://huggingface.co/ostris/ostris_h3_image_vae/resolve/main/ostris_h3_image_vae_fp16.safetensors'
        Dest = "$root\vae\ostris_h3_image_vae_fp16.safetensors"
        Name = 'ostris_h3_image_vae_fp16.safetensors'
    },
    @{
        Url  = 'https://huggingface.co/sfumato-ai/AnyFlow2-H3-safetensors/resolve/main/anyflow2_h3_ref2va_33b_4step_bf16.safetensors'
        Dest = "$root\loras\anyflow2_h3_ref2va_33b_4step_bf16.safetensors"
        Name = 'anyflow2_h3_ref2va_33b_4step_bf16.safetensors'
    },
    @{
        Url  = 'https://huggingface.co/Comfy-Org/MiniMax-H3/resolve/main/loras/pika_h3_flex_ref2va_v1_bf16.safetensors'
        Dest = "$root\loras\pika_h3_flex_ref2va_v1_bf16.safetensors"
        Name = 'pika_h3_flex_ref2va_v1_bf16.safetensors'
    },
    @{
        Url  = 'https://huggingface.co/Comfy-Org/MiniMax-H3-Image/resolve/main/diffusion_models/minimax_h3_image_pruned_int8_convrot.safetensors'
        Dest = "$root\diffusion_models\minimax_h3_image_pruned_int8_convrot.safetensors"
        Name = 'minimax_h3_image_pruned_int8_convrot.safetensors'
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

Log "ALL_V23_MODELS_DOWNLOADED"
