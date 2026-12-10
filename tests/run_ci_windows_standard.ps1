# CI controller for the standard-user shard. Never change the invoking account or its token.
$ErrorActionPreference = 'Stop'
if ($env:GITHUB_ACTIONS -ne 'true' -or $env:RUNNER_ENVIRONMENT -ne 'github-hosted' -or $env:RUNNER_OS -ne 'Windows') {
    throw 'This controller is only for a disposable GitHub-hosted Windows VM.'
}
if ($env:VALIDATION_SHA -notmatch '^[0-9a-f]{40}$' -or (git rev-parse HEAD) -ne $env:VALIDATION_SHA -or
    $env:GITHUB_RUN_ATTEMPT -notmatch '^[1-9][0-9]*$') { throw 'Unknown validation revision or attempt.' }

$name = 'sbtd' + [guid]::NewGuid().ToString('N').Substring(0,12)
$secret = ConvertTo-SecureString ('aA9!' + [Convert]::ToBase64String([Security.Cryptography.RandomNumberGenerator]::GetBytes(32))) -AsPlainText -Force
$user = New-LocalUser -Name $name -Password $secret -AccountExpires (Get-Date).AddHours(2)
try {
    $users = Get-LocalGroup -SID 'S-1-5-32-545'
    if ($user.SID.Value -notin @((Get-LocalGroupMember -Group $users).SID.Value)) {
        Add-LocalGroupMember -Group $users -Member $user
    }
    $root = Join-Path $env:ProgramData $name
    $out = Join-Path $root 'reports'
    $src = Join-Path $root 'source'
    New-Item -Type Directory -Path $root | Out-Null
    & icacls.exe $root '/inheritance:r' '/grant:r' '*S-1-5-18:(OI)(CI)F' '*S-1-5-32-544:(OI)(CI)F' ('*' + $user.SID.Value + ':(OI)(CI)RX') | Out-Null
    if ($LASTEXITCODE) { throw 'Cannot secure the controller directory.' }
    New-Item -Type Directory -Path $out,$src | Out-Null
    & icacls.exe $out '/grant:r' ('*' + $user.SID.Value + ':(OI)(CI)M') | Out-Null
    if ($LASTEXITCODE) { throw 'Cannot prepare the native report directory.' }
    # No .git credentials or writable source in the child's workspace.
    git archive --format=tar --output="$root/source.tar" $env:VALIDATION_SHA
    if ($LASTEXITCODE) { throw 'Cannot export the tested revision.' }
    tar.exe -xf "$root/source.tar" -C $src
    if ($LASTEXITCODE) { throw 'Cannot extract the tested revision.' }
    @{sid=$user.SID.Value; python=(Get-Command python.exe).Source; sha=$env:VALIDATION_SHA; attempt=$env:GITHUB_RUN_ATTEMPT} |
        ConvertTo-Json | Set-Content -LiteralPath "$root/context.json" -Encoding utf8
    @'
$ErrorActionPreference = 'Stop'
$context = Get-Content -Raw -LiteralPath "$PSScriptRoot/context.json" | ConvertFrom-Json
$id = [Security.Principal.WindowsIdentity]::GetCurrent()
$principal = [Security.Principal.WindowsPrincipal]::new($id)
if ($id.User.Value -ne $context.sid -or $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) { exit 41 }
$profileDir = [Environment]::GetFolderPath('UserProfile')
if ([string]::IsNullOrWhiteSpace($profileDir)) { exit 42 }
$env:USERPROFILE = $env:HOME = $profileDir
$env:TEMP = $env:TMP = Join-Path $profileDir 'AppData\Local\Temp'
[void][IO.Directory]::CreateDirectory($env:TEMP)
$env:VALIDATION_SHA = $context.sha
$env:GITHUB_RUN_ATTEMPT = $context.attempt
$env:GITHUB_ACTIONS = 'true'
$env:GIT_CONFIG_NOSYSTEM = '1'
$env:DO_NOT_TRACK = '1'
$env:PYTHONDONTWRITEBYTECODE = '1'
$env:PATH = (Split-Path $context.python) + ';' + [Environment]::GetEnvironmentVariable('PATH','Machine')
Set-Location -LiteralPath "$PSScriptRoot/source"
& $context.python -I -B tests/run_ci.py --platform windows --shard 5 --shards 5 --windows-standard-user-shard --output "$PSScriptRoot/reports"
exit $LASTEXITCODE
'@ | Set-Content -LiteralPath "$root/run.ps1" -Encoding ascii
    $credential = [PSCredential]::new("$env:COMPUTERNAME\$name", $secret)
    $shell = "$env:SystemRoot\System32\WindowsPowerShell\v1.0\powershell.exe"
    $child = Start-Process -FilePath $shell -ArgumentList @('-NoProfile','-NonInteractive','-File',('"' + $root + '\run.ps1"')) -Credential $credential -LoadUserProfile -UseNewEnvironment -WorkingDirectory $root -Wait -PassThru
    $exitCode = $child.ExitCode
    $missing = @()
    $destination = Join-Path $env:RUNNER_TEMP 'validation'
    [void][IO.Directory]::CreateDirectory($destination)
    if ((Get-Item -LiteralPath $out).Attributes -band [IO.FileAttributes]::ReparsePoint) { throw 'Unsafe report directory.' }
    foreach ($leaf in 'windows-5.inventory.json','windows-5.json','windows-5.md') {
        $file = Join-Path $out $leaf
        if (!(Test-Path -LiteralPath $file)) {
            $missing += $leaf
            continue
        }
        $item = Get-Item -LiteralPath $file
        if ($item.PSIsContainer -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) { throw 'Unsafe report file.' }
        [IO.File]::Copy($item.FullName, (Join-Path $destination $leaf), $false)
    }
    if ($exitCode -ne 0 -or $missing.Count) {
        $failure = @{source_sha=$env:VALIDATION_SHA; run_attempt=$env:GITHUB_RUN_ATTEMPT; exit_code=$exitCode; missing=$missing}
        $failure | ConvertTo-Json | Set-Content -LiteralPath "$destination/standard-user-failure.json" -Encoding utf8
        throw "Native standard-user shard failed (exit $exitCode; missing: $($missing -join ', '))."
    }
} finally {
    Remove-LocalUser -SID $user.SID -ErrorAction Stop
    $secret.Dispose()
}
