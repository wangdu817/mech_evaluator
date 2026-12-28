param(
    [Parameter(Mandatory)] [string] $Stage,
    [Parameter(Mandatory)] [string] $WebViewInstaller,
    [Parameter(Mandatory)] [string] $NsisArchive,
    [Parameter(Mandatory)] [string] $NsisPlugin,
    [switch] $BundleExisting
)
$ErrorActionPreference = 'Stop'
$root = (Resolve-Path -LiteralPath $Stage).Path
if ($root -notmatch '^E:\\ptwork\\runs\\t15-[a-z0-9-]+$' -or
    !$PSScriptRoot.StartsWith("$root\", [StringComparison]::OrdinalIgnoreCase)) {
    throw 'Run from the tracked source mirror in a dedicated T15 build root.'
}
$env:TEMP = "$root\temp"
$env:TMP = $env:TEMP
$env:CI = 'true'
$env:CARGO_HOME = "$root\cargo"
$env:CARGO_TARGET_DIR = "$root\target"
$env:LOCALAPPDATA = "$root\local"
$env:RUSTUP_HOME = "$root\rustup"
$env:PATH = "$root\rustup\toolchains\1.85.0-x86_64-pc-windows-msvc\bin;$env:PATH"
$env:CARGO_NET_OFFLINE = 'true'
$env:RESPECTH_T15_WEBVIEW2 = (Resolve-Path -LiteralPath $WebViewInstaller).Path

function Verify-Hash($Path, $Algorithm, $Expected) {
    if ((Get-FileHash -LiteralPath $Path -Algorithm $Algorithm).Hash -ne $Expected) {
        throw "Hash mismatch: $Path"
    }
}
Verify-Hash $NsisArchive 'SHA1' '057E83C7D82462EC394AF76C87D06733605543D4'
Verify-Hash $NsisPlugin 'SHA1' 'B053B2E5FDB97257954C8F935D80964F056520AE'
Verify-Hash $env:RESPECTH_T15_WEBVIEW2 'SHA256' '4D564AC24278C17364102D5A4E9470A72D1A2674DF356793EC43204CA73EE62F'
$signature = Get-AuthenticodeSignature -LiteralPath $env:RESPECTH_T15_WEBVIEW2
if ($signature.Status -ne 'Valid' -or $signature.SignerCertificate.Subject -notmatch '^CN=Microsoft Corporation,') {
    throw 'The pinned WebView2 package requires a valid Microsoft signature.'
}
$tools = "$root\target\.tauri\NSIS"
if (!(Test-Path -LiteralPath "$tools\makensis.exe")) {
    Expand-Archive -LiteralPath $NsisArchive -DestinationPath "$root\temp\nsis"
    $maker = @(Get-ChildItem "$root\temp\nsis" -Filter makensis.exe -Recurse -File |
        Where-Object { $_.Directory.Name -ne 'Bin' })
    if ($maker.Count -ne 1) { throw 'Unexpected NSIS archive layout.' }
    New-Item -ItemType Directory -Path $tools -Force | Out-Null
    Copy-Item "$($maker[0].Directory.FullName)\*" $tools -Recurse
}
Verify-Hash "$tools\makensis.exe" 'SHA256' '94165A775C8D2A8FF4EA39FCD4E2CBCE0F0C0269284CD83A4D347C89D7B4B520'
Verify-Hash "$tools\Bin\makensis.exe" 'SHA256' '38DA02905AC5DBE2A7EFA90699574D466F64C9A9BA63757ED6B991393BBD9BF0'
$plugins = "$tools\Plugins\x86-unicode\additional"
New-Item -ItemType Directory -Path $plugins -Force | Out-Null
Copy-Item -LiteralPath $NsisPlugin -Destination "$plugins\nsis_tauri_utils.dll" -Force
$core = "$root\managed\core\0.1.0"
if (!(Test-Path -LiteralPath "$core\python.exe") -or !(Test-Path -LiteralPath "$core\app\pyteck\respecth\workspace_service.py")) {
    throw 'Managed core payload is incomplete.'
}

# Build an explicit file map. Tauri CLI 2.8.4 otherwise preserves the
# absolute directory prefix for this Windows directory resource.
$resources = @{ "$PSScriptRoot\manage.ps1" = 'manage.ps1' }
foreach ($file in Get-ChildItem -LiteralPath $core -Recurse -File) {
    $relative = [IO.Path]::GetRelativePath($core,$file.FullName).Replace('\','/')
    $resources.Add($file.FullName, "managed/core/0.1.0/$relative")
}
$override = @{
    bundle = @{
        useLocalToolsDir = $true
        publisher = 'PyTeCK'
        resources = $resources
        windows = @{
            nsis = @{compression = 'zlib'; installerHooks = "$PSScriptRoot\webview2.nsh"}
            webviewInstallMode = @{type = 'skip'; silent = $null}
        }
    }
}
$config = "$root\temp\t15-bundle.json"
$override | ConvertTo-Json -Depth 10 | Set-Content -LiteralPath $config -Encoding utf8NoBOM
$node = 'D:\Program Files\nodejs\node.exe'
$vc = "$root\build-vc.cmd"
Push-Location (Split-Path $PSScriptRoot)
try {
    $cli = "$root\frontend\node_modules\@tauri-apps\cli\tauri.js"
    if ($BundleExisting) {
        & $vc $node $cli bundle --config $config --bundles nsis
    } else {
        & $vc $node $cli build --config $config --bundles nsis -- --locked --offline
    }
    if ($LASTEXITCODE -ne 0) { throw "Tauri NSIS bundler exited $LASTEXITCODE." }
} finally {
    Pop-Location
}

