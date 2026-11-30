# Run elevated. Makes a failing disk come up OFFLINE in Windows (no volume, no drive letter,
# no reads by Explorer, indexing or BitLocker), so Windows does not hammer it and it can be
# passed to WSL or read raw. Two independent switches:
#   1) SAN policy OfflineAll: newly discovered disks stay offline (undo: diskpart "san policy=OnlineAll");
#   2) the Partmgr "Attributes" offline bit for one specific disk instance (undo: set it back to 0).
# Find the instance id in Device Manager > disk > Details > "Device instance path",
# e.g. 'SCSI\Disk&Ven_VENDOR&Prod_MODEL\7&1a2b3c4d&0&000000'.
param([Parameter(Mandatory)][string]$InstanceId)
$log = Join-Path $PSScriptRoot 'offline-prep.log'
"=== $(Get-Date) ===" | Out-File $log -Encoding utf8

$dp = Join-Path $PSScriptRoot 'dp-san.txt'
'san' | Out-File $dp -Encoding ascii
"--- SAN policy BEFORE ---" | Out-File $log -Append -Encoding utf8
diskpart /s $dp 2>&1 | Out-File $log -Append -Encoding utf8
'san policy=OfflineAll' | Out-File $dp -Encoding ascii
"--- set OfflineAll ---" | Out-File $log -Append -Encoding utf8
diskpart /s $dp 2>&1 | Out-File $log -Append -Encoding utf8

$key = "HKLM:\SYSTEM\CurrentControlSet\Enum\$InstanceId\Device Parameters\Partmgr"
"--- Partmgr Attributes of $InstanceId ---" | Out-File $log -Append -Encoding utf8
try {
    $before = (Get-ItemProperty -LiteralPath $key -Name Attributes -ErrorAction Stop).Attributes
    "before: $before" | Out-File $log -Append -Encoding utf8
    Set-ItemProperty -LiteralPath $key -Name Attributes -Value 1 -Type DWord -ErrorAction Stop
    "after: $((Get-ItemProperty -LiteralPath $key -Name Attributes).Attributes)" | Out-File $log -Append -Encoding utf8
} catch { "ERROR: $_" | Out-File $log -Append -Encoding utf8 }
"DONE" | Out-File $log -Append -Encoding utf8
