param([string] $Stage,[int] $HostPid,[string] $Layer,[string] $Phase='idle',[double] $Seconds=60)
$ErrorActionPreference='Stop'
$root=(Resolve-Path -LiteralPath $Stage).Path
if($root -notmatch '^E:\\ptwork\\runs\\t085-[a-z0-9-]+$'){throw 'Dedicated short test root required'}
$repo=(Resolve-Path -LiteralPath "$PSScriptRoot\..\..\..").Path
$env:LOCALAPPDATA="$root\local"
$env:TEMP="$root\temp"
$env:TMP=$env:TEMP
$env:PYTHONUTF8='1'
$env:PYTHONPATH="$repo\src"
& "$repo\.venv313\Scripts\python.exe" -B "$PSScriptRoot\memory.py" $root --host-pid $HostPid --layer $Layer --phase $Phase --duration $Seconds
if($LASTEXITCODE -ne 0){throw "Memory sampler exited $LASTEXITCODE"}
