param([Parameter(Mandatory)] [string] $Stage,
    [ValidateSet('auth','replay','plans','offline','locks')] [string[]] $Cases=@('auth','replay','plans','offline','locks'))
$ErrorActionPreference='Stop'
$root=(Resolve-Path -LiteralPath $Stage).Path
if($root -notmatch '^E:\\ptwork\\runs\\t085-[a-z0-9-]+$'){throw 'Dedicated short test root required'}
$repo=(Resolve-Path -LiteralPath "$PSScriptRoot\..\..\..").Path
$env:LOCALAPPDATA="$root\local"
$env:TEMP="$root\temp"
$env:TMP=$env:TEMP
$env:PYTHONUTF8='1'
$env:PYTHONPATH="$repo\src"
$env:OPENBLAS_NUM_THREADS='1'
$env:OMP_NUM_THREADS='1'
$python="$repo\.venv313\Scripts\python.exe"
$failed=@()
foreach($case in $Cases){
    $log="$root\evidence\fault-$case.log"
    if(Test-Path -LiteralPath $log){throw "Raw log already exists: $log"}
    & $python -B "$PSScriptRoot\fault_driver.py" $root $case 2>&1|Tee-Object -FilePath $log
    if($LASTEXITCODE -ne 0){$failed+=$case}
}
if($failed.Count){throw "Fixture actions failed: $($failed -join ', ')"}
