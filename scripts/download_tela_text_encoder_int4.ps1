#Requires -Version 5.1
$ErrorActionPreference = 'Stop'
$proxy = 'http://127.0.0.1:7890'
$dest  = 'D:\Projects\video_gen\tela\models\text_encoders\qwen3vl_32b_minimax_h3_int4.safetensors'
$part  = $dest + '.part'
$url   = 'https://huggingface.co/sfumato-ai/MiniMax-H3-INT4/resolve/main/text_encoders/qwen3vl_32b_minimax_h3_int4.safetensors'
$log   = 'D:\Projects\video_gen\tela\download_models.log'

New-Item -ItemType Directory -Force -Path (Split-Path -Parent $dest) | Out-Null

function Log($m) {
    $line = "[$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')] $m"
    Add-Content -LiteralPath $log -Value $line -Encoding UTF8
    Write-Output $line
}

if (Test-Path -LiteralPath $dest) {
    $sz = [math]::Round((Get-Item -LiteralPath $dest).Length / 1GB, 2)
    Log "ALREADY_EXISTS: qwen3vl_32b_minimax_h3_int4.safetensors ($sz GiB)"
    exit 0
}

Log "DOWNLOADING (priority): qwen3vl_32b_minimax_h3_int4.safetensors -> $part"
$ok = $false
for ($attempt = 1; $attempt -le 5; $attempt++) {
    curl.exe -x $proxy -fSL -C - --retry 3 --retry-delay 5 --connect-timeout 30 -o $part $url
    if ($LASTEXITCODE -eq 0) {
        $ok = $true
        break
    }
    Log "RETRY $attempt/5 for qwen3vl_32b_minimax_h3_int4.safetensors (exit $LASTEXITCODE)"
    Start-Sleep -Seconds 5
}
if (-not $ok) {
    Log "FAILED: qwen3vl_32b_minimax_h3_int4.safetensors"
    exit 1
}

Move-Item -LiteralPath $part -Destination $dest -Force
$sz = [math]::Round((Get-Item -LiteralPath $dest).Length / 1GB, 2)
Log "COMPLETED: qwen3vl_32b_minimax_h3_int4.safetensors ($sz GiB)"
