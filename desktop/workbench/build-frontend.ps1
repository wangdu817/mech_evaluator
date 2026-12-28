param([Parameter(Mandatory)] [string] $Stage)
$ErrorActionPreference = 'Stop'
$staging = (Resolve-Path -LiteralPath $Stage).Path
if ($staging -notmatch '^E:\\ptwork\\runs\\t(?:09|11|12b|15)-[a-z0-9-]+$') { throw 'Dedicated short test root required' }
$env:TEMP = "$staging\temp"
$env:TMP = $env:TEMP
$frontend = Join-Path $staging 'frontend'
$node = 'D:\Program Files\nodejs\node.exe'
$npxModules = "$frontend\node_modules"
if (!(Test-Path -LiteralPath "$npxModules\typescript\bin\tsc")) { throw 'Install the locked dependencies in Stage/frontend first' }
robocopy "$PSScriptRoot\src" "$frontend\src" /E /R:0 /W:0 /NFL /NDL /NJH /NJS /NP
if ($LASTEXITCODE -gt 7) { throw 'Could not copy frontend sources' }
Copy-Item -LiteralPath "$PSScriptRoot\tsconfig.json" -Destination "$frontend\tsconfig.json"
& $node "$npxModules\typescript\bin\tsc" --noEmit -p "$frontend\tsconfig.json"
if ($LASTEXITCODE -ne 0) { throw 'Frontend type checking failed' }
$destination = "$PSScriptRoot\dist"
[IO.Directory]::CreateDirectory($destination) | Out-Null
& $node "$npxModules\esbuild\bin\esbuild" "$frontend\src\main.tsx" --bundle --minify --target=es2022 --format=iife "--outfile=$destination\workbench.js"
if ($LASTEXITCODE -ne 0) { throw 'Could not bundle workbench' }
& $node "$npxModules\esbuild\bin\esbuild" "$frontend\src\scope\filter-worker.ts" --bundle --minify --target=es2022 --format=iife "--outfile=$destination\filter-worker.js"
if ($LASTEXITCODE -ne 0) { throw 'Could not bundle worker' }
Copy-Item -LiteralPath "$PSScriptRoot\index.html" -Destination "$destination\index.html"
Copy-Item -LiteralPath "$PSScriptRoot\src\workbench.css" -Destination "$destination\workbench.css"
