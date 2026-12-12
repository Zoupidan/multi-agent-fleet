param(
    [string]$Root = "$env:APPDATA\Antigravity",
    [switch]$All
)

$ErrorActionPreference = "SilentlyContinue"

function Remove-BestEffort {
    param([string]$Path)
    if (-not (Test-Path -LiteralPath $Path)) { return @{ files = 0; dirs = 0; locked = 0; bytes = 0 } }
    $stat = @{ files = 0; dirs = 0; locked = 0; bytes = 0 }
    $items = Get-ChildItem -LiteralPath $Path -Recurse -Force
    foreach ($item in ($items | Sort-Object { $_.FullName.Length } -Descending)) {
        if ($item.PSIsContainer) {
            try { [System.IO.Directory]::Delete($item.FullName, $false); $stat.dirs++ } catch { }
        } else {
            $len = $item.Length
            try {
                [System.IO.File]::Delete($item.FullName)
                $stat.files++; $stat.bytes += $len
            } catch { $stat.locked++ }
        }
    }
    try { [System.IO.Directory]::Delete($Path, $false); $stat.dirs++ } catch { }
    return $stat
}

$targets = @(
    "Cache",
    "Code Cache",
    "GPUCache",
    "GrShaderCache",
    "ShaderCache",
    "DawnGraphiteCache",
    "DawnWebGPUCache",
    "Partitions\hub-browser-4861af60\Cache",
    "Partitions\hub-browser-4861af60\Code Cache",
    "Partitions\hub-browser-4861af60\GPUCache",
    "Partitions\hub-browser-4861af60\Service Worker",
    "Partitions\hub-browser-4861af60\Shared Dictionary",
    "Partitions\hub-browser-4861af60\Local Storage",
    "Partitions\hub-browser-4861af60\Session Storage",
    "Partitions\hub-browser-4861af60\Network",
    "Partitions\hub-browser-4861af60\IndexedDB",
    "Partitions\hub-browser-anonymous\Cache",
    "Partitions\hub-browser-anonymous\Service Worker",
    "Partitions\hub-browser-anonymous\Network",
    "Partitions\hub-browser-anonymous\Local Storage",
    "Partitions\hub-browser-anonymous\Session Storage",
    "Partitions\hub-browser-anonymous\Shared Dictionary"
)

$totalFiles = 0; $totalMB = 0.0; $totalLocked = 0
foreach ($t in $targets) {
    $path = Join-Path $Root $t
    if (-not (Test-Path -LiteralPath $path)) { continue }
    $before = (Get-ChildItem -LiteralPath $path -Recurse -File -Force | Measure-Object Length -Sum)
    $r = Remove-BestEffort -Path $path
    $deletedMB = [math]::Round($r.bytes / 1MB, 1)
    $totalFiles += $r.files; $totalMB += $deletedMB; $totalLocked += $r.locked
    $state = if ($r.locked -gt 0) { "partial" } else { "clean" }
    "{0,-62} {1,8} MB  files={2,-5} locked={3,-4} [{4}]" -f $t, $deletedMB, $r.files, $r.locked, $state
}
"---"
"total deleted files=$totalFiles  MB=$([math]::Round($totalMB,1))  still-locked=$totalLocked"
