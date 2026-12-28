param([Parameter(Mandatory)] [string] $Stage,[switch] $Bundle,[switch] $Release,[string] $PairedWebView)
$ErrorActionPreference='Stop'
$root=(Resolve-Path -LiteralPath $Stage).Path
if($root -notmatch '^E:\\ptwork\\runs\\t(?:09|11)-[a-z0-9-]+$'){throw 'Create an exclusive E:\ptwork\runs\t11-* stage first'}
if($root -notmatch '^E:\\ptwork\\runs\\t(?:09|11)-[a-z0-9-]+$'){throw 'Use a private t11-* build root'}
if(!$PSScriptRoot.StartsWith("$root\", [StringComparison]::OrdinalIgnoreCase)){throw 'Run this script from a source copy inside the build root'}
$env:CARGO_HOME="$root\cargo"
$env:CARGO_TARGET_DIR="$root\target"
$env:RUSTUP_HOME="$root\rustup"
$env:RUSTUP_TOOLCHAIN='1.85.0-x86_64-pc-windows-msvc'
$env:TEMP="$root\temp"
$env:TMP=$env:TEMP
$env:LOCALAPPDATA="$root\local"
$env:CARGO_NET_OFFLINE='true'
$env:CARGO_BUILD_JOBS='5'
$env:PATH="$env:RUSTUP_HOME\toolchains\$env:RUSTUP_TOOLCHAIN\bin;$env:PATH"
if(!(Test-Path -LiteralPath "$env:RUSTUP_HOME\toolchains\$env:RUSTUP_TOOLCHAIN\bin\rustc.exe")){
    throw 'Private Rust 1.85 toolchain is missing'
}
$env:CARGO_PROFILE_DEV_DEBUG='0'
$node='D:\Program Files\nodejs\node.exe'
$source='E:\gaseq-rust\gaseq-rs\spikes\w2_ui\cache\cargo\registry'
foreach($name in 'cache','index'){
    $destination="$env:CARGO_HOME\registry\$name"
    if(!(Test-Path -LiteralPath $destination)){
        [IO.Directory]::CreateDirectory($destination)|Out-Null
        robocopy "$source\$name" $destination /E /R:0 /W:0 /NFL /NDL /NJH /NJS /NP
        if($LASTEXITCODE -gt 7){throw "Could not copy the offline $name"}
    }
}
[IO.Directory]::CreateDirectory($env:TEMP)|Out-Null
[IO.Directory]::CreateDirectory($env:LOCALAPPDATA)|Out-Null
& "$PSScriptRoot\build-frontend.ps1" -Stage $root
$vc='E:\Program Files\VSC\VC\Auxiliary\Build\vcvars64.bat'
$batch="$root\build-vc.cmd"
@"
@echo off
call "$vc" 10.0.26100.0 -vcvars_ver=14.44
if errorlevel 1 exit /b 1
%*
exit /b %errorlevel%
"@ |Set-Content -Encoding ascii -LiteralPath $batch
if($Bundle){
    Push-Location $PSScriptRoot
    try{
        $profile=if($Release){@()}else{@('--debug')}
        $configuration=@()
        if($PairedWebView){
            $runtime=(Resolve-Path -LiteralPath $PairedWebView).Path
            if(!$Release -or !$runtime.StartsWith("$root\offline\",[StringComparison]::OrdinalIgnoreCase)){
                throw 'Paired WebView2 is scoped to a private Release trial'
            }
            $validated=Get-Content -LiteralPath "$root\evidence\webview2-runtime.json" -Raw | ConvertFrom-Json
            $signature=Get-AuthenticodeSignature -LiteralPath $runtime
            if($signature.Status -ne 'Valid' -or $signature.SignerCertificate.Subject -notmatch 'Microsoft Corporation' -or
                (Get-FileHash -LiteralPath $runtime).Hash -ne $validated.sha256){
                throw 'The paired WebView2 runtime did not match its validated Microsoft receipt'
            }
            $override="$root\offline\tauri-paired.json"
            '{"bundle":{"windows":{"webviewInstallMode":{"type":"skip","silent":null}}}}'|
                Set-Content -Encoding utf8NoBOM -LiteralPath $override
            $configuration=@('--config',$override)
        }
        & $batch $node "$root\frontend\node_modules\@tauri-apps\cli\tauri.js" build @profile @configuration --bundles nsis -- --locked --offline
        if($LASTEXITCODE -ne 0){throw "Trial bundler exited $LASTEXITCODE"}
    }finally{Pop-Location}
}else{
    Push-Location "$PSScriptRoot\src-tauri"
    try{
        $cargo = "$env:RUSTUP_HOME\toolchains\$env:RUSTUP_TOOLCHAIN\bin\cargo.exe"
        $cargoCommand = "$batch $cargo build --locked --offline"
        if($Release){$cargoCommand += ' --release'}
        & cmd.exe /d /c $cargoCommand
        if($LASTEXITCODE -ne 0){throw "Host build exited $LASTEXITCODE"}
    }finally{Pop-Location}
}
