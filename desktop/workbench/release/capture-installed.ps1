param([Parameter(Mandatory)] [string] $Stage)
$ErrorActionPreference = 'Stop'
$root = (Resolve-Path -LiteralPath $Stage).Path
if ($root -notmatch '^E:\\ptwork\\runs\\t15-[a-z0-9-]+$') { throw 'T15 sandbox required.' }
$install = Join-Path $root 'Workbench App'
$launcher = Join-Path $install 'manage.ps1'
$env:TEMP = "$root\temp"
$env:TMP = $env:TEMP
$env:LOCALAPPDATA = "$root\local"
$env:APPDATA = "$root\roam"
$env:RESPECTH_WORKBENCH_WEBVIEW = "$root\webview-installed"
$env:WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS = '--force-renderer-accessibility'
$env:PYTHONUTF8 = '1'
$env:PYTHONDONTWRITEBYTECODE = '1'
$python = Join-Path $install 'managed\core\0.1.0\python.exe'
$parent = & $python -I -B -c 'from pyteck.respecth.workspace_identity import active_workspace_parent; print(active_workspace_parent())'
if ($LASTEXITCODE -ne 0) { throw 'Installed workspace parent probe failed.' }
$workspace = Join-Path $parent '回归 工作区'
[IO.Directory]::CreateDirectory($workspace) | Out-Null

Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes, System.Drawing.Common, System.Windows.Forms
Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
public static class T15Capture {
    [StructLayout(LayoutKind.Sequential)]
    public struct Rect { public int Left, Top, Right, Bottom; }
    [DllImport("user32.dll")] public static extern IntPtr SetThreadDpiAwarenessContext(IntPtr context);
    [DllImport("user32.dll")] public static extern uint GetDpiForWindow(IntPtr hwnd);
    [DllImport("user32.dll")] public static extern bool SetWindowPos(IntPtr hwnd, IntPtr after, int x, int y, int w, int h, uint flags);
    [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr hwnd);
    [DllImport("dwmapi.dll")] public static extern int DwmGetWindowAttribute(IntPtr hwnd, uint attr, out Rect data, uint size);
    [DllImport("dwmapi.dll")] public static extern int DwmGetWindowAttribute(IntPtr hwnd, uint attr, out int data, uint size);
    public static int Backdrop(IntPtr hwnd) {
        int value;
        return DwmGetWindowAttribute(hwnd, 38, out value, 4) == 0 ? value : -1;
    }
}
'@
[void][T15Capture]::SetThreadDpiAwarenessContext([IntPtr](-4))

function Wait-Window($App) {
    $timer = [Diagnostics.Stopwatch]::StartNew()
    do {
        $App.Refresh()
        if ($App.HasExited) { throw 'Installed shell exited unexpectedly.' }
        if ($App.MainWindowHandle -ne [IntPtr]::Zero) {
            $window = [Windows.Automation.AutomationElement]::FromHandle($App.MainWindowHandle)
            $texts = @($window.FindAll([Windows.Automation.TreeScope]::Descendants,
                [Windows.Automation.Condition]::TrueCondition) | ForEach-Object { $_.Current.Name })
            if (($texts -match '新建项目|成果库|模拟工作台') -and ($texts -match '已连接')) { return $texts }
        }
        Start-Sleep -Milliseconds 150
    } while ($timer.Elapsed.TotalSeconds -lt 35)
    throw "Installed WebView2 workbench did not become ready. $($texts -join ' | ')"
}

$results = @()
foreach ($theme in 'system') {
    $env:RESPECTH_WORKBENCH_THEME = if ($theme -eq 'system') { $null } else { $theme }
    $timer = [Diagnostics.Stopwatch]::StartNew()
    $app = & $launcher -Action Start -Workspace $workspace
    try {
        $texts = Wait-Window $app
        $seconds = $timer.Elapsed.TotalSeconds
        $handle = $app.MainWindowHandle
        $dpi = [T15Capture]::GetDpiForWindow($handle)
        if ($dpi -ne 96) { throw "Required 100% DPI, observed $dpi DPI." }
        $screen = [Windows.Forms.Screen]::FromHandle($handle).WorkingArea
        $width = [Math]::Min($screen.Width - 32, 1380)
        $height = [Math]::Min($screen.Height - 32, 900)
        [void][T15Capture]::SetWindowPos($handle,[IntPtr](-1),$screen.Left+16,$screen.Top+16,$width,$height,0x40)
        [void][T15Capture]::SetForegroundWindow($handle)
        Start-Sleep -Milliseconds 500
        $bounds = [T15Capture+Rect]::new()
        if ([T15Capture]::DwmGetWindowAttribute($handle,9,[ref]$bounds,16) -ne 0) { throw 'DWM bounds query failed.' }
        $bitmap = [Drawing.Bitmap]::new(($bounds.Right-$bounds.Left),($bounds.Bottom-$bounds.Top))
        $graphics = [Drawing.Graphics]::FromImage($bitmap)
        $name = if ($theme -eq 'system') { 't15_installed_workbench.png' } else { 't15_about_or_theme.png' }
        $path = Join-Path "$root\evidence" $name
        try {
            $graphics.CopyFromScreen($bounds.Left,$bounds.Top,0,0,$bitmap.Size)
            $bitmap.Save($path,[Drawing.Imaging.ImageFormat]::Png)
        } finally { $graphics.Dispose(); $bitmap.Dispose() }
        $results += [ordered]@{file=$name;sha256=(Get-FileHash -LiteralPath $path).Hash;
            dpi=$dpi; theme=$theme; startup_s=$seconds; pid=$app.Id; utc_birth=$app.StartTime.ToUniversalTime().ToString('o');
            host_sha256=(Get-FileHash -LiteralPath $app.Path).Hash; observed_ui=$texts;
            system_high_contrast=[Windows.Forms.SystemInformation]::HighContrast;
            dwm_system_backdrop=[T15Capture]::Backdrop($handle)}
    } finally {
        if (!$app.HasExited -and $app.Path -eq (Join-Path $install 'respecth-workbench.exe')) {
            Stop-Process -InputObject $app
            $app.WaitForExit()
        }
    }
}
$results | ConvertTo-Json -Depth 5 | Set-Content -LiteralPath "$root\evidence\screens.json" -Encoding utf8NoBOM
& $launcher -Action StopService -Workspace $workspace
