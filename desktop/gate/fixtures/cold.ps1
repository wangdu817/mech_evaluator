param([string] $Stage,[string] $Executable,[string] $Layer,[int] $Iteration=1,[switch] $FirstInstall)
$ErrorActionPreference='Stop'
$root=(Resolve-Path -LiteralPath $Stage).Path
$exe=(Resolve-Path -LiteralPath $Executable).Path
if($root -notmatch '^E:\\ptwork\\runs\\t085-[a-z0-9-]+$' -or !$exe.StartsWith("$root\",[StringComparison]::OrdinalIgnoreCase)){throw 'Dedicated root required'}
$env:LOCALAPPDATA="$root\local"
$env:TEMP="$root\temp"
$env:TMP=$env:TEMP
$env:RESPECTH_GATE_WORKSPACE=(Get-Content -Raw -LiteralPath "$root\restore.json"|ConvertFrom-Json).workspace
$env:RESPECTH_GATE_WEBVIEW="$root\webview-cold"
$env:WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS='--force-renderer-accessibility'
Add-Type -AssemblyName UIAutomationClient,UIAutomationTypes
$boot=(Get-CimInstance Win32_OperatingSystem).LastBootUpTime.ToUniversalTime().ToString('o')
$frequency=[Diagnostics.Stopwatch]::Frequency
$pinfo=[Diagnostics.ProcessStartInfo]::new($exe)
$pinfo.UseShellExecute=$false
$pinfo.CreateNoWindow=$true
$begin=[Diagnostics.Stopwatch]::GetTimestamp()
$p=[Diagnostics.Process]::Start($pinfo)
$seen=@()
try{
    $deadline=[DateTime]::UtcNow.AddSeconds(12)
    do{
        $p.Refresh()
        if($p.HasExited){break}
        if($p.MainWindowHandle -ne 0){
            $window=[Windows.Automation.AutomationElement]::FromHandle($p.MainWindowHandle)
            $children=$window.FindAll([Windows.Automation.TreeScope]::Descendants,[Windows.Automation.Condition]::TrueCondition)
            $seen=@($children|ForEach-Object{$_.Current.Name})
            if(($seen -match '^已连接 · 水位 ') -and ($seen -contains '可写') -and ($seen -contains '检查 B')){break}
        }
        Start-Sleep -Milliseconds 70
    }while([DateTime]::UtcNow -lt $deadline)
    $end=[Diagnostics.Stopwatch]::GetTimestamp()
    $ready=($seen -match '^已连接 · 水位 ').Count -gt 0
    [ordered]@{layer=$Layer;dataset='startup_project';action='cold_start';iteration=$Iteration;warmup=$false;first_install=[bool]$FirstInstall;
      boot_id=$boot;monotonic_start=$begin;monotonic_end=$end;clock_hz=$frequency;unit='ms';
      elapsed_ms=($end-$begin)*1000/$frequency;expected='authenticated and inspectable';observed=$ready;
      outcome=$(if($ready){'observed'}else{'timeout'});qualifying=$false;
      reason='UI Automation diagnostic, cache and first composed frame are unqualified';artifact_ref='cold.jsonl'
    }|ConvertTo-Json -Compress|Add-Content -Encoding utf8NoBOM -LiteralPath "$root\evidence\cold.jsonl"
}finally{
    if(!$p.HasExited){
        $actual=Get-Process -Id $p.Id
        if($actual.Path -eq $exe -and $actual.StartTime -eq $p.StartTime){& taskkill.exe /F /PID $p.Id | Out-Null}
    }
}
