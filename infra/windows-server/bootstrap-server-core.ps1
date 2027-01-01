# ============================================================================
# NogorOS — Windows Server 2025 Datacenter Desktop Experience Bootstrap
# Agents normally use OpenSSH/PowerShell; optional interactive RDP is available on container port 3389.
# Enables OpenSSH Server, owner RDP, WinRM/PowerShell Remoting & C:\WinServer\ structure.
# The staged provisioner promotes AD, reboots, then completes IIS/.NET/SQL setup.
# ============================================================================
$ErrorActionPreference = "Continue"

Write-Output "[1/4] Creating C:\WinServer general-purpose workspace..."
$dirs = @(
    "C:\WinServer",
    "C:\WinServer\AD",
    "C:\WinServer\IIS",
    "C:\WinServer\SQL",
    "C:\WinServer\public",
    "C:\WinServer\public\Apps",
    "C:\WinServer\public\Logs",
    "C:\WinServer\public\bin",
    "C:\WinServer\Guardian",
    "C:\WinServer\Logs",
    "C:\WinServer\Scripts",
    "C:\WinServer\Backups",
    "C:\WinServer\Evidence",
    "C:\WinServer\Agents"
)
foreach ($d in $dirs) {
    if (-not (Test-Path $d)) {
        New-Item -ItemType Directory -Path $d -Force | Out-Null
    }
}
$agents = @("rifat","durjoy","rafi","sourav","masfi","shuvo","riya","prodipti","diya","prity","borsha","jannat")
foreach ($ag in $agents) {
    $agPath = Join-Path "C:\WinServer\Agents" $ag
    if (-not (Test-Path $agPath)) {
        New-Item -ItemType Directory -Path $agPath -Force | Out-Null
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

Write-Output "[3/7] Enabling container-only RDP for agents and operator..."
Set-ItemProperty -Path "HKLM:\SYSTEM\CurrentControlSet\Control\Terminal Server" `
    -Name fDenyTSConnections -Value 0 -Force
Set-Service -Name TermService -StartupType Manual
Start-Service -Name TermService
Get-NetFirewallRule -DisplayGroup "Remote Desktop" -ErrorAction SilentlyContinue |
    Enable-NetFirewallRule -ErrorAction SilentlyContinue

Write-Output "[4/7] Installing authorized SSH public key (if present at C:\OEM\win2025_key.pub)..."
$pubKeyPath = "C:\OEM\win2025_key.pub"
if (Test-Path $pubKeyPath) {
    $sshDataDir = "C:\ProgramData\ssh"
    $authKeysFile = Join-Path $sshDataDir "administrators_authorized_keys"
    if (-not (Test-Path $sshDataDir)) {
        New-Item -ItemType Directory -Path $sshDataDir -Force | Out-Null
    }
    $pubKey = (Get-Content -Path $pubKeyPath -Raw).Trim()
    if ($pubKey) {
        Set-Content -Path $authKeysFile -Value $pubKey -Encoding ascii -Force
        icacls $authKeysFile /inheritance:r /grant "SYSTEM:F" /grant "Administrators:F" | Out-Null
        if (Get-Service sshd -ErrorAction SilentlyContinue) {
            Restart-Service sshd -Force
        }
        Write-Output "SSH public key installed into $authKeysFile"
    }
} else {
    Write-Output "No C:\OEM\win2025_key.pub found; add key manually later if using BatchMode SSH."
}

Write-Output "[5/7] Enabling PowerShell Remoting (WinRM) on habitat_lan_net..."
Enable-PSRemoting -Force -SkipNetworkProfileCheck | Out-Null
Set-Item -Path WSMan:\localhost\Service\AllowUnencrypted -Value $false -Force -ErrorAction SilentlyContinue
Set-Item -Path WSMan:\localhost\Service\Auth\Basic -Value $false -Force -ErrorAction SilentlyContinue

Write-Output "[6/7] Checking Windows Server Backup feature (wbadmin)..."
$wb = Get-WindowsFeature -Name Windows-Server-Backup -ErrorAction SilentlyContinue
if ($wb -and -not $wb.Installed) {
    Install-WindowsFeature -Name Windows-Server-Backup -ErrorAction SilentlyContinue | Out-Null
}

Write-Output "[7/7] Enabling unattended package/module/script installs (ExecutionPolicy, TLS 1.2, PSGallery, Chocolatey)..."
Set-ExecutionPolicy -ExecutionPolicy Bypass -Scope LocalMachine -Force -ErrorAction SilentlyContinue
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
Install-PackageProvider -Name NuGet -MinimumVersion 2.8.5.201 -Force -ErrorAction SilentlyContinue | Out-Null
Set-PSRepository -Name PSGallery -InstallationPolicy Trusted -ErrorAction SilentlyContinue
if (-not (Get-Command choco -ErrorAction SilentlyContinue)) {
    try {
        Invoke-Expression ((New-Object System.Net.WebClient).DownloadString('https://community.chocolatey.org/install.ps1'))
    } catch {
        Write-Output "Chocolatey install skipped/failed: $($_.Exception.Message)"
    }
}
if (Get-Command choco -ErrorAction SilentlyContinue) {
    choco feature enable -n allowGlobalConfirmation | Out-Null
    if (-not (Get-Command node -ErrorAction SilentlyContinue)) {
        choco install nodejs-lts -y --no-progress | Out-Null
    }
}

$provisioner = "C:\OEM\provision-server.ps1"
if (-not (Test-Path -LiteralPath $provisioner)) {
    Write-Error "Required first-boot provisioner is missing: $provisioner"
    exit 1
}
& $provisioner
if ($LASTEXITCODE -and $LASTEXITCODE -ne 0) {
    exit $LASTEXITCODE
}

Write-Output "READY: WinServer (Windows Server 2025 Datacenter Desktop Experience; agents default to SSH/PowerShell and may use RDP when needed; operator RDP via SSH tunnel to container port 3389)"
Write-Output "Roles available for unattended CLI install: AD-Domain-Services, DNS, AD-Certificate, Web-Server (IIS), SQL Server Express, Exchange Server (Eval), FS-FileServer (SMB), Sysmon"
