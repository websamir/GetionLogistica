$action = New-ScheduledTaskAction `
    -Execute "python" `
    -Argument '"C:\Automatizaciones\sync_logistica\sync_logistica.py"' `
    -WorkingDirectory "C:\Automatizaciones\sync_logistica"

$trigger = New-ScheduledTaskTrigger -RepetitionInterval (New-TimeSpan -Hours 1) -Once -At (Get-Date)
$settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit (New-TimeSpan -Minutes 10) -StartWhenAvailable

Register-ScheduledTask -TaskName "GestionLogistica - Sync" `
    -Action $action -Trigger $trigger -Settings $settings `
    -RunLevel Highest -Force `
    -User "DOMINIO\usuario" `
    -Password "contraseña"
