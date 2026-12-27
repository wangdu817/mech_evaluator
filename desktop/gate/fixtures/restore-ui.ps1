param(
    [Parameter(Mandatory)] [string] $Stage,
    [Parameter(Mandatory)] [string] $Executable,
    [Parameter(Mandatory)] [string] $Python,
    [Parameter(Mandatory)] [string] $PythonPath
)
$ErrorActionPreference = 'Stop'
$stageRoot = (Resolve-Path -LiteralPath $Stage).Path
$exe = (Resolve-Path -LiteralPath $Executable).Path
if ($stageRoot -notmatch '^E:\\ptwork\\runs\\t085-[a-z0-9-]+$' -or
    !$exe.StartsWith("$stageRoot\", [StringComparison]::OrdinalIgnoreCase)) {
    throw 'Use an exclusive E:\ptwork\runs\t085-* root and its test binary'
}
$env:LOCALAPPDATA = "$stageRoot\local"
$env:TEMP = "$stageRoot\temp"
$env:TMP = $env:TEMP
$env:PYTHONUTF8 = '1'
$env:PYTHONPATH = $PythonPath
$env:OMP_NUM_THREADS = '1'
$env:OPENBLAS_NUM_THREADS = '1'
$env:WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS = '--force-renderer-accessibility'
$env:RESPECTH_GATE_WEBVIEW = "$stageRoot\webview-restore"
$receipt = Get-Content -LiteralPath "$stageRoot\restore.json" -Raw | ConvertFrom-Json
$env:RESPECTH_GATE_WORKSPACE = $receipt.workspace
Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes

function Read-Window([Diagnostics.Process] $TestHost, [int] $Index) {
    $deadline = [DateTime]::UtcNow.AddSeconds(30)
    $baseline = [Diagnostics.Stopwatch]::StartNew()
    do {
        $TestHost.Refresh()
        if ($TestHost.HasExited) { throw "Test host exited $($TestHost.ExitCode)" }
        if ($TestHost.MainWindowHandle -ne 0) {
            $view = [Windows.Automation.AutomationElement]::FromHandle($TestHost.MainWindowHandle)
            try {
                $list = $view.FindAll([Windows.Automation.TreeScope]::Descendants, [Windows.Automation.Condition]::TrueCondition)
                $names = @($list | ForEach-Object { $_.Current.Name } | Where-Object { $_ })
                if (($names -match "已选原始行 $Index") -and ($names -contains "树行 $Index 已选") -and
                    ($names -contains "表行 $Index") -and ($names -contains '已选')) {
                    return [ordered]@{ elapsed_ms=$baseline.Elapsed.TotalMilliseconds; expected_row=$Index;
                        names=$names; pid=$TestHost.Id; birth_utc=$TestHost.StartTime.ToUniversalTime().ToString('O') }
                }
            } catch [Windows.Automation.ElementNotAvailableException] { }
        }
        Start-Sleep -Milliseconds 150
    } while ([DateTime]::UtcNow -lt $deadline)
    throw "Window did not display selected row $Index. $($names -join ' | ')"
}

function Stop-TestHost([Diagnostics.Process] $TestHost) {
    $actual = Get-Process -Id $TestHost.Id
    if ($actual.Path -ne $exe -or $actual.StartTime -ne $TestHost.StartTime) {
        throw 'Host identity changed before forced termination'
    }
    & taskkill.exe /F /PID $TestHost.Id | Out-Null
    if ($LASTEXITCODE -ne 0 -or !$TestHost.WaitForExit(5000)) { throw 'Could not terminate test host' }
}

function Start-TestHost {
    $info = [Diagnostics.ProcessStartInfo]::new($exe)
    $info.UseShellExecute = $false
    $info.CreateNoWindow = $true
    $info.WorkingDirectory = $stageRoot
    return [Diagnostics.Process]::Start($info)
}

$first = $null
$second = $null
try {
    $l2 = Get-Process -Id $receipt.l2_pid
    $first = Start-TestHost
    $cold = Read-Window $first 0
    $externalOne = & $Python -B "$PSScriptRoot\restore.py" $stageRoot change --row 1
    if ($LASTEXITCODE -ne 0) { throw 'Concurrent client failed' }
    $live = Read-Window $first 1
    Stop-TestHost $first
    $second = Start-TestHost
    $reopen = Read-Window $second 1
    $l2.Refresh()
    if ($l2.HasExited) { throw 'L2 exited with the frontend' }
    $externalTwo = & $Python -B "$PSScriptRoot\restore.py" $stageRoot change --row 0
    if ($LASTEXITCODE -ne 0) { throw 'Second concurrent client failed' }
    $liveAgain = Read-Window $second 0
    [ordered]@{ l2_pid=$receipt.l2_pid; l2_birth_utc=$l2.StartTime.ToUniversalTime().ToString('O');
        cold=$cold; external_one=($externalOne | ConvertFrom-Json); concurrent=$live;
        reopen=$reopen; external_two=($externalTwo | ConvertFrom-Json); concurrent_after_reopen=$liveAgain
    } | ConvertTo-Json -Depth 22 | Set-Content -Encoding utf8NoBOM -LiteralPath "$stageRoot\evidence\restore-ui.json"
} finally {
    foreach ($instance in @($first,$second)) {
        if ($instance -and !$instance.HasExited) { Stop-TestHost $instance }
    }
}
