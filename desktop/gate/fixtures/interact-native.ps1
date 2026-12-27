param([string] $Stage,[int] $HostPid,[string] $Layer,[string] $Dataset,[int] $Rounds=105)
$ErrorActionPreference='Stop'
$root=(Resolve-Path -LiteralPath $Stage).Path
if($root -notmatch '^E:\\ptwork\\runs\\t085-[a-z0-9-]+$' -or $Rounds -lt 1 -or $Rounds -gt 200){throw 'Dedicated test root and finite rounds required'}
$env:TEMP="$root\temp"
$env:TMP=$env:TEMP
Add-Type -AssemblyName UIAutomationClient,UIAutomationTypes,System.Windows.Forms
$desktop=Get-Process -Id $HostPid
if(!$desktop.Path.StartsWith("$root\",[StringComparison]::OrdinalIgnoreCase)){throw 'Host image outside test root'}
$born=$desktop.StartTime
$view=[Windows.Automation.AutomationElement]::FromHandle($desktop.MainWindowHandle)
function Find-Control([string] $Label){
    $children=$view.FindAll([Windows.Automation.TreeScope]::Descendants,[Windows.Automation.Condition]::TrueCondition)
    foreach($el in $children){if(!$el.Current.IsOffscreen -and $el.Current.Name -match $Label){return $el}}
}
function Sample([string] $Action,[int] $Iteration,[string] $Expected,[scriptblock] $Send){
    $begin=[Diagnostics.Stopwatch]::GetTimestamp()
    & $Send
    $stop=[DateTime]::UtcNow.AddMilliseconds(1500)
    do{
        $found=Find-Control $Expected
        if($found){break}
        Start-Sleep -Milliseconds 5
    }while([DateTime]::UtcNow -lt $stop)
    $end=[Diagnostics.Stopwatch]::GetTimestamp()
    [ordered]@{layer=$Layer;dataset=$Dataset;action=$Action;iteration=$Iteration;warmup=$Iteration -le 5;
       clock_hz=[Diagnostics.Stopwatch]::Frequency;monotonic_start=$begin;monotonic_end=$end;unit='ms';
       elapsed_ms=1000*($end-$begin)/[Diagnostics.Stopwatch]::Frequency;expected=$Expected;observed=$(if($found){$found.Current.Name}else{$null});
       outcome=$(if($found){'observed'}else{'timeout'});qualifying=$false;
       reason='Native UI Automation diagnostic, no independent first-present correlation';artifact_ref='actions.jsonl'
    }|ConvertTo-Json -Compress|Add-Content -Encoding UTF8 -LiteralPath "$root\evidence\actions.jsonl"
}
for($i=1;$i -le $Rounds;$i++){
    $desktop.Refresh()
    if($desktop.HasExited -or $desktop.StartTime -ne $born){throw 'Test host identity changed'}
    $field=Find-Control '筛选工况'
    if(!$field){throw 'Open the isolated virtual scope table before sampling'}
    $field.SetFocus()
    Sample 'filter' $i '0 命中' {[Windows.Forms.SendKeys]::SendWait('^aNO-SUCH-ROW')}
    $field.SetFocus()
    Sample 'filter_clear' $i "$Dataset 命中" {[Windows.Forms.SendKeys]::SendWait('^a{BACKSPACE}')}
    $grid=Find-Control '^虚拟工况表$'
    if(!$grid){throw 'Virtual grid not accessible'}
    $grid.SetFocus()
    Sample 'bulk_check' $i "$Dataset 已选" {[Windows.Forms.SendKeys]::SendWait('^a')}
}
