<#
.SYNOPSIS
Authenticode-sign release executables with a code-signing certificate in Cert:\CurrentUser\My.

.DESCRIPTION
Uses SignTool from the installed Windows SDK. ASCII-only source for Windows PowerShell 5.1.
The private key is read from the Windows certificate store and is never exported or logged.
Pass -Thumbprint to use another code-signing certificate available to the current user.
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string[]]$Paths,
    [string]$Thumbprint = '',
    [string]$TimestampUrl = 'http://timestamp.digicert.com'
)
$ErrorActionPreference = 'Continue'
$root = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
if (-not $Thumbprint) {
    $thumbFile = Join-Path $root 'signing\cert-thumbprint.txt'
    if (-not (Test-Path -LiteralPath $thumbFile)) {
        throw "No certificate thumbprint supplied and $thumbFile is missing."
    }
    $Thumbprint = (Get-Content -LiteralPath $thumbFile -Raw).Trim()
}
$Thumbprint = $Thumbprint.ToUpperInvariant()
$cert = Get-ChildItem Cert:\CurrentUser\My -CodeSigningCert -ErrorAction SilentlyContinue |
    Where-Object { $_.Thumbprint -eq $Thumbprint -and $_.HasPrivateKey } | Select-Object -First 1
if (-not $cert) {
    throw "No code-signing certificate with a private key was found for $Thumbprint in Cert:\CurrentUser\My."
}
if ($cert.NotAfter -le (Get-Date)) { throw "The code-signing certificate has expired." }
$signtoolCommand = Get-Command signtool.exe -ErrorAction SilentlyContinue
if ($signtoolCommand) {
    $signtool = $signtoolCommand.Source
} else {
    $candidate = Get-ChildItem 'C:\Program Files (x86)\Windows Kits\10\bin' -Filter signtool.exe -Recurse -ErrorAction SilentlyContinue |
        Where-Object { $_.FullName -match '\\x64\\' } | Sort-Object FullName -Descending | Select-Object -First 1
    if (-not $candidate) { throw 'signtool.exe was not found. Install the Windows SDK signing tools.' }
    $signtool = $candidate.FullName
}
Write-Output "Certificate: $($cert.Subject) | SHA-1 $($cert.Thumbprint) | expires $($cert.NotAfter.ToString('yyyy-MM-dd'))"
foreach ($item in $Paths) {
    $resolved = (Resolve-Path -LiteralPath $item).Path
    if (-not (Test-Path -LiteralPath $resolved -PathType Leaf)) { throw "Not a file: $resolved" }
    $signArgs = @('sign', '/v', '/fd', 'SHA256')
    if ($TimestampUrl) { $signArgs += @('/tr', $TimestampUrl, '/td', 'SHA256') }
    $signArgs += @('/sha1', $cert.Thumbprint, $resolved)
    & $signtool @signArgs
    if ($LASTEXITCODE -ne 0) { throw "SignTool failed for $resolved (exit $LASTEXITCODE)." }
}
