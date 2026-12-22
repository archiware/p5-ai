#requires -Version 5.1
<#
.SYNOPSIS
Sets up access to Archiware P5 on Windows.
.EXAMPLE
.\p5-connect.ps1
.EXAMPLE
.\p5-connect.ps1 -Url https://p5.example.org:8000 -File "$HOME\.p5netrc"
#>
[CmdletBinding()]
param(
    [string]$Url,
    [string]$File = (Join-Path $HOME '.p5netrc')
)
$ErrorActionPreference = 'Stop'
if ($env:OS -ne 'Windows_NT') { throw 'This script requires Windows.' }
$curl = (Get-Command curl.exe -CommandType Application | Select-Object -First 1).Source
$versionLine = (& $curl -q --version)[0]
if ($versionLine -notmatch '^curl (\d+\.\d+\.\d+)' -or [version]$Matches[1] -lt [version]'7.84.0') {
    throw 'Quotes in the access file require curl.exe 7.84.0 or later.'
}
$target = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($File)
$folder = [IO.Path]::GetDirectoryName($target)
if (![IO.Directory]::Exists($folder) -or [IO.Directory]::Exists($target)) {
    throw 'Please give a file name in an existing folder.'
}
$replace = [IO.File]::Exists($target)
if ($replace) {
    if ((Read-Host "Replace the access file $target after a successful login? [y/N]") -notmatch '^(y|yes)$') {
        return
    }
}
# Renaming within the same folder keeps the protected ACL of the new file.
if (-not ('P5LocalFile' -as [type])) {
    Add-Type -TypeDefinition @'
using System.Runtime.InteropServices;
public static class P5LocalFile {
    [DllImport("kernel32.dll", CharSet=CharSet.Unicode, SetLastError=true)]
    public static extern bool MoveFileEx(string source, string destination, uint flags);
}
'@
}
function ConvertTo-NetrcValue([string]$Value) {
    if ($Value -match '[\x00-\x1f]') { throw 'Control characters are not allowed in the login data.' }
    return '"' + $Value.Replace('\','\\').Replace('"','\"') + '"'
}
$sid = [Security.Principal.WindowsIdentity]::GetCurrent().User
$acl = [Security.AccessControl.FileSecurity]::new()
$acl.SetAccessRuleProtection($true, $false)
$acl.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new($sid, 'FullControl', 'Allow'))
Write-Host "Archiware P5 – the password is stored in plain text in $target."
Write-Host 'The file permissions are restricted to your Windows account.'
while ($true) {
    if (!$Url) { $Url = Read-Host 'P5 address [http://127.0.0.1:8000]' }
    if (!$Url) { $Url = 'http://127.0.0.1:8000' }
    $raw = $Url.Trim()
    $Url = $null
    if ($raw -notmatch '://') { $raw = 'http://' + $raw }
    $uri = $null
    if (![uri]::TryCreate($raw, [UriKind]::Absolute, [ref]$uri) -or
        $uri.Scheme -notin @('http','https') -or !$uri.Host -or $uri.UserInfo -or
        $uri.AbsolutePath -ne '/' -or $uri.Query -or $uri.Fragment -or $raw -match '[\s\\@]') {
        Write-Warning 'Please enter only server address and port, without a path or login data.'
        continue
    }
    $machine = $uri.IdnHost
    $base = $uri.GetLeftPart([UriPartial]::Authority)
    if ($uri.Scheme -eq 'http' -and !$uri.IsLoopback) {
        if ((Read-Host "HTTP sends the password unencrypted to $base. Continue? [y/N]") -notmatch '^(y|yes)$') { continue }
    }
    $userName = Read-Host 'P5 user [admin]'
    if (!$userName) { $userName = 'admin' }
    $tmp = Join-Path $folder ([IO.Path]::GetRandomFileName())
    $owned = $false
    try {
        $stream = [IO.File]::Open($tmp, 'CreateNew', 'Write', 'None')
        $owned = $true
        $stream.Dispose()
        # Protect the empty file first, then ask for the password.
        Set-Acl -LiteralPath $tmp -AclObject $acl
        # Inheritance off and exactly one rule for the user's own account (no text comparison of the SDDL).
        $actual = Get-Acl -LiteralPath $tmp
        $rules = @($actual.GetAccessRules($true, $true, [Security.Principal.SecurityIdentifier]))
        if (!$actual.AreAccessRulesProtected -or $rules.Count -ne 1 -or
            $rules[0].IdentityReference -ne $sid -or $rules[0].AccessControlType -ne 'Allow') {
            throw 'The file permissions could not be verified.'
        }
        $secret = Read-Host 'P5 password' -AsSecureString
        try {
            if (!$secret.Length) { throw 'The password must not be empty.' }
            $ptr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secret)
            try {
                $password = ConvertTo-NetrcValue ([Runtime.InteropServices.Marshal]::PtrToStringBSTR($ptr))
                $login = ConvertTo-NetrcValue $userName
                $lines = @("# url $base", "machine $machine login $login password $password")
                [IO.File]::WriteAllLines($tmp, $lines, [Text.UTF8Encoding]::new($false))
            } finally {
                $password = $lines = $null
                [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($ptr)
            }
        } finally { $secret.Dispose() }
        Write-Host "Checking the connection to $base ..."
        $reply = @(& $curl -q -s --max-time 15 --netrc-file $tmp -w '\n%{http_code}' "$base/rest/v1/general/srvinfo")
        $rc = $LASTEXITCODE
        if ($rc -ne 0) {
            $reason = switch ($rc) {
                6 { 'Unknown server name' }
                7 { 'Server or port not reachable' }
                28 { 'Timeout' }
                60 { 'HTTPS certificate not trusted' }
                default { 'Connection error' }
            }
            Write-Warning "$reason (curl $rc)."
        } elseif ($reply[-1] -eq '200') {
            $info = $null
            try { $info = ($reply[0..($reply.Count-2)] -join ' ') | ConvertFrom-Json } catch { $info = $null }
            if ($info.lexxvers) {
                if (![P5LocalFile]::MoveFileEx($tmp, $target, [uint32]$replace)) {
                    throw [ComponentModel.Win32Exception]::new([Runtime.InteropServices.Marshal]::GetLastWin32Error())
                }
                $owned = $false
                Write-Host "Connected to P5 $($info.lexxvers) on $base."
                Write-Host "Access file saved in $target"
                return
            }
            Write-Warning 'Not a valid P5 answer. Please check address and port.'
        } elseif ($reply[-1] -in @('400','401','403')) {
            Write-Warning 'Request refused. Please check login and permissions.'
        } else { Write-Warning "P5 request failed (HTTP $($reply[-1]))." }
    } finally {
        if ($owned) { [IO.File]::Delete($tmp) }
    }
    $choice = Read-Host 'Log in again [Enter], other address [A] or quit [Q]'
    if ($choice -match '^q') { return }
    if ($choice -notmatch '^a') { $Url = $base }
}
