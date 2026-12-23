param([Parameter(Mandatory)][string]$Destination)
$ErrorActionPreference = 'Stop'
$commit='b88c6bc09339de32f7d18bbab900686b244f42ba'
if (Test-Path -LiteralPath $Destination) { throw 'source must be newly created' }
# The VS toolchain and git are trusted components of the disposable, standard Microsoft-hosted runner.
$git=Join-Path $env:ProgramFiles 'Git\cmd\git.exe'
& $git init -q $Destination
if ($LASTEXITCODE) { throw 'init failed' }
& $git -C $Destination -c fetch.fsckObjects=true fetch --quiet --no-tags --depth=1 https://github.com/ip7z/7zip.git $commit
if ($LASTEXITCODE) { throw 'source fetch failed' }
& $git -C $Destination checkout --quiet --detach FETCH_HEAD
if ($LASTEXITCODE) { throw 'checkout failed' }
if ((& $git -C $Destination --no-replace-objects rev-parse HEAD) -cne $commit -or
    (& $git -C $Destination status --porcelain --untracked-files=all --ignored)) { throw 'wrong/dirty unpacker source' }
$finder=Join-Path ${env:ProgramFiles(x86)} 'Microsoft Visual Studio\Installer\vswhere.exe'
$vs=& $finder -latest -products '*' -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath
if (!$vs) { throw 'MSVC x64 required' }
Import-Module (Join-Path $vs 'Common7\Tools\Microsoft.VisualStudio.DevShell.dll')
Enter-VsDevShell -VsInstallPath $vs -SkipAutomaticLocation -DevCmdArguments '-arch=amd64 -host_arch=amd64' | Out-Null
$nmake=(Get-Command nmake.exe -CommandType Application).Source
if (!$nmake.StartsWith(($vs+'\'),[StringComparison]::OrdinalIgnoreCase)) { throw 'unexpected compiler tooling' }
$target=Join-Path $Destination 'CPP\7zip\Bundles\Alone2'
Push-Location -LiteralPath $target
try {
    & $nmake /nologo PLATFORM=x64 1>$null
    if ($LASTEXITCODE) { throw 'build failed' }
} finally { Pop-Location }
$products=@(Get-ChildItem -LiteralPath $target -Recurse -File -Filter '7zz.exe')
if ($products.Count -ne 1) { throw 'ambiguous unpacker' }
Write-Output $products[0].FullName
