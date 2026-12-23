param([Parameter(Mandatory)][string]$Directory)
$ErrorActionPreference='Stop'
# New inert database in a unique, already allocated hosted scratch directory.
# No bundles, executable payloads, registry, installation, or custom actions.
$folder=(Get-Item -LiteralPath $Directory -Force)
if($env:RUNNER_ENVIRONMENT -cne 'github-hosted' -or $env:RUNNER_OS -cne 'Windows' -or
   $env:GITHUB_REPOSITORY_ID -cne '1507214110' -or $folder.Name -cne 'reader-control' -or
   $folder.Parent.Name -notlike 'psf314-*' -or $folder.Parent.Parent.FullName -ne (Get-Item -LiteralPath $env:RUNNER_TEMP).FullName -or
   @((Get-ChildItem -LiteralPath $folder.FullName -Force)).Count -ne 0){throw 'only new hosted fixture allowed'}
# IDT table exports: three header rows then data. Uppercase type = nullable.
$spec=[ordered]@{
 Directory=@('Directory|Directory_Parent|DefaultDir','s72|S72|s255','Directory|Directory','TARGETDIR||SourceDir','InstallDirectory|TARGETDIR|.','Lib|InstallDirectory|Lib')
 Component=@('Component|Directory_','s72|s72','Component|Component','component1|Lib')
 File=@('File|Component_|FileName|FileSize|Sequence|Attributes','s72|s72|s255|i4|i2|I2','File|File','file1|component1|alpha.py|3|1|')
 Media=@('DiskId|LastSequence|Cabinet','i2|i2|S255','Media|DiskId','1|0|','2|1|#cab1')
}
$wi=New-Object -ComObject WindowsInstaller.Installer
$path=Join-Path $folder.FullName 'fixture.msi'
$db=$wi.OpenDatabase($path,3)
try {
 foreach($k in $spec.Keys){
   $f=$k+'.idt';$text=($spec[$k] -join "`r`n").Replace('|',"`t")+"`r`n"
   [IO.File]::WriteAllText((Join-Path $folder.FullName $f),$text,[Text.Encoding]::ASCII)
   [void]$db.Import($folder.FullName,$f)
 }
 [void]$db.Commit()
} finally { [void][Runtime.InteropServices.Marshal]::FinalReleaseComObject($db) }
& (Join-Path $PSScriptRoot 'msi-map.ps1') -Msi $path
