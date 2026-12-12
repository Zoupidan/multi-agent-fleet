<#
  列出某个进程的可见窗口，并把窗口内容抓成 PNG。
  用途：证明「浏览器真的起来了、真的在屏幕上」，而不是脚本自己说起了。

  用法：
    powershell -ExecutionPolicy Bypass -File tools\win_shot.ps1 -Pid 4120
    powershell -ExecutionPolicy Bypass -File tools\win_shot.ps1 -Pid 4120 -Out shot.png -Front
    powershell -ExecutionPolicy Bypass -File tools\win_shot.ps1 -Title "muse"      # 按标题找
#>
param(
  [int]$TargetPid = 0,
  [string]$Title = "",
  [string]$Out = "window.png",
  [switch]$Front
)

Add-Type -AssemblyName System.Drawing

$src = @"
using System;
using System.Collections.Generic;
using System.Runtime.InteropServices;
using System.Text;

public class W {
  public delegate bool EnumProc(IntPtr h, IntPtr l);
  [DllImport("user32.dll")] public static extern bool EnumWindows(EnumProc cb, IntPtr l);
  [DllImport("user32.dll")] public static extern uint GetWindowThreadProcessId(IntPtr h, out uint pid);
  [DllImport("user32.dll")] public static extern bool IsWindowVisible(IntPtr h);
  [DllImport("user32.dll")] public static extern bool IsIconic(IntPtr h);
  [DllImport("user32.dll")] public static extern int GetWindowTextLength(IntPtr h);
  [DllImport("user32.dll", CharSet=CharSet.Unicode)] public static extern int GetWindowText(IntPtr h, StringBuilder s, int n);
  [DllImport("user32.dll")] public static extern int GetWindowTextW(IntPtr h, StringBuilder s, int n);
  [DllImport("user32.dll")] public static extern bool GetWindowRect(IntPtr h, out RECT r);
  [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr h);
  [DllImport("user32.dll")] public static extern bool ShowWindow(IntPtr h, int cmd);
  [DllImport("user32.dll")] public static extern bool PrintWindow(IntPtr h, IntPtr hdc, uint flags);
  [DllImport("user32.dll")] public static extern int GetSystemMetrics(int i);
  [StructLayout(LayoutKind.Sequential)] public struct RECT { public int L, T, R, B; }

  public static List<IntPtr> Find(uint pid, string title) {
    var found = new List<IntPtr>();
    EnumWindows(delegate(IntPtr h, IntPtr l) {
      if (!IsWindowVisible(h)) return true;
      uint p; GetWindowThreadProcessId(h, out p);
      if (pid != 0 && p != pid) return true;
      int n = GetWindowTextLength(h);
      if (n == 0) return true;
      var sb = new StringBuilder(n + 1);
      GetWindowTextW(h, sb, n + 1);
      string t = sb.ToString();
      if (title != "" && t.IndexOf(title, StringComparison.OrdinalIgnoreCase) < 0) return true;
      found.Add(h);
      return true;
    }, IntPtr.Zero);
    return found;
  }
}
"@
Add-Type -TypeDefinition $src

$hs = [W]::Find([uint32]$TargetPid, $Title)
if ($hs.Count -eq 0) {
  Write-Host "NO_WINDOW pid=$TargetPid title='$Title'"
  exit 1
}

$screenW = [W]::GetSystemMetrics(0)
$screenH = [W]::GetSystemMetrics(1)
Write-Host "SCREEN ${screenW}x${screenH}"

$i = 0
foreach ($h in $hs) {
  $r = New-Object W+RECT
  [void][W]::GetWindowRect($h, [ref]$r)
  $w = $r.R - $r.L; $ht = $r.B - $r.T
  $sb = New-Object System.Text.StringBuilder 512
  [void][W]::GetWindowTextW($h, $sb, 512)
  $onScreen = ($r.L -lt $screenW) -and ($r.T -lt $screenH) -and ($r.R -gt 0) -and ($r.B -gt 0)
  Write-Host ("WINDOW[{0}] hwnd=0x{1:X} rect=({2},{3})-({4},{5}) size={6}x{7} iconic={8} onScreen={9} title='{10}'" -f `
    $i, $h.ToInt64(), $r.L, $r.T, $r.R, $r.B, $w, $ht, [W]::IsIconic($h), $onScreen, $sb.ToString())

  if ($Front) {
    [void][W]::ShowWindow($h, 9)
    [void][W]::SetForegroundWindow($h)
    Start-Sleep -Milliseconds 400
  }

  if ($w -gt 0 -and $ht -gt 0) {
    $bmp = New-Object System.Drawing.Bitmap $w, $ht
    $g = [System.Drawing.Graphics]::FromImage($bmp)
    $hdc = $g.GetHdc()
    $ok = [W]::PrintWindow($h, $hdc, 2)   # PW_RENDERFULLCONTENT
    $g.ReleaseHdc($hdc)
    if (-not $ok) {
      $g.CopyFromScreen((New-Object System.Drawing.Point $r.L, $r.T), [System.Drawing.Point]::Empty, (New-Object System.Drawing.Size $w, $ht))
    }
    $g.Dispose()
    $path = if ($hs.Count -gt 1) { [IO.Path]::GetFullPath(($Out -replace '\.png$', ".$i.png")) } else { [IO.Path]::GetFullPath($Out) }
    $bmp.Save($path, [System.Drawing.Imaging.ImageFormat]::Png)
    $bmp.Dispose()
    Write-Host "SHOT $path"
  }
  $i++
}
exit 0

