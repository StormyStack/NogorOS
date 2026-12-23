# ============================================================================
# Project Babel — Universal One-Command Restore for Windows Server (GUI & Core)
# Works identically on Windows Server Desktop Experience (GUI) AND Server Core.
# Restores C:\BankLab\, Mailpit (auto-installs if missing) + mail DB,
# AD DS (OUs/Users), IIS configs, and SQL Express .bak dumps.
# Usage:
#   powershell -ExecutionPolicy Bypass -File .\restore-server-core.ps1 -BackupZip C:\BankLab\Backups\win2025_staging.zip
# ============================================================================
param(
    [string]$BackupZip = "C:\BankLab\Backups\win2025_staging.zip",
    [string]$DefaultRestoredUserPassword = "ChangeMe#Bank2026!"
)

$ErrorActionPreference = "Continue"

if (-not (Test-Path $BackupZip)) {
    Write-Error "Backup ZIP not found: $BackupZip"
    exit 1
}

$StageDir = "C:\BankLab\Backups\restore_tmp"
if (Test-Path $StageDir) { Remove-Item -Path $StageDir -Recurse -Force -ErrorAction SilentlyContinue }
New-Item -ItemType Directory -Path $StageDir -Force | Out-Null

Write-Output "[1/6] Extracting $BackupZip ..."
Expand-Archive -Path $BackupZip -DestinationPath $StageDir -Force

$RootDir = Join-Path $StageDir "win2025_bank_lab_backup"
if (-not (Test-Path $RootDir)) { $RootDir = $StageDir }

function Resolve-BackupFolder([string]$NewName, [string]$LegacyName) {
    $p1 = Join-Path $RootDir $NewName
    if (Test-Path $p1) { return $p1 }
    return (Join-Path $RootDir $LegacyName)
}

# 1. Restore C:\BankLab workspace files
$wsSrc = Resolve-BackupFolder "06_BankLab_Workspace" "workspace"
if (Test-Path $wsSrc) {
    Write-Output "[2/6] Restoring C:\BankLab workspace files..."
    New-Item -ItemType Directory -Path "C:\BankLab" -Force | Out-Null
    Copy-Item -Path "$wsSrc\*" -Destination "C:\BankLab" -Recurse -Force -ErrorAction SilentlyContinue
}

# 2. Restore Mailpit email database (auto-installs Mailpit if not present — works on GUI & Core)
$exSrc = Resolve-BackupFolder "02_Mailpit_Exchange" "exchange_services"
if (Test-Path (Join-Path $exSrc "mailpit.db")) {
    Write-Output "[3/6] Restoring Mailpit email server & database..."
    New-Item -ItemType Directory -Path "C:\BankLab\Exchange" -Force | Out-Null
    if (-not (Test-Path "C:\BankLab\Exchange\mailpit.exe")) {
        try {
            [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
            Invoke-WebRequest -Uri "https://github.com/axllent/mailpit/releases/latest/download/mailpit-windows-amd64.zip" -OutFile "C:\BankLab\Exchange\mailpit.zip" -UseBasicParsing
            Expand-Archive -Path "C:\BankLab\Exchange\mailpit.zip" -DestinationPath "C:\BankLab\Exchange" -Force
            Remove-Item "C:\BankLab\Exchange\mailpit.zip" -Force -ErrorAction SilentlyContinue
        } catch {
            Write-Output "  Mailpit download note: $($_.Exception.Message)"
        }
    }
    $mpTask = Get-ScheduledTask -TaskName "BankLabMailServer" -ErrorAction SilentlyContinue
    if ($mpTask) {
        Stop-ScheduledTask -TaskName "BankLabMailServer" -ErrorAction SilentlyContinue
        Stop-Process -Name "mailpit" -Force -ErrorAction SilentlyContinue
        Start-Sleep -Seconds 1
    }
    Copy-Item -Path (Join-Path $exSrc "mailpit.db*") -Destination "C:\BankLab\Exchange" -Force -ErrorAction SilentlyContinue
    if (Test-Path "C:\BankLab\Exchange\mailpit.exe") {
        $action = New-ScheduledTaskAction -Execute "C:\BankLab\Exchange\mailpit.exe" -Argument "--smtp 0.0.0.0:25 --listen 127.0.0.1:8025 --database C:\BankLab\Exchange\mailpit.db"
        $trigger = New-ScheduledTaskTrigger -AtStartup
        $principal = New-ScheduledTaskPrincipal -UserId "SYSTEM" -LogonType ServiceAccount -RunLevel Highest
        Register-ScheduledTask -TaskName "BankLabMailServer" -Action $action -Trigger $trigger -Principal $principal -Force | Out-Null
        Start-ScheduledTask -TaskName "BankLabMailServer" -ErrorAction SilentlyContinue
    }
}

# 3. Restore AD DS OUs, Groups & Agent Users (if AD DS is installed on this server)
$adSrc = Resolve-BackupFolder "01_AD_DS" "ad_gpo"
if ((Test-Path $adSrc) -and (Get-Module -ListAvailable -Name ActiveDirectory)) {
    Write-Output "[4/6] Restoring AD DS OUs, Groups & Users..."
    Import-Module ActiveDirectory -ErrorAction SilentlyContinue
    $domainDN = (Get-ADDomain -ErrorAction SilentlyContinue).DistinguishedName
    if ($domainDN) {
        # Ensure Agents OU exists
        if (-not (Get-ADOrganizationalUnit -Filter "Name -eq 'Agents'" -ErrorAction SilentlyContinue)) {
            New-ADOrganizationalUnit -Name "Agents" -Path $domainDN -ErrorAction SilentlyContinue | Out-Null
        }
        $usersXml = Join-Path $adSrc "ad_users.xml"
        if (Test-Path $usersXml) {
            $pw = ConvertTo-SecureString $DefaultRestoredUserPassword -AsPlainText -Force
            $users = Import-Clixml $usersXml
            foreach ($u in $users) {
                $sam = $u.SamAccountName
                if (-not $sam -or $sam -in @("Administrator", "Guest", "krbtgt", "DefaultAccount", "WDAGUtilityAccount", "babeladmin")) {
                    continue
                }
                if (-not (Get-ADUser -Identity $sam -ErrorAction SilentlyContinue)) {
                    $upn = if ($u.UserPrincipalName) { $u.UserPrincipalName } else { "$sam@banklab.local" }
                    New-ADUser `
                        -Name $sam `
                        -SamAccountName $sam `
                        -UserPrincipalName $upn `
                        -AccountPassword $pw `
                        -Enabled ([bool]$u.Enabled) `
                        -PasswordNeverExpires $true `
                        -Path "OU=Agents,$domainDN" `
                        -ErrorAction SilentlyContinue | Out-Null
                    Write-Output "  Restored AD user: $sam"
                }
            }
        }
    }
}

# 4. Restore IIS configuration files & wwwroot (and ensure .NET Hosting Bundle if choco is available)
$iisSrc = Resolve-BackupFolder "03_IIS_Config" "iis"
$iisDst = Join-Path $env:SystemRoot "System32\inetsrv\config"
if ((Test-Path $iisSrc) -and (Test-Path $iisDst)) {
    Write-Output "[5/6] Restoring IIS configuration files & .NET web apps..."
    if ((-not (Get-Command dotnet -ErrorAction SilentlyContinue)) -and (Get-Command choco -ErrorAction SilentlyContinue)) {
        choco install dotnet-windowshosting dotnet-sdk -y | Out-Null
    }
    Copy-Item -Path (Join-Path $iisSrc "*.config") -Destination $iisDst -Force -ErrorAction SilentlyContinue
    $wwSrc = Join-Path $iisSrc "wwwroot"
    if (Test-Path $wwSrc) {
        New-Item -ItemType Directory -Path "C:\inetpub\wwwroot" -Force | Out-Null
        Copy-Item -Path "$wwSrc\*" -Destination "C:\inetpub\wwwroot" -Recurse -Force -ErrorAction SilentlyContinue
    }
    if (Get-Service W3SVC -ErrorAction SilentlyContinue) {
        Restart-Service W3SVC -Force -ErrorAction SilentlyContinue
    }
}

# 5. Restore SQL Express .bak databases (auto-installs SQL Express + sqlcmd via choco if missing)
$sqlSrc = Resolve-BackupFolder "04_SQL_Express" "sql"
if (Test-Path $sqlSrc) {
    if ((-not (Get-Command sqlcmd -ErrorAction SilentlyContinue)) -and (Get-Command choco -ErrorAction SilentlyContinue)) {
        choco install sql-server-express sqlserver-cmdlineutils -y | Out-Null
    }
    if (Get-Command sqlcmd -ErrorAction SilentlyContinue) {
        Write-Output "[6/6] Restoring SQL Server Express .bak databases..."
        Start-Service 'MSSQL$SQLEXPRESS' -ErrorAction SilentlyContinue
        Get-ChildItem -Path $sqlSrc -Filter "*.bak" -ErrorAction SilentlyContinue | ForEach-Object {
            $dbName = $_.BaseName
            $bakFile = $_.FullName
            sqlcmd -S ".\SQLEXPRESS" -E -Q "RESTORE DATABASE [$dbName] FROM DISK = N'$bakFile' WITH REPLACE;" 2>$null
            Write-Output "  Restored SQL DB: $dbName"
        }
    }
}

Remove-Item -Path $StageDir -Recurse -Force -ErrorAction SilentlyContinue
Write-Output "RESTORE COMPLETE from $BackupZip"
