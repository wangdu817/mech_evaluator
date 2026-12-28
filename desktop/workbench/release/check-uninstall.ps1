param([Parameter(Mandatory)] [string] $Stage)
$ErrorActionPreference = 'Stop'
$root = (Resolve-Path -LiteralPath $Stage).Path
if ($root -notmatch '^E:\\ptwork\\runs\\t15-[a-z0-9-]+$') { throw 'T15 sandbox required.' }
$install = Join-Path $root 'Workbench App'
$env:TEMP = "$root\temp"
$env:TMP = $env:TEMP
$env:LOCALAPPDATA = "$root\local"
$env:APPDATA = "$root\roam"
$workspaces = "$root\local\PyTeCK-L2\workspaces"
$archive = Join-Path $root '历史 归档'
$uninstaller = Join-Path $install 'uninstall.exe'
if (!(Test-Path -LiteralPath $workspaces -PathType Container) -or
    !(Test-Path -LiteralPath $archive -PathType Container)) { throw 'Required replay data is absent.' }
if (Get-Process -Name 'respecth-workbench','python' -ErrorAction SilentlyContinue |
    Where-Object { $_.Path -and $_.Path.StartsWith("$install\",[StringComparison]::OrdinalIgnoreCase) }) {
    throw 'Stop the installed Workbench and its core before uninstall.'
}
function Data-Hashes {
    $rows = @{}
    foreach ($dir in $workspaces,$archive) {
        foreach ($file in Get-ChildItem -LiteralPath $dir -Recurse -Force -File) {
            $rows.Add([IO.Path]::GetRelativePath($root,$file.FullName), (Get-FileHash -LiteralPath $file.FullName).Hash)
        }
    }
    $rows
}
$before = Data-Hashes
if (!$before.Count) { throw 'No workspace or archived files to verify.' }
$timer = [Diagnostics.Stopwatch]::StartNew()
$pidInfo = Start-Process -FilePath $uninstaller -ArgumentList '/S' -Wait -PassThru -WindowStyle Hidden
$seconds = $timer.Elapsed.TotalSeconds
$after = Data-Hashes
$changed = @(foreach ($name in $before.Keys) { if ($after[$name] -ne $before[$name]) { $name } })
$added = @(foreach ($name in $after.Keys) { if (!$before.ContainsKey($name)) { $name } })
$exeRemoved = !(Test-Path -LiteralPath (Join-Path $install 'respecth-workbench.exe'))
[ordered]@{
    exit_code=$pidInfo.ExitCode; uninstall_seconds=$seconds; base_shell_removed=$exeRemoved;
    before=$before; after=$after; changed=$changed; introduced=$added
} | ConvertTo-Json -Depth 5 | Set-Content -LiteralPath "$root\evidence\uninstall.json" -Encoding utf8NoBOM
if ($pidInfo.ExitCode -ne 0 -or !$exeRemoved -or $changed.Count -or $added.Count) {
    throw 'Uninstall or the user-data integrity check failed.'
}
