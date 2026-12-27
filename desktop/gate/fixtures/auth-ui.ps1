param([string] $Stage,[string] $Executable)
$ErrorActionPreference='Stop'
$root=(Resolve-Path -LiteralPath $Stage).Path
$exe=(Resolve-Path -LiteralPath $Executable).Path
if($root -notmatch '^E:\\ptwork\\runs\\t085-[a-z0-9-]+$' -or !$exe.StartsWith("$root\",[StringComparison]::OrdinalIgnoreCase)){throw 'Dedicated stage required'}
$env:LOCALAPPDATA="$root\local"
$env:TEMP="$root\temp"
$env:TMP=$env:TEMP
$env:RESPECTH_GATE_WEBVIEW="$root\webview-auth"
$env:RESPECTH_GATE_WORKSPACE=(Get-Content -Raw "$root\restore.json"|ConvertFrom-Json).workspace
$env:WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS='--force-renderer-accessibility'
Add-Type -AssemblyName UIAutomationClient,UIAutomationTypes
function Launch-And-Read([string] $Expected){
    $settings=[Diagnostics.ProcessStartInfo]::new($exe)
    $settings.UseShellExecute=$false
    $settings.CreateNoWindow=$true
    $child=[Diagnostics.Process]::Start($settings)
    $deadline=[DateTime]::UtcNow.AddSeconds(16)
    try{
        do{
            $child.Refresh()
            if($child.HasExited){throw "Test host exited $($child.ExitCode)"}
            if($child.MainWindowHandle -ne 0){
                $view=[Windows.Automation.AutomationElement]::FromHandle($child.MainWindowHandle)
                $children=$view.FindAll([Windows.Automation.TreeScope]::Descendants,[Windows.Automation.Condition]::TrueCondition)
                $names=@($children|ForEach-Object{$_.Current.Name}|Where-Object{$_})
                if($names -match $Expected){break}
            }
            Start-Sleep -Milliseconds 150
        }while([DateTime]::UtcNow -lt $deadline)
        return [ordered]@{expected=$Expected;seen=@($names -match $Expected);pid=$child.Id;birth=$child.StartTime.ToUniversalTime().ToString('o')}
    }finally{
        if(!$child.HasExited){
            $p=Get-Process -Id $child.Id
            if($p.StartTime -ne $child.StartTime -or $p.Path -ne $exe){throw 'Test host identity changed'}
            & taskkill.exe /F /PID $child.Id|Out-Null
            if($LASTEXITCODE -ne 0){throw 'Could not terminate test frontend'}
            $null=$child.WaitForExit(5000)
        }
    }
}
$items=@(Get-ChildItem -LiteralPath "$root\local\PyTeCK-L2\discovery" -Filter '*.json' -File)
if($items.Count -ne 1){throw 'Expected one private test discovery receipt'}
$item=$items[0].FullName
$before=[IO.File]::ReadAllBytes($item)
$line=[Text.Encoding]::UTF8.GetString($before)|ConvertFrom-Json
$line.cert_pin='0'*64
try{
    [IO.File]::WriteAllText($item,($line|ConvertTo-Json -Compress),[Text.UTF8Encoding]::new($false))
    $pin=Launch-And-Read 'CertificateRejected'
}finally{
    [IO.File]::WriteAllBytes($item,$before)
}
$recorder=[Net.Sockets.TcpListener]::new([Net.IPAddress]::Loopback,0)
$recorder.Start()
$url="http://127.0.0.1:$($recorder.LocalEndpoint.Port)"
$env:HTTP_PROXY=$url
$env:HTTPS_PROXY=$url
$env:ALL_PROXY=$url
$env:NO_PROXY=''
try{
    $proxy=Launch-And-Read '^已连接 · 水位 '
    $count=0
    while($recorder.Pending()){
        $socket=$recorder.AcceptTcpClient()
        $socket.Dispose()
        $count++
    }
}finally{$recorder.Stop()}
[ordered]@{wrong_pin=$pin;restored_original=[Convert]::ToHexString([Security.Cryptography.SHA256]::HashData($before)) -eq
   [Convert]::ToHexString([Security.Cryptography.SHA256]::HashData([IO.File]::ReadAllBytes($item)));
   environment_proxy=$proxy;proxy_connections=$count}|ConvertTo-Json -Depth 8|Set-Content -Encoding utf8NoBOM -LiteralPath "$root\evidence\auth-rust-ui.json"
