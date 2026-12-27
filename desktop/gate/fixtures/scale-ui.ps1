param([string] $Stage,[string] $Executable,[string] $Python,[string] $PythonPath)
$ErrorActionPreference='Stop'
$root=(Resolve-Path -LiteralPath $Stage).Path
$exe=(Resolve-Path -LiteralPath $Executable).Path
if($root -notmatch '^E:\\ptwork\\runs\\t085-[a-z0-9-]+$' -or !$exe.StartsWith("$root\",[StringComparison]::OrdinalIgnoreCase)){throw 'Dedicated fixture root required'}
$env:TEMP="$root\temp"
$env:TMP=$env:TEMP
$env:LOCALAPPDATA="$root\local"
$env:PYTHONPATH=$PythonPath
$env:PYTHONUTF8='1'
$env:RESPECTH_GATE_WEBVIEW="$root\webview-scale"
$env:RESPECTH_GATE_WORKSPACE=(Get-Content -Raw "$root\restore.json"|ConvertFrom-Json).workspace
$env:WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS='--force-renderer-accessibility'
Add-Type -AssemblyName UIAutomationClient,UIAutomationTypes,System.Windows.Forms,System.Drawing.Common
Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
public static class T085Scale {
 [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr hwnd);
 [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
 [DllImport("user32.dll")] public static extern IntPtr SetThreadDpiAwarenessContext(IntPtr value);
 [DllImport("user32.dll")] public static extern uint GetDpiForWindow(IntPtr hwnd);
 [DllImport("user32.dll")] public static extern bool SetCursorPos(int x,int y);
 [DllImport("user32.dll")] public static extern void mouse_event(uint flags,uint x,uint y,uint data,UIntPtr extra);
}
'@
[void][T085Scale]::SetThreadDpiAwarenessContext([IntPtr]::new(-4))
$launch=[Diagnostics.ProcessStartInfo]::new($exe)
$launch.UseShellExecute=$false
$launch.CreateNoWindow=$true
$started=[Diagnostics.Stopwatch]::GetTimestamp()
$process=[Diagnostics.Process]::Start($launch)
$hz=[Diagnostics.Stopwatch]::Frequency
$results=[Collections.Generic.List[object]]::new()
$priorCursor=[Windows.Forms.Cursor]::Position
function Node([string] $pattern,[string] $type,[int] $seconds=6,[bool] $AllowOffscreen=$false){
  $until=[DateTime]::UtcNow.AddSeconds($seconds)
  do{
    $process.Refresh();if($process.HasExited){throw 'Fixture host exited'}
    if($process.MainWindowHandle -ne 0){
      $window=[Windows.Automation.AutomationElement]::FromHandle($process.MainWindowHandle)
      $list=$window.FindAll([Windows.Automation.TreeScope]::Descendants,[Windows.Automation.Condition]::TrueCondition)
      $global:lastScopeNames=@($list|ForEach-Object{$_.Current.Name}|Where-Object{$_}|Select-Object -First 35)
      foreach($element in $list){
        if(($AllowOffscreen -or !$element.Current.IsOffscreen) -and $element.Current.Name -match $pattern -and
          (!$type -or $element.Current.ControlType.ProgrammaticName -eq "ControlType.$type")){return $element}
      }
    }
    Start-Sleep -Milliseconds 55
  }while([DateTime]::UtcNow -lt $until)
  throw "Missing $pattern ($type): $($global:lastScopeNames -join ' | ')"
}
function Keys([string] $text){
  if([T085Scale]::GetForegroundWindow() -ne $process.MainWindowHandle){
    [void][T085Scale]::SetForegroundWindow($process.MainWindowHandle)
  }
  if([T085Scale]::GetForegroundWindow() -ne $process.MainWindowHandle){throw 'Refusing input outside fixture window'}
  [Windows.Forms.SendKeys]::SendWait($text)
}
function Click-Native($Control){
  if([T085Scale]::GetForegroundWindow() -ne $process.MainWindowHandle){[void][T085Scale]::SetForegroundWindow($process.MainWindowHandle)}
  if([T085Scale]::GetForegroundWindow() -ne $process.MainWindowHandle){throw 'Refusing click outside fixture window'}
  $position=$Control.Current.BoundingRectangle
  if($position.Width -lt 1 -or $position.Height -lt 1){throw 'Fixture control is not visible'}
  [void][T085Scale]::SetCursorPos([int]($position.X+$position.Width/2),[int]($position.Y+$position.Height/2))
  [T085Scale]::mouse_event(2,0,0,0,[UIntPtr]::Zero)
  [T085Scale]::mouse_event(4,0,0,0,[UIntPtr]::Zero)
}
function Record-Sample([string] $dataset,[string] $action,[string] $expected,[scriptblock] $send,[int] $seconds=12){
  $begin=[Diagnostics.Stopwatch]::GetTimestamp()
  & $send
  try{$shown=Node $expected '' $seconds;$outcome='observed'}
  catch{$outcome='timeout';$shown=$null}
  $end=[Diagnostics.Stopwatch]::GetTimestamp()
  $sample=[ordered]@{layer="win11-$($script:dpi)";dataset=$dataset;action=$action;iteration=1;warmup=$false;qualifying=$false;
    reason='Native input/UIA diagnostic without first-present correlation';
    monotonic_start=$begin;monotonic_end=$end;clock_hz=$hz;unit='ms';elapsed_ms=($end-$begin)*1000/$hz;expected=$expected;
    observed=$(if($shown){$shown.Current.Name}else{$global:lastScopeNames});outcome=$outcome;artifact_ref='actions.jsonl'}
  $sample|ConvertTo-Json -Depth 5 -Compress|Add-Content -Encoding utf8NoBOM -LiteralPath "$root\evidence\actions.jsonl"

  $sample
}
try{
  $null=Node '^已连接 · 水位 ' '' 30
  $script:dpi=[math]::Round([T085Scale]::GetDpiForWindow($process.MainWindowHandle)*100/96)
  [void][T085Scale]::SetForegroundWindow($process.MainWindowHandle)
  $listJson=& $Python -B -c 'from pyteck.respecth.workspace_client import WorkspaceClient; import os,json; print(json.dumps([s["simulation_id"] for s in WorkspaceClient(os.environ["RESPECTH_GATE_WORKSPACE"]).snapshot()["state"]["simulations"]]))'
  if($LASTEXITCODE -ne 0){throw 'Could not list test simulations'}
  $simulations=@($listJson|ConvertFrom-Json)
  $scopeButton=Node '^范围$' 'Button'
  $scopeInvoke=$null
  if($scopeButton.TryGetCurrentPattern([Windows.Automation.InvokePattern]::Pattern,[ref]$scopeInvoke)){$scopeInvoke.Invoke()}
  foreach($dataset in @('169','10000')){
    $index=[Array]::IndexOf($simulations,"table-$dataset")
    if($index -lt 0){throw 'Scale fixture missing'}
    $selector=Node "^编辑模拟 table-$dataset$" 'Button' 8 $true
    $selectInvoke=$null
    if($selector.TryGetCurrentPattern([Windows.Automation.InvokePattern]::Pattern,[ref]$selectInvoke)){
      $selectAction={ $selectInvoke.Invoke() }
    }elseif($selector.TryGetCurrentPattern([Windows.Automation.TogglePattern]::Pattern,[ref]$selectInvoke)){
      $selectAction={ $selectInvoke.Toggle() }
    }else{
      $scrollItem=$null
      if($selector.TryGetCurrentPattern([Windows.Automation.ScrollItemPattern]::Pattern,[ref]$scrollItem)){$scrollItem.ScrollIntoView()}
      $selectAction={ $selector.SetFocus(); Keys '{ENTER}' }
    }
    $switch=Record-Sample $dataset switch_simulation "^$dataset 命中" $selectAction 60
    $grid=Node '^虚拟工况表$' ''
    $namesBefore=@($grid.FindAll([Windows.Automation.TreeScope]::Descendants,[Windows.Automation.Condition]::TrueCondition))
    $rowsBefore=@($namesBefore | Where-Object {$_.Current.ControlType.ProgrammaticName -match 'Row|DataItem'}).Count
    $bulk=Record-Sample $dataset bulk_check "$dataset 已选" {$grid.SetFocus();Keys '^a'}
    $field=Node '^筛选工况' 'Edit'
    $filter=Record-Sample $dataset filter "^0 命中.*隐藏 $dataset" {
      Click-Native $field
      Keys '^a'
      Keys 'nosuchcase'
    }
    $clear=Record-Sample $dataset filter_clear "^$dataset 命中" {
      Click-Native $field
      Keys '^a{BACKSPACE}'
    }
    $results.Add([ordered]@{dataset=$dataset;virtual_accessible_rows=$rowsBefore;switch=$switch;select_all=$bulk;filter_none=$filter;clear=$clear})
  }
  $grid=Node '^虚拟工况表$' ''
  $grid.SetFocus()
  $box=$grid.Current.BoundingRectangle
  $width=[Math]::Min(440,[int]$box.Width-20)
  $height=[Math]::Min(220,[int]$box.Height-46)
  if($width -lt 120 -or $height -lt 65){throw 'Virtual grid capture region too small'}
  $bitmap=[Drawing.Bitmap]::new($width,$height)
  $paint=[Drawing.Graphics]::FromImage($bitmap)
  $previous=-1
  $writer=[IO.StreamWriter]::new("$root\evidence\frames.csv",$false,[Text.UTF8Encoding]::new($false))
  try{
    $writer.WriteLine('layer,dataset,action,iteration,warmup,qualifying,monotonic_start,monotonic_end,clock_hz,elapsed_ms,source,outcome')
    for($frame=0;$frame -lt 80;$frame++){
      Keys '{PGDN}'
      $time=[Diagnostics.Stopwatch]::GetTimestamp()
      $paint.CopyFromScreen([int]$box.X+5,[int]$box.Y+36,0,0,[Drawing.Size]::new($width,$height))
      $done=[Diagnostics.Stopwatch]::GetTimestamp()
      if($previous -ge 0){
        $ms=(($done-$previous)*1000/$hz).ToString('F4',[Globalization.CultureInfo]::InvariantCulture)
        $writer.WriteLine("win11-$script:dpi,10000,scroll_frame,$frame,false,false,$previous,$done,$hz,$ms,screen_capture_after_native_page_down,observed")
      }
      $previous=$done
    }
  }finally{$writer.Dispose();$paint.Dispose();$bitmap.Dispose()}
}finally{
  [Windows.Forms.Cursor]::Position=$priorCursor
  $results.ToArray()|ConvertTo-Json -Depth 10|Set-Content -Encoding utf8NoBOM -LiteralPath "$root\evidence\scale-ui.json"
  if(!$process.HasExited){
    $owned=Get-Process -Id $process.Id
    if($owned.Path -eq $exe -and $owned.StartTime -eq $process.StartTime){& taskkill.exe /F /PID $owned.Id|Out-Null}
  }
}
