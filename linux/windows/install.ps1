# Copyright (c) Meta Platforms, Inc. and affiliates.
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

<#
.SYNOPSIS
  Install musegadget for the current Windows user: a venv, the SDK token, and
  a Scheduled Task that runs `musegadget run` at logon. No administrator rights.

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File windows\install.ps1 -From .
  powershell -ExecutionPolicy Bypass -File windows\install.ps1 -Uninstall
#>
param(
    [string]$From = (Split-Path -Parent $PSScriptRoot),
    [switch]$NoTask,
    [switch]$Uninstall,
    [switch]$Purge
)
$ErrorActionPreference = 'Stop'

$Base = Join-Path $env:LOCALAPPDATA 'musegadget'
$Venv = Join-Path $Base 'venv'
$State = Join-Path $Base 'state'
$TaskName = 'musegadget'
$Exe = Join-Path $Venv 'Scripts\musegadget.exe'

if ($Uninstall) {
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false -ErrorAction SilentlyContinue
    Get-Process musegadget -ErrorAction SilentlyContinue | Stop-Process -Force
    if (Test-Path $Venv) { Remove-Item -Recurse -Force $Venv }
    if ($Purge -and (Test-Path $Base)) { Remove-Item -Recurse -Force $Base }
    Write-Host "Removed musegadget$(if ($Purge) { ' and its pairing' })."
    return
}

$Python = (Get-Command py -ErrorAction SilentlyContinue)
if ($Python) { $PyArgs = @('-3') } else { $Python = Get-Command python; $PyArgs = @() }
New-Item -ItemType Directory -Force $Base | Out-Null
if (-not (Test-Path $Exe)) {
    & $Python.Source @PyArgs -m venv $Venv
    if ($LASTEXITCODE) { throw 'could not create the venv' }
}
& (Join-Path $Venv 'Scripts\python.exe') -m pip install --quiet --upgrade (Resolve-Path $From).Path
if ($LASTEXITCODE) { throw 'pip install failed' }

# The SDK token: ask for it without echoing, once; keep it where only this user can read it.
$TokenFile = Join-Path $State 'sdk_token'
if (-not (Test-Path $TokenFile) -and -not $env:MUSEGADGET_SDK_TOKEN) {
    $secure = Read-Host 'SDK token from gadgets.muse.ai (mgst_...)' -AsSecureString
    $token = [Runtime.InteropServices.Marshal]::PtrToStringBSTR(
        [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure))
    New-Item -ItemType Directory -Force $State | Out-Null
    [IO.File]::WriteAllText($TokenFile, $token.Trim())
}

if (-not $NoTask) {
    $action = New-ScheduledTaskAction -Execute $Exe -Argument 'run'
    $trigger = New-ScheduledTaskTrigger -AtLogOn -User "$env:USERDOMAIN\$env:USERNAME"
    $settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
        -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1)
    Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Settings $settings `
        -Description 'Muse gadget service (musegadget run)' -Force | Out-Null
    Write-Host "Scheduled Task '$TaskName' runs musegadget at logon."
}
Write-Host "Installed. Pair with:  & '$Exe' pair"
