param(
    [Parameter(Mandatory)] [ValidateSet('Start','StopService','Status','Activate','Rollback')] [string] $Action,
    [string] $Workspace,
    [ValidateSet('shell','core')] [string] $Component,
    [string] $Candidate,
    [ValidatePattern('^[a-fA-F0-9]{64}$')] [string] $ExpectedSha256
)
$ErrorActionPreference = 'Stop'
$root = $PSScriptRoot
$managed = Join-Path $root 'managed'
$stateFile = Join-Path $managed 'selection.json'
$lockFile = Join-Path $managed 'selection.lock'
$baseShell = '0.1.0'
$baseCore = '0.1.0'
$base = [ordered]@{shell=$baseShell;core=$baseCore}
$shellName = 'respecth-workbench.exe'

function Version-Name($Value) {
    if ($Value -isnot [string] -or $Value -notmatch '^[0-9]+\.[0-9]+\.[0-9]+$') {
        throw 'Invalid managed version name.'
    }
    $Value
}
function Component-Path($Kind, $Version) {
    $versionName = Version-Name $Version
    if ($Kind -eq 'shell' -and $versionName -eq $baseShell) { return $root }
    Join-Path $managed "$Kind\$versionName"
}
function Shell-Executable($Selection) { Join-Path (Component-Path shell $Selection.shell) $shellName }
function Core-Executable($Selection) { Join-Path (Component-Path core $Selection.core) 'python.exe' }

function Assert-Idle {
    foreach ($proc in Get-Process -Name 'python','pythonw','respecth-workbench' -ErrorAction SilentlyContinue) {
        if ($proc.Path -and $proc.Path.StartsWith("$root\", [StringComparison]::OrdinalIgnoreCase)) {
            throw 'A managed Workbench or core process is active. Close the shell and stop its idle service before switching versions.'
        }
    }
}

function Check-Component($Path, $Kind, $Pin) {
    $file = Join-Path $Path 'release.json'
    if ((Get-FileHash -LiteralPath $file).Hash -ne $Pin) { throw 'Candidate release manifest hash mismatch.' }
    $data = Get-Content -LiteralPath $file -Raw -Encoding utf8 | ConvertFrom-Json
    if ($data.component -ne $Kind -or $data.protocol -ne 1 -or $data.event_schema -ne 1 -or $data.data_contract -ne 'respecth-vnext-1') {
        throw 'Incompatible shell/core protocol, event schema or data contract. Active versions are unchanged.'
    }
    $null = Version-Name $data.version
    $files = @{}
    foreach ($entry in $data.files.PSObject.Properties) {
        if ($entry.Name -notmatch '^[^:/\\]+(?:/[^:/\\]+)*$' -or
            ($entry.Name -split '/' | Where-Object { $_ -in '.', '..' -or $_ -match '[. ]$' }) -or
            $entry.Value -notmatch '^[a-fA-F0-9]{64}$') {
            throw 'Invalid candidate file manifest.'
        }
        $files.Add($entry.Name, $entry.Value)
    }
    $entryPoint = if ($Kind -eq 'shell') { $shellName } else { 'python.exe' }
    if (!$files.ContainsKey($entryPoint)) { throw 'Candidate entry point is missing.' }
    $dir = Get-Item -LiteralPath $Path
    if ($dir.Attributes -band [IO.FileAttributes]::ReparsePoint) { throw 'Candidate root is a reparse point.' }
    foreach ($item in Get-ChildItem -LiteralPath $Path -Force -Recurse) {
        if ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) { throw 'Candidate includes a reparse point.' }
        if ($item.PSIsContainer) { continue }
        $name = $item.FullName.Substring($Path.TrimEnd('\').Length + 1).Replace('\','/')
        if ($name -eq 'release.json') { continue }
        if (!$files.ContainsKey($name) -or (Get-FileHash -LiteralPath $item.FullName).Hash -ne $files[$name]) {
            throw "Unknown or mismatched candidate file: $name"
        }
        $files.Remove($name)
    }
    if ($files.Count) { throw 'Candidate files are missing.' }
    $data.version
}

function Save-Selection($Selection) {
    $temporary = "$stateFile.$([Guid]::NewGuid().ToString('N')).tmp"
    $stream = [IO.File]::Open($temporary, 'CreateNew', 'Write', 'None')
    try {
        $bytes = [Text.Encoding]::UTF8.GetBytes(($Selection | ConvertTo-Json -Depth 5 -Compress))
        $stream.Write($bytes,0,$bytes.Length)
        $stream.Flush($true)
    } finally { $stream.Dispose() }
    if ([IO.File]::Exists($stateFile)) { [IO.File]::Replace($temporary,$stateFile,[NullString]::Value) }
    else { [IO.File]::Move($temporary,$stateFile) }
}

function Enter-Core($Selection, $Code) {
    $python = Core-Executable $Selection
    if (!(Test-Path -LiteralPath $python -PathType Leaf)) { throw 'Managed CPython is missing.' }
    & $python -I -B -c $Code $Workspace
    if ($LASTEXITCODE -ne 0) { throw "Managed core exited $LASTEXITCODE." }
}

try { $lock = [IO.File]::Open($lockFile,'OpenOrCreate','ReadWrite','None') }
catch [IO.IOException] { throw 'Another Workbench launch or version transaction holds the selection lock.' }
try {
    $s = if (Test-Path -LiteralPath $stateFile) {
        Get-Content -LiteralPath $stateFile -Raw -Encoding utf8 | ConvertFrom-Json
    } else { @{current=$base;previous=$null} }
    switch ($Action) {
        'Status' { $s | ConvertTo-Json -Depth 5 }
        'Start' {
            if (!$Workspace) { throw 'Select a prepared local workspace with -Workspace.' }
            $Workspace = (Resolve-Path -LiteralPath $Workspace).Path
            $shell = Shell-Executable $s.current
            if (!(Test-Path -LiteralPath $shell -PathType Leaf)) { throw 'Managed shell is missing.' }
            Enter-Core $s.current 'import sys; from pyteck.respecth.workspace_entry import connect; connect(sys.argv[1], start=True)'
            $env:RESPECTH_WORKBENCH_WORKSPACE = $Workspace
            Start-Process -FilePath $shell -WorkingDirectory $root -PassThru
        }
        'StopService' {
            if (!$Workspace) { throw 'Select a prepared local workspace with -Workspace.' }
            $Workspace = (Resolve-Path -LiteralPath $Workspace).Path
            Enter-Core $s.current 'import sys; from pyteck.respecth.workspace_entry import connect, write; print(write(connect(sys.argv[1]), "workspace.stop_idle"))'
        }
        'Activate' {
            Assert-Idle
            if (!$Component -or !$Candidate -or !$ExpectedSha256) { throw 'Specify component, candidate directory and trusted manifest SHA-256.' }
            $candidatePath = (Resolve-Path -LiteralPath $Candidate).Path
            $version = Check-Component $candidatePath $Component $ExpectedSha256
            if ($version -eq $base[$Component]) { throw 'Activation must name a new version.' }
            $destination = Component-Path $Component $version
            if (!(Test-Path -LiteralPath $destination)) {
                $parent = Split-Path $destination
                [IO.Directory]::CreateDirectory($parent) | Out-Null
                $pending = Join-Path $parent ('.pending-' + [Guid]::NewGuid().ToString('N'))
                Copy-Item -LiteralPath $candidatePath -Destination $pending -Recurse
                $null = Check-Component $pending $Component $ExpectedSha256
                [IO.Directory]::Move($pending,$destination)
            }
            $null = Check-Component $destination $Component $ExpectedSha256
            Assert-Idle
            $next = @{shell=$s.current.shell;core=$s.current.core}
            $next[$Component] = $version
            Save-Selection @{current=$next;previous=$s.current}
        }
        'Rollback' {
            Assert-Idle
            if (!$s.previous) { throw 'No previous active pair is recorded.' }
            foreach ($entry in (Shell-Executable $s.previous),(Core-Executable $s.previous)) {
                if (!(Test-Path -LiteralPath $entry -PathType Leaf)) { throw 'Previous pair is incomplete.' }
            }
            Save-Selection @{current=$s.previous;previous=$s.current}
        }
    }
} finally { $lock.Dispose() }

