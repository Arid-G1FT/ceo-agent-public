param([Parameter(Mandatory)][string]$File)
$ErrorActionPreference='Stop'
$signature=Get-AuthenticodeSignature -LiteralPath $File
if ($signature.Status -ne 'Valid' -or $signature.SignatureType -ne 'Authenticode' -or
    !$signature.SignerCertificate -or !$signature.TimeStamperCertificate) { throw 'embedded signature required' }
$signer=$signature.SignerCertificate; $tsa=$signature.TimeStamperCertificate
Add-Type -Path (Join-Path $PSScriptRoot 'WinEvidence.cs') -IgnoreWarnings -WarningAction SilentlyContinue
$native=[WinEvidence]::Inspect($File)
if ($native[0] -cne [Convert]::ToHexString($signer.RawData) -or
    $native[1] -cne [Convert]::ToHexString($tsa.RawData)) { throw 'native provider and embedded signer disagree' }
$at=[datetime]::Parse($native[2],[cultureinfo]::InvariantCulture,[Globalization.DateTimeStyles]::RoundtripKind)
if ($at.Kind -ne 'Utc' -or $at -gt [datetime]::UtcNow) {throw 'invalid verified time'}
$rdns=@{}
foreach($rdn in $signer.SubjectName.EnumerateRelativeDistinguishedNames()){
 if($rdn.HasMultipleElements){throw 'ambiguous subject'}
 $k=$rdn.GetSingleElementType().Value
 if($rdns.ContainsKey($k)){throw 'duplicate subject field'}
 $rdns[$k]=$rdn.GetSingleElementValue()
}
$expected=@{'2.5.4.3'='Python Software Foundation';'2.5.4.10'='Python Software Foundation';
 '2.5.4.7'='Beaverton';'2.5.4.8'='Oregon';'2.5.4.6'='US'}
foreach($k in $expected.Keys){if($rdns[$k] -cne $expected[$k]){throw 'not the published PSF identity'}}
function HashCert($c){$c.GetCertHashString([System.Security.Cryptography.HashAlgorithmName]::SHA256).ToLowerInvariant()}
function CheckChain($leaf,$eku,$psf){
 $chain=[System.Security.Cryptography.X509Certificates.X509Chain]::new()
 try{
  $p=$chain.ChainPolicy;$p.TrustMode='System';$p.VerificationTime=$at;$p.RevocationMode='Online'
  $p.RevocationFlag='ExcludeRoot';$p.VerificationFlags='NoFlag';$p.UrlRetrievalTimeout=[TimeSpan]::FromSeconds(15)
  $p.ApplicationPolicy.Add([System.Security.Cryptography.Oid]::new($eku)) | Out-Null
  if(!$chain.Build($leaf) -or @($chain.ChainStatus).Count -ne 0 -or $chain.ChainElements.Count -lt 2){throw 'untrusted/unknown chain status'}
  $root=$chain.ChainElements[$chain.ChainElements.Count-1].Certificate
  if($psf -and ($root.GetNameInfo('SimpleName',$false) -cne 'Microsoft Identity Verification Root Certificate Authority 2020' -or (HashCert $root) -cne '5367f20c7ade0e2bca790915056d086b720c33c1fa2a2661acf787e3292e1270')){throw 'unknown PSF root'}
  return (HashCert $root)
 }finally{$chain.Dispose()}
}
$root=CheckChain $signer '1.3.6.1.5.5.7.3.3' $true
$tsaRoot=CheckChain $tsa '1.3.6.1.5.5.7.3.8' $false
$sdk=Join-Path ([Environment]::GetFolderPath('ProgramFilesX86')) 'Windows Kits\10\bin'
$tools=@(Get-ChildItem -LiteralPath $sdk -Directory | Where-Object {$_.Name -match '^10\.0\.\d+\.\d+$'} |
 Sort-Object {[version]$_.Name} -Descending | ForEach-Object {Join-Path $_.FullName 'x64\signtool.exe'} | Where-Object {Test-Path -LiteralPath $_ -PathType Leaf})
if(!$tools.Count -or (Get-AuthenticodeSignature -LiteralPath $tools[0]).Status -ne 'Valid'){throw 'SDK verifier unavailable'}
& $tools[0] verify /pa /all /tw $File | Out-Null
if($LASTEXITCODE -ne 0){throw 'invalid/missing signature or timestamp'}
@{signer=(HashCert $signer);tsa=(HashCert $tsa);root=$root;tsa_root=$tsaRoot;utc=$at.ToString('yyyy-MM-ddTHH:mm:ssZ')} | ConvertTo-Json -Compress
