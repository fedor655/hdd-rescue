# Keeps Windows (including Modern Standby laptops) from sleeping or turning the display off while a
# long rescue runs. Changes no power settings; the request ends when this process exits.
# Stops after MaxHours, or earlier when StopFile appears (e.g. the NIGHT_DONE flag written by night.sh).
param([int]$MaxHours = 12, [string]$StopFile = '')
Add-Type -Namespace W -Name P -MemberDefinition '[DllImport("kernel32.dll")] public static extern uint SetThreadExecutionState(uint f);'
# ES_CONTINUOUS | ES_SYSTEM_REQUIRED | ES_DISPLAY_REQUIRED
$r = [W.P]::SetThreadExecutionState([uint32]2147483651)
"keep-awake on at $(Get-Date -Format T) (previous state $r)"
$end = (Get-Date).AddHours($MaxHours)
while ((Get-Date) -lt $end) {
    if ($StopFile -and (Test-Path -LiteralPath $StopFile)) { "stop file found"; break }
    Start-Sleep -Seconds 60
}
[void][W.P]::SetThreadExecutionState([uint32]2147483648)
"keep-awake off at $(Get-Date -Format T)"
