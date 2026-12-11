$ErrorActionPreference = "Stop"

$ProjectRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
Set-Location $ProjectRoot

$Cloudflared = (Get-Command cloudflared.exe -ErrorAction SilentlyContinue).Source
if (-not $Cloudflared) {
    $Cloudflared = "C:\Program Files (x86)\cloudflared\cloudflared.exe"
}
if (-not (Test-Path -LiteralPath $Cloudflared)) {
    throw "cloudflared is not installed. Install it from Cloudflare's Windows downloads page first."
}

$Python = Join-Path $ProjectRoot ".venv\Scripts\python.exe"
if (-not (Test-Path -LiteralPath $Python)) {
    $Python = (Get-Command python.exe -ErrorAction Stop).Source
}

$LogTag = [Guid]::NewGuid().ToString("N")
$TunnelOut = Join-Path ([System.IO.Path]::GetTempPath()) "abaybet-tunnel-$LogTag.out.log"
$TunnelErr = Join-Path ([System.IO.Path]::GetTempPath()) "abaybet-tunnel-$LogTag.err.log"
$Tunnel = $null

try {
    Write-Host "Starting a fresh Cloudflare tunnel..."
    $Tunnel = Start-Process -FilePath $Cloudflared `
        -ArgumentList @("tunnel", "--url", "http://localhost:8000") `
        -PassThru -WindowStyle Hidden `
        -RedirectStandardOutput $TunnelOut -RedirectStandardError $TunnelErr

    $MiniAppUrl = $null
    for ($Attempt = 0; $Attempt -lt 60; $Attempt++) {
        Start-Sleep -Seconds 1
        $TunnelText = ""
        if (Test-Path -LiteralPath $TunnelOut) { $TunnelText += Get-Content -Raw $TunnelOut }
        if (Test-Path -LiteralPath $TunnelErr) { $TunnelText += Get-Content -Raw $TunnelErr }
        $Match = [regex]::Match(
            $TunnelText,
            "Your quick Tunnel has been created![\s\S]*?(https://[a-z0-9-]+\.trycloudflare\.com)"
        )
        if ($Match.Success) {
            $MiniAppUrl = "$($Match.Groups[1].Value)/app/"
            break
        }
        if ($Tunnel.HasExited) {
            throw "cloudflared stopped before creating a tunnel. Details: $TunnelText"
        }
    }
    if (-not $MiniAppUrl) {
        $TunnelText = ""
        if (Test-Path -LiteralPath $TunnelOut) { $TunnelText += Get-Content -Raw $TunnelOut }
        if (Test-Path -LiteralPath $TunnelErr) { $TunnelText += Get-Content -Raw $TunnelErr }
        throw "No tunnel address appeared after 60 seconds. Details: $TunnelText"
    }

    $EnvPath = Join-Path $ProjectRoot ".env"
    $EnvText = [System.IO.File]::ReadAllText($EnvPath)
    if ($EnvText -match "(?m)^MINIAPP_URL=.*$") {
        $EnvText = [regex]::Replace($EnvText, "(?m)^MINIAPP_URL=.*$", "MINIAPP_URL=$MiniAppUrl", 1)
    } else {
        $EnvText = $EnvText.TrimEnd() + "`r`nMINIAPP_URL=$MiniAppUrl`r`n"
    }
    [System.IO.File]::WriteAllText($EnvPath, $EnvText, [System.Text.UTF8Encoding]::new($false))

    Write-Host "Mini App address: $MiniAppUrl"
    Write-Host "Starting the bot and Mini App. Keep this window open; press Ctrl+C to stop."
    & $Python "scripts\dev_server.py"
} finally {
    if ($Tunnel -and -not $Tunnel.HasExited) {
        Stop-Process -Id $Tunnel.Id -Force -ErrorAction SilentlyContinue
    }
}
