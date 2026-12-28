param([Parameter(Mandatory)] [string] $Stage, [switch] $ResumeAfterShell)
$ErrorActionPreference = 'Stop'
$root = (Resolve-Path -LiteralPath $Stage).Path
if ($root -notmatch '^E:\\ptwork\\runs\\t15-[a-z0-9-]+$') { throw 'T15 sandbox required.' }
$install = Join-Path $root 'Workbench App'
$manage = Join-Path $install 'manage.ps1'
$env:TEMP = "$root\temp"
$env:TMP = $env:TEMP
$env:LOCALAPPDATA = "$root\local"
$env:APPDATA = "$root\roam"
$env:RESPECTH_WORKBENCH_WEBVIEW = "$root\webview-upgrade"
$env:PYTHONUTF8 = '1'
$env:PYTHONDONTWRITEBYTECODE = '1'
$python = Join-Path $install 'managed/core/0.1.0/python.exe'
$core = "$root\candidates\core"
$shell = "$root\candidates\shell"
$invalid = "$root\candidates\incompatible"
$hostExe = (Get-Process -Id $PID).Path
$workspace = & $python -I -B -c 'from pyteck.respecth.workspace_identity import active_workspace_parent; print(active_workspace_parent() / "回归 工作区")'
[IO.Directory]::CreateDirectory($workspace) | Out-Null

function Pin($Directory) { (Get-FileHash -LiteralPath (Join-Path $Directory 'release.json')).Hash }
function State { & $manage -Action Status | ConvertFrom-Json }
function Assert-State($Shell, $Core) {
    $s = State
    if ($s.current.shell -ne $Shell -or $s.current.core -ne $Core) { throw 'Unexpected activated pair.' }
}
function Expect-Rejection([scriptblock] $Run, [string] $Pattern) {
    try { & $Run; throw 'Operation unexpectedly accepted.' }
    catch {
        if ($_.Exception.Message -notmatch $Pattern) { throw }
        $_.Exception.Message
    }
}
function Wait-Shell($App, $Expected) {
    $timer = [Diagnostics.Stopwatch]::StartNew()
    do {
        $App.Refresh()
        if ($App.HasExited -or $App.Path -ne $Expected) { throw 'Unexpected upgraded shell identity.' }
        if ($App.MainWindowHandle -ne [IntPtr]::Zero) { return $timer.Elapsed.TotalSeconds }
        Start-Sleep -Milliseconds 100
    } while ($timer.Elapsed.TotalSeconds -lt 30)
    throw 'Upgraded Workbench window did not become visible.'
}
function Stop-Shell($App) {
    if (!$App.HasExited -and $App.Path.StartsWith("$install\",[StringComparison]::OrdinalIgnoreCase)) {
        Stop-Process -InputObject $App
        $App.WaitForExit()
    }
}
function Evidence($Name,$Value) {
    [ordered]@{test=$Name; value=$Value; utc=[DateTime]::UtcNow.ToString('o')} |
        ConvertTo-Json -Depth 8 -Compress | Add-Content -LiteralPath "$root\evidence\upgrade.jsonl" -Encoding utf8
}

if (!$ResumeAfterShell) {
    Assert-State '0.1.0' '0.1.0'
    $reject = Expect-Rejection { & $manage -Action Activate -Component shell -Candidate $invalid -ExpectedSha256 (Pin $invalid) } 'Incompatible shell/core protocol'
    Assert-State '0.1.0' '0.1.0'
    Evidence 'incompatible_protocol' $reject
    
    & $manage -Action Activate -Component shell -Candidate $shell -ExpectedSha256 (Pin $shell)
    Assert-State '0.1.1' '0.1.0'
    $app = & $manage -Action Start -Workspace $workspace
    try {
        $started = Wait-Shell $app "$install\managed\shell\0.1.1\respecth-workbench.exe"
        $reject = Expect-Rejection { & $manage -Action Activate -Component core -Candidate $core -ExpectedSha256 (Pin $core) } 'process is active'
        Evidence 'shell_only_active' @{pair=(State).current; second=$started; exe=$app.Path; busy_message=$reject}
    } finally {
        Stop-Shell $app
        & $manage -Action StopService -Workspace $workspace
    }
    Start-Sleep -Milliseconds 500
} else { Assert-State '0.1.1' '0.1.0' }

# Kill this dedicated updater while its new version directory is still in staging.
$pin = Pin $core
$converter = [Diagnostics.ProcessStartInfo]::new($hostExe)
$converter.UseShellExecute = $false
$converter.CreateNoWindow = $true
foreach ($argument in '-NoProfile','-File',$manage,'-Action','Activate','-Component','core','-Candidate',$core,'-ExpectedSha256',$pin) {
    $converter.ArgumentList.Add($argument)
}
$existingPending = @(Get-ChildItem -LiteralPath "$install\managed\core" -Filter '.pending-*' -Directory | ForEach-Object Name)
$updater = [Diagnostics.Process]::Start($converter)
$timer = [Diagnostics.Stopwatch]::StartNew()
$pending = $null
try {
    do {
        $pending = Get-ChildItem -LiteralPath "$install\managed\core" -Filter '.pending-*' -Directory | Where-Object Name -NotIn $existingPending | Select-Object -First 1
        if ($pending) {
            $updater.Kill()
            $updater.WaitForExit()
            break
        }
        if ($updater.HasExited) { throw 'Upgrade staging completed before interruption.' }
        Start-Sleep -Milliseconds 15
    } while ($timer.Elapsed.TotalSeconds -lt 240)
    if (!$pending) { throw 'Upgrade staging directory was not observed.' }
} finally { if (!$updater.HasExited) { $updater.Kill(); $updater.WaitForExit() } }
Assert-State '0.1.1' '0.1.0'
$app = & $manage -Action Start -Workspace $workspace
try {
    $started = Wait-Shell $app "$install\managed\shell\0.1.1\respecth-workbench.exe"
    Evidence 'interrupted_core_then_prior_pair_start' @{pair=(State).current; pending=$pending.Name; second=$started}
} finally {
    Stop-Shell $app
    & $manage -Action StopService -Workspace $workspace
}
Start-Sleep -Milliseconds 500

& $manage -Action Activate -Component core -Candidate $core -ExpectedSha256 $pin
Assert-State '0.1.1' '0.1.1'
$app = & $manage -Action Start -Workspace $workspace
try {
    $started = Wait-Shell $app "$install\managed\shell\0.1.1\respecth-workbench.exe"
    $activePython = @(Get-Process -Name python | Where-Object Path -eq "$install\managed\core\0.1.1\python.exe")
    if (!$activePython.Count) { throw 'Upgraded core executable was not running.' }
    Evidence 'core_only_active' @{pair=(State).current; second=$started; pids=@($activePython.Id)}
} finally {
    Stop-Shell $app
    & $manage -Action StopService -Workspace $workspace
}
Start-Sleep -Milliseconds 500
& $manage -Action Rollback
Assert-State '0.1.1' '0.1.0'
Evidence 'explicit_rollback' (State)
