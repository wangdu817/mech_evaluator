param(
  [Parameter(Mandatory)] [string] $Stage,
  [Parameter(Mandatory)] [string] $Executable,
  [Parameter(Mandatory)] [string] $Python,
  [Parameter(Mandatory)] [string] $PythonPath
)
$ErrorActionPreference='Stop'
$root=(Resolve-Path -LiteralPath $Stage).Path
$exe=(Resolve-Path -LiteralPath $Executable).Path
if($root -notmatch '^E:\\ptwork\\runs\\t085-r3-[a-z0-9-]+$' -or !$exe.StartsWith("$root\",[StringComparison]::OrdinalIgnoreCase)){
  throw 'Dedicated R3 Release executable and profile required'
}
$env:TEMP="$root\temp";$env:TMP=$env:TEMP;$env:LOCALAPPDATA="$root\local"
$env:PYTHONPATH=$PythonPath;$env:PYTHONUTF8='1'
$env:RESPECTH_GATE_WEBVIEW="$root\webview-memory-cycle"
$env:RESPECTH_GATE_WORKSPACE=(Get-Content -Raw -LiteralPath "$root\restore.json"|ConvertFrom-Json).workspace
$env:WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS='--force-renderer-accessibility'
$targetReceipt="$root\evidence\memory-cycles.jsonl"
if(Test-Path -LiteralPath $targetReceipt){throw 'Preserve previous cycle receipts'}
Add-Type -AssemblyName UIAutomationClient,UIAutomationTypes
Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
public static class T085Cycle {
 [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr hwnd);
}
'@
$start=[Diagnostics.ProcessStartInfo]::new($exe)
$start.UseShellExecute=$false
$start.WorkingDirectory=$root
$started=[Diagnostics.Process]::Start($start)
$birth=$started.StartTime.ToUniversalTime().Ticks
function Ticks-Ns {
  return [long]([decimal][Diagnostics.Stopwatch]::GetTimestamp()*1000000000/[Diagnostics.Stopwatch]::Frequency)
}
function Observe([scriptblock] $test,[string] $seeking,[int] $seconds=6){
  $clock=[Diagnostics.Stopwatch]::StartNew()
  do {
    $started.Refresh()
    if($started.HasExited){throw 'The isolated Release host exited'}
    if($started.MainWindowHandle -ne 0){
      $window=[Windows.Automation.AutomationElement]::FromHandle($started.MainWindowHandle)
      try {
        $all=$window.FindAll([Windows.Automation.TreeScope]::Descendants,[Windows.Automation.Condition]::TrueCondition)
        $script:lastNames=@($all|ForEach-Object {$_.Current.Name}|Where-Object {$_}|Select-Object -First 40)
        $found=& $test $all
        if($null -ne $found){return $found}
      }catch [Windows.Automation.ElementNotAvailableException]{}
    }
    Start-Sleep -Milliseconds 35
  }while($clock.Elapsed.TotalSeconds -lt $seconds)
  throw "Exact live observation not found: $seeking [$($script:lastNames -join ' | ')]"
}
function Press($node){
  $handler=$null
  if($node.TryGetCurrentPattern([Windows.Automation.InvokePattern]::Pattern,[ref]$handler)){
    $handler.Invoke()
  }elseif($node.TryGetCurrentPattern([Windows.Automation.TogglePattern]::Pattern,[ref]$handler)){
    $handler.Toggle()
  }else{throw "No native action for $($node.Current.Name)"}
}
function Select-B([int] $size){
  $name="编辑模拟 table-$size"
  $target=Observe {param($nodes) $nodes|Where-Object {$_.Current.Name -ceq $name}|Select-Object -First 1} $name
  Press $target
  $desired="工况筛选计数 $size 命中 · 3 已选 · 隐藏 0"
  $panel="工况面板 table-$size"
  $null=Observe {
    param($nodes)
    $same=@($nodes|Where-Object {$_.Current.AutomationId -ceq 'active-simulation-scope' -and $_.Current.Name -ceq $panel})
    if($same.Count -eq 1){
      $same[0].FindAll([Windows.Automation.TreeScope]::Descendants,[Windows.Automation.Condition]::TrueCondition)|
        Where-Object {$_.Current.AutomationId -ceq 'scope-filter-count' -and $_.Current.Name -ceq $desired}|
        Select-Object -First 1
    }
  } $desired
  return $name
}
function Measure-Quiet([string] $phase){
  & $Python -B "$PSScriptRoot\memory.py" $root --host-pid $started.Id --phase $phase --layer win11-100 --duration 60
  if($LASTEXITCODE -ne 0){throw "Invalid $phase sample"}
  $row=Get-Content -LiteralPath "$root\evidence\memory-sessions.jsonl" -Tail 1|ConvertFrom-Json
  if($row.phase -ne $phase -or $row.before_active -ne 0 -or $row.after_active -ne 0 -or $row.before_seq -ne $row.after_seq){
    throw "The $phase holding window did not remain idle"
  }
  return $row
}
try{
  $null=Observe {param($nodes) $nodes|Where-Object {$_.Current.Name -cmatch '^已连接 · 水位 \d+$'}|Select-Object -First 1} 'native authenticated workspace' 20
  [void][T085Cycle]::SetForegroundWindow($started.MainWindowHandle)
  $range=Observe {param($nodes) $nodes|Where-Object {$_.Current.Name -ceq '范围' -and $_.Current.ControlType.ProgrammaticName -eq 'ControlType.Button'}|Select-Object -First 1} '范围'
  Press $range
  $null=Select-B 10000
  $fixed=Select-B 169
  $first=Measure-Quiet 'baseline'
  $cycles=[Collections.Generic.List[object]]::new()
  for($i=1;$i -le 100;$i++){
    $a=Ticks-Ns
    $away=Select-B 10000
    $awaySettled=Ticks-Ns
    $back=Select-B 169
    $point=[ordered]@{id=$i;away_ns=$a;away_settled_ns=$awaySettled;return_ns=(Ticks-Ns);
      before_objects=$fixed;returned_objects=$back;away_object=$away;host_pid=$started.Id}
    $cycles.Add($point)
    $point|ConvertTo-Json -Compress|Add-Content -Encoding utf8NoBOM -LiteralPath $targetReceipt
  }
  Start-Sleep -Milliseconds 60200
  $last=Measure-Quiet 'after_100'
  $dest="$root\evidence\memory-windows-r3.json"
  $rows=@(Get-Content -LiteralPath $dest -Raw|ConvertFrom-Json)
  $rows+= [ordered]@{phase='paired';baseline=$first.session;after_100=$last.session;objects=$fixed;
    host_pid=$started.Id;host_birth=$birth;cycles=$cycles.ToArray();
    freeze_file='freeze-r3-memory-pair.json';exe_sha256=(Get-FileHash -LiteralPath $exe).Hash;
    driver_sha256=(Get-FileHash -LiteralPath $PSCommandPath).Hash}
  ConvertTo-Json -InputObject $rows -Depth 16|Set-Content -Encoding utf8NoBOM -LiteralPath $dest
}finally{
  if(!$started.HasExited){
    $owned=Get-Process -Id $started.Id -ErrorAction SilentlyContinue
    if($owned.Path -eq $exe -and $owned.StartTime.ToUniversalTime().Ticks -eq $birth){$started.Kill();$null=$started.WaitForExit(5000)}
  }
}
