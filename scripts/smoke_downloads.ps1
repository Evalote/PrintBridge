# Tests the downloadable Windows programs: the server starts, and the agent adds
# a printer with the standard Windows driver. Run as Administrator on a
# disposable machine:
#     ./scripts/smoke_downloads.ps1 -Server <server.exe> -Agent <agent.exe>
param([Parameter(Mandatory)][string]$Server, [Parameter(Mandatory)][string]$Agent)
$ErrorActionPreference = 'Stop'

$base = 'http://127.0.0.1:8897'
$expected = (Get-Item $Server).VersionInfo.ProductVersion
foreach ($program in $Server, $Agent) {
    $version = & $program --version
    Write-Output $version
    if ($LASTEXITCODE -or -not $version.EndsWith(" $expected")) { throw "$program reports '$version', not $expected" }
}

$env:PRINTBRIDGE_DATA_DIR = Join-Path ([IO.Path]::GetTempPath()) "pb-smoke-$PID"
$process = Start-Process $Server -ArgumentList '--host', '127.0.0.1', '--port', '8897' -NoNewWindow -PassThru
try {
    foreach ($try in 1..60) {
        try { Invoke-RestMethod "$base/api/printers" | Out-Null; break } catch { Start-Sleep -Milliseconds 500 }
    }
    if ((Invoke-WebRequest "$base/" -UseBasicParsing).Content -notmatch "Version $expected") { throw 'The console page is broken' }
    $package = Join-Path $PSScriptRoot '../tests/packages/driver.7z'
    $driver = curl.exe -fsS -F "file=@$package" "$base/api/drivers"
    if ("$driver" -notmatch 'PrintBridge Test Driver') { throw "The server can't open a .7z driver package" }
    $body = @{ name = 'PB Smoke'; printer_uri = 'ipp://127.0.0.1/ipp/print' } | ConvertTo-Json
    $printer = Invoke-RestMethod "$base/api/printers" -Method Post -ContentType 'application/json' -Body $body
    & $Agent --server $base --code $printer.quick_code --device-name smoke-box
    if ($LASTEXITCODE) { throw 'The agent failed' }
    Get-Printer -Name PB_Smoke | Format-Table Name, DriverName, PortName
    if (@(Invoke-RestMethod "$base/api/devices").Count -ne 1) { throw 'The server did not record this computer' }
    $account = @{ username = 'admin'; password = 'smoke-test-1' } | ConvertTo-Json
    Invoke-RestMethod "$base/api/users" -Method Post -ContentType 'application/json' -Body $account | Out-Null
    Invoke-RestMethod "$base/auth/login/local" -Method Post -ContentType 'application/json' -Body $account -SessionVariable session | Out-Null
    Invoke-RestMethod "$base/api/settings/https" -Method Put -ContentType 'application/json' -WebSession $session `
        -Body (@{ addresses = '192.168.1.10' } | ConvertTo-Json) | Out-Null
    $output = & $Agent --server $base --code $printer.quick_code --device-name smoke-box
    $output
    if ($LASTEXITCODE -or "$output" -notmatch 'connection is encrypted') { throw 'The agent did not switch to HTTPS' }
    if (@(Invoke-RestMethod "$base/api/devices" -WebSession $session).Count -ne 1) { throw 'The agent lost its key when it switched to HTTPS' }
    Write-Output 'PASSED'
} finally {
    taskkill /PID $process.Id /T /F | Out-Null
    Remove-Printer -Name PB_Smoke -ErrorAction SilentlyContinue
}
