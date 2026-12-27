$ErrorActionPreference = "Stop"

$TargetDir = "D:\Projects\video_gen\wangp\frame-workflow\planner-model\qwen38-27b"
$Proxy = "http://127.0.0.1:7890"
$BaseUrl = "https://huggingface.co/DeepBeepMeep/Wan2.1/resolve/main/Qwen3_8_27B_Uncensored"

New-Item -ItemType Directory -Force -Path $TargetDir | Out-Null

$Files = @(
    @{
        Name = "Qwen3.8-27B-Uncensored-vision-f16.gguf"
        Url  = "$BaseUrl/Qwen3.8-27B-Uncensored-vision-f16.gguf"
        MinBytes = 800000000
    },
    @{
        Name = "Qwen3.8-27B-Uncensored-noMTP-IQ3_S.gguf"
        Url  = "$BaseUrl/Qwen3.8-27B-Uncensored-noMTP-IQ3_S.gguf"
        MinBytes = 12000000000
    }
)

foreach ($f in $Files) {
    $Dest = Join-Path $TargetDir $f.Name
    Write-Host "=== Downloading $($f.Name) ==="
    & curl.exe -x $Proxy -fSL -C - --retry 5 --retry-delay 5 --connect-timeout 30 -o $Dest $f.Url
    if ($LASTEXITCODE -ne 0) {
        throw "curl failed for $($f.Name) with exit code $LASTEXITCODE"
    }
    $Item = Get-Item $Dest
    if ($Item.Length -lt $f.MinBytes) {
        throw "File $($f.Name) is smaller than expected: $($Item.Length) bytes"
    }
    Write-Host "OK: $($f.Name) ($([math]::Round($Item.Length / 1GB, 3)) GiB)"
}

$RevisionPath = Join-Path $TargetDir "revision.txt"
$Now = (Get-Date).ToString("yyyy-MM-ddTHH:mm:ssK")
$Lines = @(
    "repo=DeepBeepMeep/Wan2.1"
    "subdir=Qwen3_8_27B_Uncensored"
    "weights=Qwen3.8-27B-Uncensored-noMTP-IQ3_S.gguf"
    "vision=Qwen3.8-27B-Uncensored-vision-f16.gguf"
    "downloaded_at=$Now"
)
Set-Content -Path $RevisionPath -Value $Lines -Encoding UTF8
Write-Host "=== All Qwen3.8-27B-Uncensored files verified ==="
