# Run elevated. Attaches a whole physical disk to WSL2 without mounting any filesystem (--bare),
# after checking that disk number really is the expected model.
param([Parameter(Mandatory)][int]$DiskNumber, [Parameter(Mandatory)][string]$Model)
$log = Join-Path $PSScriptRoot 'wsl-mount.log'
$env:WSL_UTF8 = 1
"=== $(Get-Date) disk $DiskNumber ===" | Out-File $log -Encoding utf8
$d = Get-CimInstance Win32_DiskDrive -Filter "Index=$DiskNumber"
"model: $($d.Model)  size: $($d.Size)" | Out-File $log -Append -Encoding utf8
if ($d.Model -notmatch [regex]::Escape($Model)) {
    "ABORT: disk $DiskNumber is '$($d.Model)', not '$Model'" | Out-File $log -Append -Encoding utf8; exit 1
}
wsl.exe --mount "\\.\PHYSICALDRIVE$DiskNumber" --bare 2>&1 | Out-File $log -Append -Encoding utf8
"exit: $LASTEXITCODE" | Out-File $log -Append -Encoding utf8
