param([string] $Stage,[string] $Executable,[string] $Python,[string] $PythonPath)
$ErrorActionPreference = 'Stop'
$root=(Resolve-Path -LiteralPath $Stage).Path
$exe=(Resolve-Path -LiteralPath $Executable).Path
if($root -notmatch '^E:\\ptwork\\runs\\t085-[a-z0-9-]+$' -or !$exe.StartsWith("$root\",[StringComparison]::OrdinalIgnoreCase)){throw 'Dedicated fixture path required'}
$env:LOCALAPPDATA="$root\local"
$env:TEMP="$root\temp"
$env:TMP=$env:TEMP
$env:PYTHONUTF8='1'
$env:PYTHONPATH=$PythonPath
$env:OMP_NUM_THREADS='1'
$env:OPENBLAS_NUM_THREADS='1'
$env:WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS='--force-renderer-accessibility'
$workspace=Get-Content -LiteralPath "$root\restore.json" -Raw|ConvertFrom-Json
$env:RESPECTH_GATE_WORKSPACE=$workspace.workspace
Add-Type -AssemblyName UIAutomationClient,UIAutomationTypes,System.Drawing.Common,System.Windows.Forms
Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
public static class T085Screen {
 [StructLayout(LayoutKind.Sequential)] public struct Rect {public int Left,Top,Right,Bottom;}
 [DllImport("user32.dll")] public static extern IntPtr SetThreadDpiAwarenessContext(IntPtr value);
 [DllImport("user32.dll")] public static extern uint GetDpiForWindow(IntPtr hwnd);
 [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr hwnd);
 [DllImport("user32.dll")] public static extern bool SetWindowPos(IntPtr hwnd,IntPtr after,int x,int y,int w,int h,uint flags);
 [DllImport("user32.dll")] public static extern void keybd_event(byte key,byte scan,uint flags,UIntPtr extra);
 [DllImport("dwmapi.dll")] public static extern int DwmGetWindowAttribute(IntPtr hwnd,uint attribute,out Rect bounds,uint length);
}
'@
[void][T085Screen]::SetThreadDpiAwarenessContext([IntPtr]::new(-4))
$log=[Collections.Generic.List[object]]::new()
function Start-Workbench([string] $Theme){
    $env:RESPECTH_GATE_THEME=$Theme
    $env:RESPECTH_GATE_WEBVIEW="$root\webview-$Theme"
    $start=[Diagnostics.ProcessStartInfo]::new($exe)
    $start.UseShellExecute=$false
    $start.CreateNoWindow=$true
    $start.WorkingDirectory=$root
    [Diagnostics.Process]::Start($start)
}
function Stop-Workbench([Diagnostics.Process] $Process){
    if(!$Process -or $Process.HasExited){return}
    $actual=Get-Process -Id $Process.Id
    if($actual.Path -ne $exe -or $actual.StartTime -ne $Process.StartTime){throw 'Test host identity changed'}
    & taskkill.exe /F /PID $Process.Id|Out-Null
    if($LASTEXITCODE -ne 0 -or !$Process.WaitForExit(5000)){throw 'Test host termination failed'}
}
function Find-Element([Diagnostics.Process] $Process,[string] $Pattern,[string] $Kind,[int] $Seconds=24){
    $until=[DateTime]::UtcNow.AddSeconds($Seconds)
    do{
        $Process.Refresh()
        if($Process.HasExited){throw "Test host exited $($Process.ExitCode)"}
        if($Process.MainWindowHandle -ne 0){
            $view=[Windows.Automation.AutomationElement]::FromHandle($Process.MainWindowHandle)
            try{
                $elements=$view.FindAll([Windows.Automation.TreeScope]::Descendants,[Windows.Automation.Condition]::TrueCondition)
                $names=@($elements|ForEach-Object{$_.Current.Name}|Where-Object{$_}|Select-Object -First 70)
                foreach($item in $elements){
                    if(!$item.Current.IsOffscreen -and $item.Current.Name -match $Pattern -and
                       (!$Kind -or $item.Current.ControlType.ProgrammaticName -eq "ControlType.$Kind")){return $item}
                }
            }catch [Windows.Automation.ElementNotAvailableException]{}
        }
        Start-Sleep -Milliseconds 120
    }while([DateTime]::UtcNow -lt $until)
    throw "Missing UI $Pattern in pid $($Process.Id): $($names -join ' | ')"
}
function Click-Element([Diagnostics.Process] $Process,[string] $Pattern,[string] $Kind='Button'){
    $item=Find-Element $Process $Pattern $Kind
    $handler=$null
    if($item.TryGetCurrentPattern([Windows.Automation.InvokePattern]::Pattern,[ref]$handler)){$handler.Invoke();return}
    if($item.TryGetCurrentPattern([Windows.Automation.TogglePattern]::Pattern,[ref]$handler)){$handler.Toggle();return}
    $item.SetFocus()
    [T085Screen]::keybd_event(0x20,0,0,[UIntPtr]::Zero)
    [T085Screen]::keybd_event(0x20,0,2,[UIntPtr]::Zero)
}
function Position-Window([Diagnostics.Process] $Process){
    $handle=$Process.MainWindowHandle
    $screen=[Windows.Forms.Screen]::FromHandle($handle).WorkingArea
    $width=[Math]::Min($screen.Width-24,1440)
    $height=[Math]::Min($screen.Height-22,900)
    $x=$screen.Left+[Math]::Max(0,[int](($screen.Width-$width)/2))
    $y=$screen.Top+[Math]::Max(0,[int](($screen.Height-$height)/2))
    [void][T085Screen]::SetWindowPos($handle,[IntPtr]::new(-1),$x,$y,$width,$height,0x40)
    [void][T085Screen]::SetForegroundWindow($handle)
}
function Capture([Diagnostics.Process] $Process,[string] $Filename,[string] $Mode,[string] $Control=''){
    $handle=$Process.MainWindowHandle
    $rect=[T085Screen+Rect]::new()
    if([T085Screen]::DwmGetWindowAttribute($handle,9,[ref]$rect,16) -ne 0){throw 'DWM bounds unavailable'}
    $w=$rect.Right-$rect.Left
    $h=$rect.Bottom-$rect.Top
    if($w -lt 640 -or $h -lt 420){throw 'Frame too small'}
    $image=[Drawing.Bitmap]::new($w,$h)
    $graphics=[Drawing.Graphics]::FromImage($image)
    try{
        $graphics.CopyFromScreen($rect.Left,$rect.Top,0,0,[Drawing.Size]::new($w,$h))
        $path=Join-Path "$root\evidence" $Filename
        $image.Save($path,[Drawing.Imaging.ImageFormat]::Png)
        $log.Add([ordered]@{name=$Filename;mode=$Mode;pid=$Process.Id;birth_utc=$Process.StartTime.ToUniversalTime().ToString('o');
            dpi=[T085Screen]::GetDpiForWindow($handle);width=$w;height=$h;observed_control=$Control;
            sha256=(Get-FileHash -LiteralPath $path).Hash.ToLowerInvariant();captured_utc=[DateTime]::UtcNow.ToString('o')})
    }finally{$graphics.Dispose();$image.Dispose()}
}
$light=$null
$dark=$null
try{
    $light=Start-Workbench 'light'
    $null=Find-Element $light 'H2O.*数值绘图' ''
    Position-Window $light
    $tree=Find-Element $light '^四层工况树 · 工况已加载$' '' 15
    $null=Find-Element $light 'H2O.*数值绘图' ''
    Capture $light 't085_webview2_compare_light.png' 'compare_light' $tree.Current.Name
    Click-Element $light '^工况出图模式$'
    Click-Element $light '^兼容组筛选'
    Click-Element $light '^p10' 'CheckBox'
    Click-Element $light '^p20' 'CheckBox'
    Click-Element $light '^应用所选工况$'
    $null=Find-Element $light '^工况 p20$' ''
    Start-Sleep -Milliseconds 180
    Capture $light 't085_webview2_publish_same_color.png' 'publish_light'
    Click-Element $light '^导出图片'
    $null=Find-Element $light '正式出图由 Python 完整数据渲染' ''
    Start-Sleep -Milliseconds 160
    Capture $light 't085_webview2_export_dialog.png' 'export_dialog'
    Stop-Workbench $light
    $dark=Start-Workbench 'dark'
    $null=Find-Element $dark 'H2O.*数值绘图' ''
    Position-Window $dark
    Click-Element $dark '^最大化绘图$'
    $null=Find-Element $dark '^Esc 返回$' 'Button'
    $raw=& $Python -B "$PSScriptRoot\visual-fixture.py" $root background
    if($LASTEXITCODE -ne 0){throw 'Real background attempt failed to start'}
    $raw|Set-Content -Encoding utf8NoBOM -LiteralPath "$root\evidence\visual-background-cli.json"
    $chip=Find-Element $dark 'A · \d+/\d+' '' 15
    Capture $dark 't085_webview2_maximized_dark.png' 'dark_maximized' $chip.Current.Name
    [T085Screen]::keybd_event(0x1b,0,0,[UIntPtr]::Zero)
    [T085Screen]::keybd_event(0x1b,0,2,[UIntPtr]::Zero)
    $null=Find-Element $dark '^最大化绘图$' 'Button'
}finally{
    $log.ToArray()|ConvertTo-Json -Depth 6|Set-Content -Encoding utf8NoBOM -LiteralPath "$root\evidence\visual-capture.json"
    Stop-Workbench $light
    Stop-Workbench $dark
}
