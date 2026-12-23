# ============================================================================
# Project Babel — Headless Windows Server 2025 Datacenter Core Bootstrap
# Free 180-day Microsoft Evaluation License ($0 cost) · NO GUI / CLI Only
# Enables OpenSSH Server, WinRM/PowerShell Remoting & C:\BankLab\ structure.
# ============================================================================
$ErrorActionPreference = "Continue"

Write-Output "[1/4] Creating C:\BankLab enterprise bank-simulation workspace..."
$dirs = @(
    "C:\BankLab",
    "C:\BankLab\AD",
    "C:\BankLab\IIS",
    "C:\BankLab\SQL",
    "C:\BankLab\Exchange",
    "C:\BankLab\Logs",
    "C:\BankLab\Scripts",
    "C:\BankLab\Backups",
    "C:\BankLab\Evidence"
)
foreach ($d in $dirs) {
    if (-not (Test-Path $d)) {
        New-Item -ItemType Directory -Path $d -Force | Out-Null
    }
}

Write-Output "[2/4] Enabling OpenSSH Server with PowerShell as default shell..."
$sshCap = Get-WindowsCapability -Online -Name OpenSSH.Server~~~~0.0.1.0 -ErrorAction SilentlyContinue
if ($sshCap -and $sshCap.State -ne "Installed") {
    Add-WindowsCapability -Online -Name OpenSSH.Server~~~~0.0.1.0 | Out-Null
}
if (Get-Service sshd -ErrorAction SilentlyContinue) {
    Set-Service -Name sshd -StartupType Automatic
    Start-Service sshd
}
if (-not (Get-NetFirewallRule -Name "OpenSSH-Server-In-TCP" -ErrorAction SilentlyContinue)) {
    New-NetFirewallRule -Name "OpenSSH-Server-In-TCP" -DisplayName "OpenSSH Server (sshd)" `
        -Enabled True -Direction Inbound -Protocol TCP -Action Allow -LocalPort 22 | Out-Null
}
New-ItemProperty -Path "HKLM:\SOFTWARE\OpenSSH" -Name DefaultShell `
    -Value "C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe" `
    -PropertyType String -Force | Out-Null

Write-Output "[3/4] Enabling PowerShell Remoting (WinRM) on habitat_lan_net..."
Enable-PSRemoting -Force -SkipNetworkProfileCheck | Out-Null
Set-Item -Path WSMan:\localhost\Service\AllowUnencrypted -Value $false -Force -ErrorAction SilentlyContinue
Set-Item -Path WSMan:\localhost\Service\Auth\Basic -Value $false -Force -ErrorAction SilentlyContinue

Write-Output "[4/4] Checking Windows Server Core Backup feature (wbadmin)..."
$wb = Get-WindowsFeature -Name Windows-Server-Backup -ErrorAction SilentlyContinue
if ($wb -and -not $wb.Installed) {
    Install-WindowsFeature -Name Windows-Server-Backup -ErrorAction SilentlyContinue | Out-Null
}

Write-Output "READY: win2025-bank-lab (Windows Server 2025 Datacenter Core — Headless Evaluation)"
Write-Output "Roles available for unattended CLI install: AD-Domain-Services, DNS, AD-Certificate, Web-Server (IIS), SQL Server Express, Exchange Server (Eval), FS-FileServer (SMB), Sysmon"
