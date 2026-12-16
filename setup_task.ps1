$ErrorActionPreference = "Stop"

$taskName = "WebDevScout"
$projectDirectory = Split-Path -Parent $MyInvocation.MyCommand.Path
$scriptPath = Join-Path $projectDirectory "scout.py"
$pythonCommand = Get-Command python -ErrorAction Stop
$pythonPath = $pythonCommand.Source
$quotedScriptPath = [char]34 + $scriptPath + [char]34

$actionOptions = @{
    Execute = $pythonPath
    Argument = $quotedScriptPath
    WorkingDirectory = $projectDirectory
}
$action = New-ScheduledTaskAction @actionOptions

$triggerOptions = @{
    Once = $true
    At = (Get-Date).AddMinutes(2)
    RepetitionInterval = (New-TimeSpan -Hours 3)
    RepetitionDuration = (New-TimeSpan -Days 3650)
}
$trigger = New-ScheduledTaskTrigger @triggerOptions

$principalOptions = @{
    UserId = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
    LogonType = "Interactive"
    RunLevel = "Limited"
}
$principal = New-ScheduledTaskPrincipal @principalOptions

$settingsOptions = @{
    StartWhenAvailable = $true
    ExecutionTimeLimit = (New-TimeSpan -Hours 1)
}
$settings = New-ScheduledTaskSettingsSet @settingsOptions

$registrationOptions = @{
    TaskName = $taskName
    Action = $action
    Trigger = $trigger
    Principal = $principal
    Settings = $settings
    Description = "Collect web development discussions and publish a JSON report."
    Force = $true
}
Register-ScheduledTask @registrationOptions | Out-Null

Write-Host "Готово. WebDevScout запускается каждые три часа."
Write-Host "Для работы задачи должны быть включены Windows и Ollama."
Write-Host "Удалить задачу: Unregister-ScheduledTask -TaskName WebDevScout"
