$ErrorActionPreference = "Stop"
$root = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot "..")).Path
$finder = Join-Path ${env:ProgramFiles(x86)} 'Microsoft Visual Studio\Installer\vswhere.exe'
$vs = & $finder -latest -products '*' -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath
if (!$vs) { throw "Windows Desktop C++ Build Tools required" }
Import-Module (Join-Path $vs 'Common7\Tools\Microsoft.VisualStudio.DevShell.dll')
Enter-VsDevShell -VsInstallPath $vs -SkipAutomaticLocation -DevCmdArguments '-arch=amd64 -host_arch=amd64' | Out-Null
$output = Join-Path $root 'build'
New-Item -ItemType Directory -Force -Path $output | Out-Null
Push-Location -LiteralPath $output
try {
    $env:VSLANG = '1033'
    & cl.exe /nologo /std:c++20 /EHsc /utf-8 /O2 /W4 /permissive- /guard:cf /Fe:owner_consent.exe (Join-Path $PSScriptRoot 'owner_consent.cpp') windowsapp.lib user32.lib
    if ($LASTEXITCODE -ne 0) { throw "Windows consent adapter build failed" }
    (Get-FileHash -LiteralPath ".\owner_consent.exe" -Algorithm SHA256).Hash.ToLowerInvariant()
} finally {
    Pop-Location
}
