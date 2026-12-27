param(
  [Parameter(Mandatory)] [string] $Stage,
  [Parameter(Mandatory)] [string] $Profile,
  [Parameter(Mandatory)] [string] $Installer
)
$ErrorActionPreference='Stop'
$root=(Resolve-Path -LiteralPath $Stage).Path
$profileRoot=(Resolve-Path -LiteralPath $Profile).Path
$setup=(Resolve-Path -LiteralPath $Installer).Path
foreach($candidate in $root,$profileRoot){
  if($candidate -notmatch '^E:\\ptwork\\runs\\t085-r3-[a-z0-9-]+$'){throw 'Dedicated R3 roots required'}
}
if($profileRoot -eq $root -or !$setup.StartsWith("$root\",[StringComparison]::OrdinalIgnoreCase)){
  throw 'Use a fresh trial profile and an isolated Release installer'
}
$env:TEMP="$profileRoot\temp";$env:TMP=$env:TEMP;$env:LOCALAPPDATA="$profileRoot\local"
$env:PATH="$env:SystemRoot\System32;$env:SystemRoot"
$env:PYTHONNOUSERSITE='1'
$env:PYTHONUTF8='1'
$env:OMP_NUM_THREADS='1';$env:OPENBLAS_NUM_THREADS='1'
$env:MPLCONFIGDIR="$profileRoot\local\matplotlib"
$env:RESPECTH_GATE_WEBVIEW="$profileRoot\webview"
$env:WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS='--force-renderer-accessibility'
foreach($dir in $env:TEMP,$env:LOCALAPPDATA,"$profileRoot\evidence"){[IO.Directory]::CreateDirectory($dir)|Out-Null}
$dest="$profileRoot\app"
if(Test-Path -LiteralPath $dest){throw 'The install destination must be new'}
$py="$root\managed\cpython-3.13.3\python.exe"
$webview="$root\offline\MicrosoftEdgeWebView2-Catalog-x64.exe"
$webviewInfo=Get-Content -LiteralPath "$root\evidence\webview2-runtime.json" -Raw | ConvertFrom-Json
$signature=Get-AuthenticodeSignature -LiteralPath $webview
if($signature.Status -ne 'Valid' -or $signature.SignerCertificate.Subject -notmatch 'Microsoft Corporation' -or
  $webviewInfo.sha256 -ne (Get-FileHash -LiteralPath $webview).Hash){
  throw 'Offline WebView2 companion digest or publisher differs'
}
$existingWebView=@(Get-ChildItem -LiteralPath 'C:\Program Files (x86)\Microsoft\EdgeWebView\Application' -Directory -ErrorAction SilentlyContinue |
  Where-Object {$_.Name -match '^\d+\.\d+\.\d+\.\d+$' -and (Test-Path -LiteralPath (Join-Path $_.FullName 'msedgewebview2.exe'))})
if(!$existingWebView.Count){throw 'This development-host trial assumes an existing system WebView2 runtime'}
$registryKeys=@(
  'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\ReSpecTh Gate',
  'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\org.pyteck.respecth.gate',
  'HKCU:\Software\pyteck\ReSpecTh Gate'
)
if(@($registryKeys|Where-Object {Test-Path -LiteralPath $_}).Count){throw 'A previous installation already owns this registration'}
$hash=(Get-FileHash -LiteralPath $setup).Hash.ToLowerInvariant()
$archiveInstaller="$root\evidence\trial-release-setup.exe"
if(Test-Path -LiteralPath $archiveInstaller){throw 'Installer evidence already exists'}
Copy-Item -LiteralPath $setup -Destination $archiveInstaller
$hdfRuns=@(foreach($file in 'hdf5-h5py-first.json','hdf5-tables-first.json'){
  Get-Content -LiteralPath "$root\evidence\$file" -Raw|ConvertFrom-Json
})
$receipt=[ordered]@{installer_file=(Split-Path -Leaf $archiveInstaller);installer_sha256=$hash;
  installer_size=(Get-Item -LiteralPath $setup).Length;
  installer_signature=(Get-AuthenticodeSignature -LiteralPath $setup).Status.ToString();
  python_version=$hdfRuns[0].python;hdf5_runs=$hdfRuns;webview2_signature="$($signature.Status)";
  webview2_sha256=$webviewInfo.sha256;existing_webview_versions=@($existingWebView.Name);
  native_authenticated=$false;profile=$profileRoot}
$hostProcess=$null
$seed=$null
$actualUninstaller=$null
function Own-Run([string] $file,[string] $arguments,[int] $timeoutSeconds=60){
  $info=[Diagnostics.ProcessStartInfo]::new($file,$arguments)
  $info.UseShellExecute=$false
  $info.WorkingDirectory=$profileRoot
  $process=[Diagnostics.Process]::Start($info)
  if(!$process.WaitForExit($timeoutSeconds*1000)){
    if(!$process.HasExited){$process.Kill()}
    throw "Installer timed out: $file"
  }
  return $process.ExitCode
}
function Material-Hashes($directory){
  $items=[ordered]@{}
  foreach($file in 'in\test.xml','in\m.yaml','trial-data-marker.txt'){
    $items[$file]=(Get-FileHash -LiteralPath (Join-Path $directory $file)).Hash
  }
  return $items
}
try{
  $clock=[Diagnostics.Stopwatch]::StartNew()
  $receipt.install_exit=Own-Run $setup "/S /NS /D=$dest"
  $receipt.install_ms=$clock.Elapsed.TotalMilliseconds
  if($receipt.install_exit -ne 0){throw "NSIS install exited $($receipt.install_exit)"}
  $exe=Join-Path $dest 'respecth-desktop-gate.exe'
  $actualUninstaller=Join-Path $dest 'uninstall.exe'
  if(!(Test-Path -LiteralPath $exe) -or !(Test-Path -LiteralPath $actualUninstaller)){
    throw 'NSIS did not create both expected executables'
  }
  $receipt.installed_exe_sha256=(Get-FileHash -LiteralPath $exe).Hash
  $receipt.bundled_exe_sha256=(Get-FileHash -LiteralPath "$root\target\release\respecth-desktop-gate.exe").Hash
  if($receipt.installed_exe_sha256 -ne $receipt.bundled_exe_sha256){throw 'Installed executable differs from bundled Release'}
  $seedJson=& $py -I -B "$PSScriptRoot\restore.py" $profileRoot seed
  if($LASTEXITCODE -ne 0){throw 'Managed CPython L2 failed to start'}
  $seed=$seedJson|ConvertFrom-Json
  $env:RESPECTH_GATE_WORKSPACE=$seed.workspace
  $receipt.l2_identity=[ordered]@{pid=$seed.l2_pid;birth=$seed.l2_started;launcher=$seed.launcher_pid}
  $actualL2=Get-Process -Id $seed.l2_pid
  if($actualL2.Path -ne $py){throw 'L2 is not running from managed CPython'}
  Set-Content -LiteralPath (Join-Path $seed.workspace 'trial-data-marker.txt') -Value 'T08.5-R3 offline developer trial' -Encoding utf8
  $receipt.preserved_before=Material-Hashes $seed.workspace
  Add-Type -AssemblyName UIAutomationClient,UIAutomationTypes
  $launch=[Diagnostics.ProcessStartInfo]::new($exe)
  $launch.UseShellExecute=$false
  $launch.WorkingDirectory=$profileRoot
  $hostProcess=[Diagnostics.Process]::Start($launch)
  $birth=$hostProcess.StartTime.ToUniversalTime().Ticks
  $clock.Restart()
  do{
    $hostProcess.Refresh()
    if($hostProcess.HasExited){throw 'Installed host exited before authenticating'}
    if($hostProcess.MainWindowHandle -ne 0){
      $window=[Windows.Automation.AutomationElement]::FromHandle($hostProcess.MainWindowHandle)
      try{
        $nodes=$window.FindAll([Windows.Automation.TreeScope]::Descendants,[Windows.Automation.Condition]::TrueCondition)
        foreach($node in $nodes){
          if(!$node.Current.IsOffscreen -and $node.Current.Name -cmatch '^已连接 · 水位 (\d+)$'){
            $receipt.native_authenticated=$true
            $receipt.l2_ready_seq=[long]$Matches[1]
            break
          }
        }
      }catch [Windows.Automation.ElementNotAvailableException]{}
    }
    if(!$receipt.native_authenticated){Start-Sleep -Milliseconds 65}
  }while(!$receipt.native_authenticated -and $clock.Elapsed.TotalSeconds -lt 20)
  $receipt.native_auth_diagnostic_ms=$clock.Elapsed.TotalMilliseconds
  if(!$receipt.native_authenticated){throw 'No authenticated native workspace observation'}
  $receipt.host_pid=$hostProcess.Id
  $receipt.host_birth=$birth
  if((Get-Process -Id $hostProcess.Id).Path -ne $exe){throw 'Fixture host path changed'}
  $hostProcess.Kill()
  if(!$hostProcess.WaitForExit(5000)){throw 'Test frontend did not exit'}
  $receipt.l2_survived_frontend_exit=[bool](Get-Process -Id $seed.l2_pid -ErrorAction SilentlyContinue)
  $stop=& $py -I -B "$PSScriptRoot\restore.py" $profileRoot stop
  if($LASTEXITCODE -ne 0){throw 'Managed L2 stop failed'}
  $l2Deadline=[Diagnostics.Stopwatch]::StartNew()
  while((Get-Process -Id $seed.l2_pid -ErrorAction SilentlyContinue) -and $l2Deadline.Elapsed.TotalSeconds -lt 8){
    Start-Sleep -Milliseconds 70
  }
  $receipt.l2_after_shutdown=@(Get-Process -Id $seed.l2_pid -ErrorAction SilentlyContinue|ForEach-Object Id)
  if($receipt.l2_after_shutdown.Count -or !$receipt.l2_survived_frontend_exit){throw 'Frontend and L2 lifetime proof differs'}
  $clock.Restart()
  $receipt.uninstall_exit=Own-Run $actualUninstaller "/S _?=$dest"
  $receipt.uninstall_ms=$clock.Elapsed.TotalMilliseconds
  $receipt.preserved_after=Material-Hashes $seed.workspace
  $receipt.exe_after_uninstall=Test-Path -LiteralPath $exe
  $receipt.registration_after=@($registryKeys|Where-Object {Test-Path -LiteralPath $_})
  if($receipt.uninstall_exit -ne 0 -or $receipt.exe_after_uninstall -or
      (Compare-Object @($receipt.preserved_before.Values) @($receipt.preserved_after.Values))){
    throw 'Uninstaller did not remove the application and preserve the isolated data'
  }
}catch{
  $receipt.error=$_.Exception.Message
  throw
}finally{
  if($hostProcess -and !$hostProcess.HasExited -and (Get-Process -Id $hostProcess.Id -ErrorAction SilentlyContinue).Path -eq $exe){
    $hostProcess.Kill()
  }
  if($seed -and (Get-Process -Id $seed.l2_pid -ErrorAction SilentlyContinue).Path -eq $py){
    & $py -I -B "$PSScriptRoot\restore.py" $profileRoot stop | Out-Null
  }
  if($actualUninstaller -and (Test-Path -LiteralPath $actualUninstaller) -and !$receipt.Contains('uninstall_exit')){
    $receipt.cleanup_uninstall_exit=Own-Run $actualUninstaller "/S _?=$dest"
  }
  $receipt|ConvertTo-Json -Depth 16|Set-Content -LiteralPath "$root\evidence\developer-install.json" -Encoding utf8NoBOM
}
