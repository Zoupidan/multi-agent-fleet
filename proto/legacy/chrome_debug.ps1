# 启动一个带 DevTools 调试端口的 Chrome，让 muse_auto.py --cdp 直接接管。
#
#   .\tools\chrome_debug.ps1                  # 干净独立 profile（state\chrome-cdp-profile），需登录一次
#   .\tools\chrome_debug.ps1 -Seed            # 先把日常 Chrome 的 cookie/localStorage 拷过来 → 免登录
#   .\tools\chrome_debug.ps1 -Seed -Force     # Chrome 还开着也硬拷（可能拷到半个 cookie 库）
#
# 之后：
#   python tools\muse_auto.py run --cdp http://127.0.0.1:9222 --url <你的 Muse 地址>
#
# 说明：Chrome 136+ 禁止在默认 user-data-dir 上开远程调试，所以这里必须用显式目录。

param(
    [switch]$Seed,
    [switch]$Force,
    [int]$Port = 9222
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$userData = Join-Path $root "state\chrome-cdp-profile"
$dailyChrome = Join-Path $env:LOCALAPPDATA "Google\Chrome\User Data"
$chromeExe = @(
    "C:\Program Files\Google\Chrome\Application\chrome.exe",
    "C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    (Join-Path $env:LOCALAPPDATA "Google\Chrome\Application\chrome.exe")
) | Where-Object { Test-Path $_ } | Select-Object -First 1

if (-not $chromeExe) { Write-Error "找不到 chrome.exe"; exit 1 }

$running = Get-Process chrome -ErrorAction SilentlyContinue
if ($running -and -not $Force) {
    Write-Host "[!] Chrome 正在运行（$($running.Count) 个进程）。" -ForegroundColor Yellow
    Write-Host "    -Seed 需要在 Chrome 完全关闭时拷贝才会一致。" -ForegroundColor Yellow
    Write-Host "    要么关掉 Chrome 再来，要么加 -Force 硬拷（可能缺几条 cookie）。" -ForegroundColor Yellow
    if ($Seed) { exit 1 }
}

New-Item -ItemType Directory -Force -Path $userData | Out-Null

if ($Seed) {
    Write-Host "[*] 从日常 profile 拷贝登录态 …"
    $pairs = @(
        @{ From = Join-Path $dailyChrome "Local State"; To = Join-Path $userData "Local State"; Dir = $false },
        @{ From = Join-Path $dailyChrome "Default\Network\Cookies"; To = Join-Path $userData "Default\Network\Cookies"; Dir = $false },
        @{ From = Join-Path $dailyChrome "Default\Local Storage"; To = Join-Path $userData "Default\Local Storage"; Dir = $true }
    )
    foreach ($p in $pairs) {
        if (-not (Test-Path $p.From)) { Write-Host "    skip（不存在）: $($p.From)" -ForegroundColor DarkGray; continue }
        $dst = $p.To
        $dstDir = if ($p.Dir) { Split-Path -Parent (Split-Path -Parent $dst) } else { Split-Path -Parent $dst }
        New-Item -ItemType Directory -Force -Path $dstDir | Out-Null
        try {
            if ($p.Dir) {
                if (Test-Path $dst) { Remove-Item -Recurse -Force $dst }
                Copy-Item -Recurse -Force -Path $p.From -Destination $dst
            } else {
                Copy-Item -Force -Path $p.From -Destination $dst
            }
            Write-Host "    ok: $($p.From)" -ForegroundColor Green
        } catch {
            Write-Host "    fail: $($p.From) -> $($_.Exception.Message)" -ForegroundColor Red
        }
    }
}

$chromeArgs = @(
    "--remote-debugging-port=$Port",
    "--user-data-dir=$userData",
    "--no-first-run",
    "--no-default-browser-check",
    "--disable-blink-features=AutomationControlled"
)
Write-Host "[*] 启动: $chromeExe --remote-debugging-port=$Port --user-data-dir=$userData"
Start-Process -FilePath $chromeExe -ArgumentList $chromeArgs

for ($i = 0; $i -lt 30; $i++) {
    Start-Sleep -Milliseconds 500
    try {
        $r = Invoke-WebRequest -UseBasicParsing -Uri "http://127.0.0.1:$Port/json/version" -TimeoutSec 2
        if ($r.StatusCode -eq 200) { break }
    } catch { }
}

try {
    $ver = Invoke-RestMethod -Uri "http://127.0.0.1:$Port/json/version" -TimeoutSec 3
    Write-Host "[+] CDP 就绪: $($ver.Browser)" -ForegroundColor Green
    Write-Host "    端点: http://127.0.0.1:$Port"
    Write-Host ""
    Write-Host "    下一步：在这个窗口里打开 Muse（登录态若已拷过来就是现成的），然后跑"
    Write-Host "      python tools\muse_auto.py run --cdp http://127.0.0.1:$Port"
} catch {
    Write-Host "[!] 端口没起来，检查是否有别的程序占用 $Port 或被安全软件拦截" -ForegroundColor Red
    exit 1
}
