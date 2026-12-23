param([Parameter(Mandatory)][string]$File)
$ErrorActionPreference='Stop'
$signature=Get-AuthenticodeSignature -LiteralPath $File
if ($signature.Status -ne 'Valid' -or $signature.SignatureType -ne 'Authenticode' -or
    !$signature.SignerCertificate -or !$signature.TimeStamperCertificate) { throw 'no valid embedded signature and timestamp' }
$signer=$signature.SignerCertificate; $tsa=$signature.TimeStamperCertificate
# Exact legal entity, jurisdiction and registration ID, not the leaf name alone. Reject duplicate/compound RDNs.
$rdns=@{}
foreach($rdn in $signer.SubjectName.EnumerateRelativeDistinguishedNames()) {
    if ($rdn.HasMultipleElements) { throw 'ambiguous signer identity' }
    $id=$rdn.GetSingleElementType().Value
    if ($rdns.ContainsKey($id)) { throw 'ambiguous attribute' }
    $rdns[$id]=$rdn.GetSingleElementValue()
}
$legal='Hangzhou DeepSeek Artificial Intelligence Co., Ltd.'
$required=@{'2.5.4.3'=$legal;'2.5.4.10'=$legal;'2.5.4.6'='CN';'2.5.4.7'='Hangzhou';'2.5.4.5'='91330105MACPN4X08Y';
 '1.3.6.1.4.1.311.60.2.1.3'='CN';'1.3.6.1.4.1.311.60.2.1.2'='Zhejiang'}
foreach($k in $required.Keys) { if ($rdns[$k] -cne $required[$k]) { throw 'publisher is not qualified legal entity' } }
function Assert-Chain($leaf,$eku) {
    $chain=[System.Security.Cryptography.X509Certificates.X509Chain]::new()
    try {
        $p=$chain.ChainPolicy
        $p.TrustMode='System';$p.RevocationMode='Online';$p.RevocationFlag='ExcludeRoot';$p.VerificationFlags='NoFlag'
        $p.UrlRetrievalTimeout=[TimeSpan]::FromSeconds(20)
        $p.ApplicationPolicy.Add([System.Security.Cryptography.Oid]::new($eku)) | Out-Null
        if (!$chain.Build($leaf) -or @($chain.ChainStatus).Count -ne 0 -or $chain.ChainElements.Count -lt 2) {
            throw 'untrusted, expired, unknown revocation, or unavailable chain'
        }
    } finally { $chain.Dispose() }
}
Assert-Chain $signer '1.3.6.1.5.5.7.3.3'
Assert-Chain $tsa '1.3.6.1.5.5.7.3.8'
# Check linked timestamps and file content using the OS's own verification policy, not just an independently valid certificate.
$sdk=Join-Path ${env:ProgramFiles(x86)} 'Windows Kits\10\bin'
$versions=@(Get-ChildItem -LiteralPath $sdk -Directory | Where-Object { $_.Name -match '^10\.0\.\d+\.\d+$' } |
    Sort-Object { [version]$_.Name } -Descending)
$tool=$null
foreach ($v in $versions) { $t=Join-Path $v.FullName 'x64\signtool.exe'; if(Test-Path -LiteralPath $t -PathType Leaf){$tool=$t;break} }
if(!$tool -or (Get-AuthenticodeSignature -LiteralPath $tool).Status -ne 'Valid'){throw 'trusted Windows SDK required'}
& $tool verify /pa /all /tw $File 1>$null
if ($LASTEXITCODE -ne 0) { throw 'missing/invalid timestamp, warning, or untrusted file' }
function Hash-Cert($cert) { $cert.GetCertHashString([System.Security.Cryptography.HashAlgorithmName]::SHA256).ToLowerInvariant() }
@{signer_sha256=(Hash-Cert $signer);tsa_sha256=(Hash-Cert $tsa);registered_org=$rdns['2.5.4.5'];trust='windows_authenticode';
  timestamp='signtool_all_tw';revocation='signer_and_tsa_online_policy'} | ConvertTo-Json -Compress
