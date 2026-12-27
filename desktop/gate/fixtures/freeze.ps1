param([string] $Stage,[string] $Executable,[string] $Layer,[string[]] $Inputs=@())
$ErrorActionPreference='Stop'
$root=(Resolve-Path -LiteralPath $Stage).Path
$exe=(Resolve-Path -LiteralPath $Executable).Path
if($root -notmatch '^E:\\ptwork\\runs\\t085-[a-z0-9-]+$' -or !$exe.StartsWith("$root\",[StringComparison]::OrdinalIgnoreCase)){throw 'Dedicated root required'}
$repo=(Resolve-Path -LiteralPath "$PSScriptRoot\..\..\..").Path
$receipt="$root\evidence\freeze-$Layer.json"
if(Test-Path -LiteralPath $receipt){throw 'Freeze receipt already exists'}
$ver=Get-ItemProperty -LiteralPath 'HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion'
$os=Get-CimInstance Win32_OperatingSystem
$power=powercfg.exe /getactivescheme
$inputHashes=@(foreach($source in $Inputs){$source=(Resolve-Path -LiteralPath $source).Path
    if(!$source.StartsWith("$root\",[StringComparison]::OrdinalIgnoreCase)){throw 'Fixture inputs must stay in the test root'}
    [ordered]@{name=$source;sha256=(Get-FileHash -LiteralPath $source).Hash}})
$coreRoot="$repo\src"
$core=@(Get-ChildItem -LiteralPath $coreRoot -File -Recurse -Filter '*.py' | Sort-Object FullName | ForEach-Object {
    [ordered]@{name=[IO.Path]::GetRelativePath($coreRoot,$_.FullName);sha256=(Get-FileHash -LiteralPath $_.FullName).Hash}})
$files=@(Get-ChildItem -LiteralPath $PSScriptRoot -File | Sort-Object Name | ForEach-Object {
    [ordered]@{name=$_.Name;sha256=(Get-FileHash -LiteralPath $_.FullName).Hash}})
[ordered]@{ layer=$Layer; created=[DateTime]::UtcNow.ToString('o'); boot_id=$os.LastBootUpTime.ToUniversalTime().ToString('o');
    windows="$($ver.CurrentBuildNumber).$($ver.UBR)";display_version=$ver.DisplayVersion;
    processor=@(Get-CimInstance Win32_Processor|Select-Object Name,NumberOfCores,NumberOfLogicalProcessors);
    gpu=@(Get-CimInstance Win32_VideoController|Select-Object Name,CurrentRefreshRate,CurrentHorizontalResolution,CurrentVerticalResolution);
    memory_bytes=(Get-CimInstance Win32_ComputerSystem).TotalPhysicalMemory;
    power=$power; stopwatch_hz=[Diagnostics.Stopwatch]::Frequency;
    exe=[ordered]@{path=$exe;sha256=(Get-FileHash -LiteralPath $exe).Hash;signing=(Get-AuthenticodeSignature -LiteralPath $exe).Status.ToString()};
    head=(git -C $repo rev-parse HEAD); python_core=$core; fixture_inputs=$inputHashes; tools=$files
} | ConvertTo-Json -Depth 10 | Set-Content -Encoding utf8NoBOM -LiteralPath $receipt
