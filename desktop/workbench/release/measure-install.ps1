param(
    [Parameter(Mandatory)] [string] $Stage,
    [Parameter(Mandatory)] [string] $Installer
)
$ErrorActionPreference = 'Stop'
$root = (Resolve-Path -LiteralPath $Stage).Path
$setup = (Resolve-Path -LiteralPath $Installer).Path
if ($root -notmatch '^E:\\ptwork\\runs\\t15-[a-z0-9-]+$' -or
    !$setup.StartsWith("$root\", [StringComparison]::OrdinalIgnoreCase)) {
    throw 'Installer and sandbox must be within the same T15 isolation root.'
}
$env:TEMP = "$root\temp"
$env:TMP = $env:TEMP
$env:LOCALAPPDATA = "$root\local"
$env:APPDATA = "$root\roam"
$env:PYTHONUTF8 = '1'
$env:PYTHONDONTWRITEBYTECODE = '1'
$install = Join-Path $root 'Workbench App'
if (Test-Path -LiteralPath $install) { throw 'Install directory must be fresh.' }
$timer = [Diagnostics.Stopwatch]::StartNew()
$process = Start-Process -FilePath $setup -ArgumentList "/S /NS /D=$install" -Wait -PassThru -WindowStyle Hidden
$seconds = $timer.Elapsed.TotalSeconds
if ($process.ExitCode -ne 0) { throw "NSIS exited $($process.ExitCode)." }
$exe = Join-Path $install 'respecth-workbench.exe'
$python = Join-Path $install 'managed\core\0.1.0\python.exe'
if (!(Test-Path -LiteralPath $exe) -or !(Test-Path -LiteralPath $python)) {
    throw 'The expected installed shell and core entry points were not found.'
}
$hdf = @()
foreach ($order in @(@('h5py','tables'), @('tables','h5py'))) {
    $result = & $python -I -B "$root\tools\t15_hdf.py" @order "$root\evidence"
    if ($LASTEXITCODE -ne 0) { throw 'Installed HDF5 interoperability failed.' }
    $hdf += $result | ConvertFrom-Json
}
[ordered]@{
    install = $install
    installer_sha256 = (Get-FileHash -LiteralPath $setup).Hash
    installer_bytes = (Get-Item -LiteralPath $setup).Length
    installer_authenticode = [string](Get-AuthenticodeSignature -LiteralPath $setup).Status
    executable_sha256 = (Get-FileHash -LiteralPath $exe).Hash
    executable_authenticode = [string](Get-AuthenticodeSignature -LiteralPath $exe).Status
    installation_seconds = $seconds
    hdf5 = $hdf
} | ConvertTo-Json -Depth 9 | Set-Content -LiteralPath "$root\evidence\install.json" -Encoding utf8NoBOM
