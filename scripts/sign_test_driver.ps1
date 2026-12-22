# Signs the test driver in the given folder with a throwaway certificate, saved
# next to the folder as <folder>.cer. It isn't trusted yet; the test does that.
param([Parameter(Mandatory)][string]$Folder)
$ErrorActionPreference = 'Stop'

$catalog = Join-Path $Folder 'pbtest.cat'
$inf2cat = Get-ChildItem "${env:ProgramFiles(x86)}\Windows Kits\10\bin\*\x86\inf2cat.exe" -ErrorAction SilentlyContinue |
    Select-Object -Last 1
if ($inf2cat) {
    & $inf2cat.FullName "/driver:$Folder" /os:10_X64
    if ($LASTEXITCODE) { throw "inf2cat failed" }
} else {
    New-FileCatalog -Path $Folder -CatalogFilePath $catalog -CatalogVersion 2.0 | Out-Null
}

$cert = New-SelfSignedCertificate -Type CodeSigningCert -Subject 'CN=PrintBridge throwaway test' `
    -CertStoreLocation Cert:\LocalMachine\My
Export-Certificate -Cert $cert -FilePath "$Folder.cer" | Out-Null
$signature = Set-AuthenticodeSignature -FilePath $catalog -Certificate $cert -HashAlgorithm SHA256
if (-not $signature.SignerCertificate) { throw "Signing failed: $($signature.StatusMessage)" }
Write-Output "Signed $catalog"
