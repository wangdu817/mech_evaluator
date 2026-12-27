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
  throw 'Dedicated R3 test executable and profile required'
}
$env:TEMP="$root\temp";$env:TMP=$env:TEMP;$env:LOCALAPPDATA="$root\local"
$env:PYTHONPATH=$PythonPath;$env:PYTHONUTF8='1'
$env:RESPECTH_GATE_WEBVIEW="$root\webview-filter"
$env:RESPECTH_GATE_WORKSPACE=(Get-Content -Raw -LiteralPath "$root\restore.json"|ConvertFrom-Json).workspace
$env:WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS='--force-renderer-accessibility'
Add-Type -AssemblyName UIAutomationClient,UIAutomationTypes,System.Windows.Forms
Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
public static class T085Filter {
  [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr window);
  [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
  [DllImport("user32.dll")] public static extern uint GetDpiForWindow(IntPtr window);
  [DllImport("user32.dll")] public static extern bool SetCursorPos(int x, int y);
  [DllImport("user32.dll")] public static extern void mouse_event(uint flags,uint x,uint y,uint data,UIntPtr extra);
}
'@
$launch=[Diagnostics.ProcessStartInfo]::new($exe)
$launch.WorkingDirectory=$root
$launch.UseShellExecute=$false
$launch.CreateNoWindow=$true
$process=[Diagnostics.Process]::Start($launch)
$script:window=$null
$script:dataset=''
$script:birth=$process.StartTime.ToUniversalTime().Ticks
$script:hz=[Diagnostics.Stopwatch]::Frequency
$script:records=[Collections.Generic.List[object]]::new()
$script:actions=[Collections.Generic.List[object]]::new()
$priorCursor=[Windows.Forms.Cursor]::Position

function Find-Descendant($parent,[Windows.Automation.AutomationProperty] $property,[object] $value){
  if(!$parent){return}
  $nodes=$parent.FindAll([Windows.Automation.TreeScope]::Descendants,[Windows.Automation.Condition]::TrueCondition)
  $matches=@(foreach($node in $nodes){if($node.GetCurrentPropertyValue($property) -ceq $value){$node}})
  if($matches.Count -gt 1){throw "Ambiguous automation selector $value"}
  if($matches.Count -eq 1){$matches[0]}
}
function Wait-For([string] $seeking,[scriptblock] $read,[int] $seconds=6){
  $timer=[Diagnostics.Stopwatch]::StartNew()
  do{
    $process.Refresh()
    if($process.HasExited){throw 'Fixture host exited'}
    if($process.MainWindowHandle -ne 0){$script:window=[Windows.Automation.AutomationElement]::FromHandle($process.MainWindowHandle)}
    try {$value=& $read} catch [Windows.Automation.ElementNotAvailableException] {$value=$null}
    if($null -ne $value){return $value}
    Start-Sleep -Milliseconds 25
  }while($timer.Elapsed.TotalSeconds -lt $seconds)
  $visible=@(if($script:window){$script:window.FindAll([Windows.Automation.TreeScope]::Descendants,
    [Windows.Automation.Condition]::TrueCondition)|ForEach-Object {"$($_.Current.AutomationId):$($_.Current.Name)"}|Select-Object -First 35})
  throw "No exact UIA observation for $seeking [$($visible -join ' | ')]"
}
function Name-Node($parent,[string] $name){
  Find-Descendant $parent ([Windows.Automation.AutomationElement]::NameProperty) $name
}
function Id-Node($parent,[string] $id){
  Find-Descendant $parent ([Windows.Automation.AutomationElement]::AutomationIdProperty) $id
}
function Panel {
  $node=Id-Node $script:window 'active-simulation-scope'
  if($node -and $node.Current.Name -ceq "工况面板 table-$script:dataset"){$node}
}
function Invoke-Control($item){
  $invoke=$null
  if($item.TryGetCurrentPattern([Windows.Automation.InvokePattern]::Pattern,[ref]$invoke)){$invoke.Invoke();return}
  if($item.TryGetCurrentPattern([Windows.Automation.TogglePattern]::Pattern,[ref]$invoke)){$invoke.Toggle();return}
  throw "Fixture control supports neither InvokePattern nor TogglePattern: $($item.Current.Name)"
}
function Keys([string] $text){
  if([T085Filter]::GetForegroundWindow() -ne $process.MainWindowHandle){
    [void][T085Filter]::SetForegroundWindow($process.MainWindowHandle)
  }
  if([T085Filter]::GetForegroundWindow() -ne $process.MainWindowHandle){throw 'Refusing input outside fixture window'}
  [Windows.Forms.SendKeys]::SendWait($text)
}
function Field {
  $item=Id-Node (Panel) 'scope-filter'
  if(!$item -or $item.Current.ControlType.ProgrammaticName -ne 'ControlType.Edit' -or
     $item.Current.Name -cne '筛选工况' -or !$item.Current.IsEnabled){
    throw 'The active simulation panel lacks its enabled filter Edit'
  }
  $all=(Panel).FindAll([Windows.Automation.TreeScope]::Descendants,
    [Windows.Automation.PropertyCondition]::new([Windows.Automation.AutomationElement]::ControlTypeProperty,
      [Windows.Automation.ControlType]::Edit))
  if($all.Count -ne 1){throw "Expected exactly one Edit, found $($all.Count)"}
  return $item
}
function Assert-Focus($field,[switch] $Retry){
  $actual=[Windows.Automation.AutomationElement]::FocusedElement
  if(!$actual -or $actual.Current.AutomationId -cne 'scope-filter' -or
     ($actual.GetRuntimeId() -join ',') -cne ($field.GetRuntimeId() -join ',')){
    if($Retry){return}
    throw "Focus differs: $($actual.Current.Name) / $($actual.Current.AutomationId)"
  }
  return ($actual.GetRuntimeId() -join ',')
}
function Input-Text([string] $text){
  $field=Field
  if([T085Filter]::GetForegroundWindow() -ne $process.MainWindowHandle){
    [void][T085Filter]::SetForegroundWindow($process.MainWindowHandle)
  }
  if([T085Filter]::GetForegroundWindow() -ne $process.MainWindowHandle){throw 'Fixture window was unable to take focus'}
  $field.SetFocus()
  $focus=Assert-Focus $field -Retry
  $focusSource='SetFocus'
  if(!$focus){
    $focusSource='SetFocus and native click'
    $box=$field.Current.BoundingRectangle
    if($box.Width -lt 4 -or $box.Height -lt 4){throw 'Filter field has no visible hit target'}
    [void][T085Filter]::SetCursorPos([int]($box.X+$box.Width/2),[int]($box.Y+$box.Height/2))
    [T085Filter]::mouse_event(2,0,0,0,[UIntPtr]::Zero)
    [T085Filter]::mouse_event(4,0,0,0,[UIntPtr]::Zero)
    $focus=Wait-For 'focused filter Edit' { Assert-Focus $field -Retry }
  }
  $pattern=$null
  if(!$field.TryGetCurrentPattern([Windows.Automation.ValuePattern]::Pattern,[ref]$pattern)){
    throw 'ValuePattern unavailable on filter Edit'
  }
  $start=[Diagnostics.Stopwatch]::GetTimestamp()
  Keys '^a'
  if($text){Keys $text}else{Keys '{BACKSPACE}'}
  $inputSource='native keys'
  if($pattern.Current.Value -cne $text){
    $pattern.SetValue($text)
    $inputSource='UIA ValuePattern.SetValue'
  }
  $null=Wait-For 'exact ValuePattern confirmation' {
    if($pattern.Current.Value -ceq $text){'confirmed'}
  }
  $value=$pattern.Current.Value
  $null=Assert-Focus $field
  return [ordered]@{start=$start;focus_runtime_id=$focus;edit_automation_id=$field.Current.AutomationId;
    focus_source=$focusSource;input_source=$inputSource; value=$value;expected_value=$text}
}
function Wait-Counts([int] $matches,[int] $selected,[int] $hidden){
  $expected="工况筛选计数 $matches 命中 · $selected 已选 · 隐藏 $hidden"
  $node=Wait-For $expected {
    $panel=Panel
    if($panel){
      $candidate=Id-Node $panel 'scope-filter-count'
      if($candidate -and $candidate.Current.Name -ceq $expected){$candidate}
    }
  }
  return [ordered]@{name=$node.Current.Name;automation_id=$node.Current.AutomationId;
    monotonic_end=[Diagnostics.Stopwatch]::GetTimestamp()}
}
function Registered([int] $size){
  $json=& $Python -B "$PSScriptRoot\filter-selection.py" $root $size
  if($LASTEXITCODE -ne 0){throw 'Current registered selection could not be read'}
  return ($json | ConvertFrom-Json)
}
function Parent-State([int] $size){
  $label="勾选 温度扫描 · $size 行"
  $item=Name-Node $script:window $label
  $toggle=$null
  if(!$item -or !$item.TryGetCurrentPattern([Windows.Automation.TogglePattern]::Pattern,[ref]$toggle)){
    throw "No physical group TogglePattern for $label"
  }
  return $toggle.Current.ToggleState.ToString()
}
function Visible-Row-Ids {
  $view=Name-Node (Panel) '虚拟工况表'
  $items=$view.FindAll([Windows.Automation.TreeScope]::Descendants,[Windows.Automation.Condition]::TrueCondition)
  return @($items | ForEach-Object {$_.Current.AutomationId} | Where-Object {$_ -cmatch '^grid-.+-1$'} | Sort-Object -Unique)
}
function Record($name,$inputReceipt,$countReceipt){
  $script:actions.Add([ordered]@{dataset=$script:dataset;action=$name;input=$inputReceipt;count=$countReceipt;
    row_ids=@(Visible-Row-Ids);qualified_timing=$false})
}

try{
  $script:window=Wait-For 'visible fixture window' {
    if($process.MainWindowHandle -ne 0){[Windows.Automation.AutomationElement]::FromHandle($process.MainWindowHandle)}
  } 20
  [void][T085Filter]::SetForegroundWindow($process.MainWindowHandle)
  $dpi=[T085Filter]::GetDpiForWindow($process.MainWindowHandle)
  $range=Wait-For 'scope button' { Name-Node $script:window '▾ 模拟 B · 四层范围' }
  Invoke-Control $range
  foreach($script:dataset in '169','10000'){
    $script:actions.Clear()
    $n=[int]$script:dataset
    $button=Wait-For "table-$n selector" {Name-Node $script:window "编辑模拟 table-$n"}
    $switchStart=[Diagnostics.Stopwatch]::GetTimestamp()
    Invoke-Control $button
    try {
      $first=Wait-For "table-$n viewport or complete state" {
        $panel=Panel
        if($panel) {
          $node=Id-Node $panel 'scope-filter-count'
          if($node -and $node.Current.Name -cmatch "^工况筛选计数 (首屏 32 / $n · 正在补齐工况|$n 命中 · 2 已选 · 隐藏 0)$"){$node}
        }
      }
      $switchEnd=[Diagnostics.Stopwatch]::GetTimestamp()
      $switchObserved=$first.Current.Name
      $initial=Wait-Counts $n 2 0
      $initialSet=Registered $n
      if(($initialSet.point_indices -join ',') -cne "0,$($n-1)"){throw 'Registered starting selection differs'}
      $parentBefore=Parent-State $n
      $grid=Name-Node (Panel) '虚拟工况表'
      $grid.SetFocus()
      Keys '^a'
      $all=Wait-Counts $n $n 0
      $parentBulk=Parent-State $n
      $idsBefore=@(Visible-Row-Ids)
      if(!$idsBefore.Count -or $idsBefore.Count -ge $n){throw 'Virtual row identity proof missing'}
      $zero=Input-Text 'nosuchcase'
      Record 'zero' $zero (Wait-Counts 0 $n $n)
      $part=Input-Text '700.04'
      Record 'partial' $part (Wait-Counts 1 $n ($n-1))
      if($script:actions[-1].row_ids.Count -ne 1){throw 'Partial match did not expose exactly one row identity'}
      $null=Input-Text 'nosuchcase'
      $latest=Input-Text '700.04'
      Record 'latest' $latest (Wait-Counts 1 $n ($n-1))
      $clear=Input-Text ''
      Record 'clear' $clear (Wait-Counts $n $n 0)
      $idsAfter=@(Visible-Row-Ids)
      if(Compare-Object $idsBefore $idsAfter){throw 'Visible row identity set changed after clearing'}
      $grid.SetFocus()
      Keys '{ESC}'
      $undo=Wait-Counts $n 2 0
      $parentUndo=Parent-State $n
      $null=Input-Text '700.04'
      $beforeSubset=Wait-Counts 1 2 2
      $expectedVisible=@(Visible-Row-Ids)
      if($expectedVisible.Count -ne 1){throw 'Expected exactly one filter-match identity'}
      $only=Name-Node (Panel) '全选筛选集'
      Invoke-Control $only
      $afterSubset=Wait-Counts 1 3 2
      $visibleAfter=@(Visible-Row-Ids)
      $null=Input-Text ''
      $null=Wait-Counts $n 3 0
      $apply=Wait-For 'ready Apply B' {
        $item=Name-Node $script:window '应用 B'
        if($item -and $item.Current.IsEnabled){$item}
      }
      Invoke-Control $apply
      $registered=Wait-For 'new committed draft selection' {
        $test=Registered $n
        if($test.edit_seq -gt $initialSet.edit_seq){$test}
      }
      $hidden=@($registered.point_indices|Where-Object {$_ -ne 1})
      if(($registered.point_indices -join ',') -cne "0,1,$($n-1)" -or
        ($visibleAfter -join ',') -cne ($expectedVisible -join ',')){throw 'Applying the filtered set changed unexpected row identities'}
      $changes=[ordered]@{before_hidden_ids=@($initialSet.point_indices);after_hidden_ids=$hidden;
        selected_visible_ids=$visibleAfter;expected_visible_ids=$expectedVisible;before_undo_ids='all';
        after_undo_ids=@($initialSet.point_indices);original_ids=@($initialSet.point_indices);
        undo_counts=$undo;before_subset=$beforeSubset;after_subset=$afterSubset;registered=$registered;
        toggle_sequence=@($parentBefore,$parentBulk,$parentUndo)}
      $script:records.Add([ordered]@{dataset=$script:dataset;initial=$initial;selected_all=$all;selection_changes=$changes;
        actions=$script:actions.ToArray();before_ids=$idsBefore;after_ids=$idsAfter;outcome='observed';
        switch=[ordered]@{monotonic_start=$switchStart;monotonic_end=$switchEnd;clock_hz=$script:hz;
          observed=$switchObserved;provenance='native UIA, no presentation trace'}})
    }catch{
      $script:records.Add([ordered]@{dataset=$script:dataset;outcome='failed';
        message=$_.Exception.Message;actions=$script:actions.ToArray()})
    }
  }
}finally{
  [Windows.Forms.Cursor]::Position=$priorCursor
  $report=[ordered]@{dpi=$dpi;process_id=$process.Id;process_birth=$script:birth;
    exe_sha256=(Get-FileHash -LiteralPath $exe).Hash.ToLowerInvariant();clock_hz=$script:hz;datasets=$script:records.ToArray()}
  $path="$root\evidence\filter-native.json"
  if(Test-Path -LiteralPath $path){throw 'Refusing to replace prior filter evidence'}
  $report|ConvertTo-Json -Depth 12|Set-Content -Encoding utf8NoBOM -LiteralPath $path
  if(!$process.HasExited){
    $owned=Get-Process -Id $process.Id -ErrorAction SilentlyContinue
    if($owned.Path -eq $exe -and $owned.StartTime.ToUniversalTime().Ticks -eq $script:birth){
      & taskkill.exe /F /PID $process.Id | Out-Null
    }
  }
}
if(@($script:records|Where-Object {$_.outcome -ne 'observed'}).Count -ne 0){exit 1}
