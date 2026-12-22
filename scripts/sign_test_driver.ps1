# Signs the test driver in the given folder with a throwaway certificate and
# makes this computer trust it. Only for disposable test machines: it adds a
# trusted root certificate. Use as Administrator.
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
$file = Join-Path ([IO.Path]::GetTempPath()) 'pbtest.cer'
Export-Certificate -Cert $cert -FilePath $file | Out-Null
foreach ($store in 'Root', 'TrustedPublisher') {
    Import-Certificate -FilePath $file -CertStoreLocation "Cert:\LocalMachine\$store" | Out-Null
}
$signature = Set-AuthenticodeSignature -FilePath $catalog -Certificate $cert -HashAlgorithm SHA256
if ($signature.Status -ne 'Valid') { throw "Signing failed: $($signature.StatusMessage)" }
Write-Output "Signed $catalog"
