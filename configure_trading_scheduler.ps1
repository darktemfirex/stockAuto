# Run from an administrator PowerShell after registering the trading tasks.
[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'
$names = @(
    'stockAuto-KR-Buy-1520'
    'stockAuto-KR-Sell-0930'
    'stockAuto-US-Buy-Summer-0430'
    'stockAuto-US-Buy-Winter-0530'
    'stockAuto-US-Sell-Summer-2300'
    'stockAuto-US-Sell-Winter-0000'
)
$channel = 'Microsoft-Windows-TaskScheduler/Operational'
$tasks = @(Get-ScheduledTask -TaskPath '\' -TaskName $names)
if ($tasks.Count -ne $names.Count) {
    throw 'Register all six stockAuto trading tasks before running this script.'
}

$pending = @($tasks | Where-Object { $_.Principal.LogonType -ne 'S4U' })
foreach ($task in $pending) {
    if ($task.Principal.LogonType -ne 'Interactive') {
        throw "Unexpected logon type for $($task.TaskName)."
    }
}

& wevtutil.exe sl $channel /e:true
if ($LASTEXITCODE -ne 0 -or -not (Get-WinEvent -ListLog $channel).IsEnabled) {
    throw 'Could not enable Task Scheduler history. Run PowerShell as administrator.'
}

$changed = @()
try {
    foreach ($task in $pending) {
        $principal = New-ScheduledTaskPrincipal -UserId $task.Principal.UserId `
            -LogonType S4U -RunLevel $task.Principal.RunLevel
        Set-ScheduledTask -TaskPath $task.TaskPath -TaskName $task.TaskName `
            -Principal $principal | Out-Null
        $changed += $task
    }

    $updated = @(Get-ScheduledTask -TaskPath '\' -TaskName $names)
    if ($updated.Count -ne $names.Count -or ($updated | Where-Object { $_.Principal.LogonType -ne 'S4U' })) {
        throw 'Could not verify the logon settings for all six trading tasks.'
    }
} catch {
    foreach ($task in $changed) {
        try {
            Set-ScheduledTask -TaskPath $task.TaskPath -TaskName $task.TaskName `
                -Principal $task.Principal | Out-Null
        } catch {
            Write-Warning "Could not restore $($task.TaskName): $($_.Exception.Message)"
        }
    }
    throw
}

$updated | Select-Object TaskName, State, @{ Name = 'LogonType'; Expression = { $_.Principal.LogonType } }
