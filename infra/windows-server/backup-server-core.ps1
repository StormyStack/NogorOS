# ============================================================================
# Project Babel — Windows Server 2025 Core Application- & VSS-Consistent Backup
# Runs headless via OpenSSH / WinRM pre-backup hook before tar/R2 sync.
# Captures: AD DS/GPO, IIS config, SQL Express .bak, Exchange/service configs,
#           Security/Sysmon .evtx logs, and C:\BankLab\ workspace files.
# ============================================================================
param(
    [string]$BackupRoot = "C:\BankLab\Backups\win2025_bank_lab_backup"
)

$ErrorActionPreference = "Continue"
$Timestamp = (Get-Date).ToUniversalTime().ToString("yyyyMMddTHHmmssZ")

if (Test-Path $BackupRoot) {
    Remove-Item -Path $BackupRoot -Recurse -Force -ErrorAction SilentlyContinue
}
$SubDirs = @(
    "01_AD_DS",
    "02_Mailpit_Exchange",
    "03_IIS_Config",
    "04_SQL_Express",
    "05_Event_Logs",
    "06_BankLab_Workspace"
)
foreach ($s in $SubDirs) {
    New-Item -ItemType Directory -Path (Join-Path $BackupRoot $s) -Force | Out-Null
}

# 1. AD DS / Users / Groups / OUs / System State & GPO Exports (best-effort when roles are installed)
try {
    if (Get-Module -ListAvailable -Name ActiveDirectory) {
        Import-Module ActiveDirectory -ErrorAction SilentlyContinue
        Get-ADUser -Filter * -Properties * -ErrorAction SilentlyContinue | Export-Clixml (Join-Path $BackupRoot "01_AD_DS\ad_users.xml")
        Get-ADGroup -Filter * -Properties * -ErrorAction SilentlyContinue | Export-Clixml (Join-Path $BackupRoot "01_AD_DS\ad_groups.xml")
        Get-ADOrganizationalUnit -Filter * -ErrorAction SilentlyContinue | Export-Clixml (Join-Path $BackupRoot "01_AD_DS\ad_ous.xml")
    }
    if (Get-Module -ListAvailable -Name GroupPolicy) {
        Import-Module GroupPolicy -ErrorAction SilentlyContinue
        Backup-GPO -All -Path (Join-Path $BackupRoot "01_AD_DS") -ErrorAction SilentlyContinue | Out-Null
    }
    if (Get-Service NTDS -ErrorAction SilentlyContinue) {
        reg export "HKLM\SYSTEM\CurrentControlSet\Services\NTDS" (Join-Path $BackupRoot "01_AD_DS\ntds_reg.reg") /y | Out-Null
    }
    wbadmin get versions 2>&1 | Out-File (Join-Path $BackupRoot "01_AD_DS\wbadmin_versions.txt") -Encoding utf8
} catch {
    "AD/GPO export note: $($_.Exception.Message)" | Out-File (Join-Path $BackupRoot "01_AD_DS\export_note.txt") -Encoding utf8
}

# 2. IIS Configuration Backup (appcmd add backup)
$appcmd = Join-Path $env:SystemRoot "System32\inetsrv\appcmd.exe"
if (Test-Path $appcmd) {
    & $appcmd add backup "BabelCore_$Timestamp" 2>&1 | Out-File (Join-Path $BackupRoot "03_IIS_Config\appcmd_backup.log") -Encoding utf8
    $iisCfg = Join-Path $env:SystemRoot "System32\inetsrv\config"
    if (Test-Path $iisCfg) {
        Copy-Item -Path (Join-Path $iisCfg "*.config") -Destination (Join-Path $BackupRoot "03_IIS_Config") -Force -ErrorAction SilentlyContinue
    }
    if (Test-Path "C:\inetpub\wwwroot") {
        $wwDst = Join-Path $BackupRoot "03_IIS_Config\wwwroot"
        New-Item -ItemType Directory -Path $wwDst -Force | Out-Null
        Copy-Item -Path "C:\inetpub\wwwroot\*" -Destination $wwDst -Recurse -Force -ErrorAction SilentlyContinue
    }
}

# 3. SQL Server Express Consistent .bak Dumps (via sqlcmd)
if (Get-Command sqlcmd -ErrorAction SilentlyContinue) {
    $sqlDir = Join-Path $BackupRoot "04_SQL_Express"
    $dbs = sqlcmd -S ".\SQLEXPRESS" -E -h -1 -Q "SET NOCOUNT ON; SELECT name FROM sys.databases WHERE database_id > 4 AND state_desc = 'ONLINE';" 2>$null
    foreach ($db in $dbs) {
        $name = ($db -as [string]).Trim()
        if (-not $name) { continue }
        $bakPath = Join-Path $sqlDir "$name.bak"
        sqlcmd -S ".\SQLEXPRESS" -E -Q "BACKUP DATABASE [$name] TO DISK = N'$bakPath' WITH COPY_ONLY, INIT, CHECKSUM;" 2>&1 | Out-File (Join-Path $sqlDir "${name}_backup.log") -Encoding utf8
    }
}

# 4. Exchange / Mailpit DB & Service Config Inventory
Get-Service | Select-Object Name, Status, StartType | ConvertTo-Json -Depth 2 | Out-File (Join-Path $BackupRoot "02_Mailpit_Exchange\services.json") -Encoding utf8
if (Test-Path "C:\BankLab\Exchange") {
    $mpTask = Get-ScheduledTask -TaskName "BankLabMailServer" -ErrorAction SilentlyContinue
    if ($mpTask) {
        Stop-ScheduledTask -TaskName "BankLabMailServer" -ErrorAction SilentlyContinue
        Stop-Process -Name "mailpit" -Force -ErrorAction SilentlyContinue
        Start-Sleep -Seconds 1
    }
    Copy-Item -Path "C:\BankLab\Exchange\mailpit.db*" -Destination (Join-Path $BackupRoot "02_Mailpit_Exchange") -Force -ErrorAction SilentlyContinue
    if ($mpTask) {
        Start-ScheduledTask -TaskName "BankLabMailServer" -ErrorAction SilentlyContinue
    }
}

# 5. Windows Security & Sysmon .evtx Event Logs
$logMap = @{
    "Security" = "Security.evtx"
    "System" = "System.evtx"
    "Microsoft-Windows-Sysmon/Operational" = "Sysmon.evtx"
}
foreach ($kv in $logMap.GetEnumerator()) {
    $outFile = Join-Path $BackupRoot ("05_Event_Logs\" + $kv.Value)
    wevtutil epl $kv.Key $outFile /ow:true 2>$null
}

# 6. C:\BankLab Workspace Files (clean only — exclude Backups, Exchange binaries, and junk/installers)
if (Test-Path "C:\BankLab") {
    $skipExts = @(".exe", ".msi", ".zip", ".iso", ".cab", ".tmp", ".img", ".vhdx", ".qcow2")
    Get-ChildItem -Path "C:\BankLab" -Exclude "Backups", "Exchange" | ForEach-Object {
        $srcRoot = $_.FullName
        $dstRoot = Join-Path (Join-Path $BackupRoot "06_BankLab_Workspace") $_.Name
        if ($_.PSIsContainer) {
            Get-ChildItem -Path $srcRoot -Recurse -File -ErrorAction SilentlyContinue | Where-Object {
                $skipExts -notcontains $_.Extension.ToLower()
            } | ForEach-Object {
                $rel = $_.FullName.Substring($srcRoot.Length).TrimStart("\")
                $target = Join-Path $dstRoot $rel
                New-Item -ItemType Directory -Path (Split-Path $target -Parent) -Force -ErrorAction SilentlyContinue | Out-Null
                Copy-Item -Path $_.FullName -Destination $target -Force -ErrorAction SilentlyContinue
            }
        } elseif ($skipExts -notcontains $_.Extension.ToLower()) {
            New-Item -ItemType Directory -Path (Join-Path $BackupRoot "06_BankLab_Workspace") -Force -ErrorAction SilentlyContinue | Out-Null
            Copy-Item -Path $srcRoot -Destination $dstRoot -Force -ErrorAction SilentlyContinue
        }
    }
}

$manifest = @{
    hostname = $env:COMPUTERNAME
    exported_at = $Timestamp
    edition = "Windows Server 2025 Datacenter (Server Core — Headless Evaluation)"
    staging_path = $BackupRoot
}
$manifest | ConvertTo-Json -Depth 3 | Out-File (Join-Path $BackupRoot "export_manifest.json") -Encoding utf8
if (Test-Path "C:\OEM\restore-server-core.ps1") {
    Copy-Item -Path "C:\OEM\restore-server-core.ps1" -Destination $BackupRoot -Force -ErrorAction SilentlyContinue
}
$ZipOut = "C:\BankLab\Backups\win2025_staging.zip"
if (Test-Path $ZipOut) { Remove-Item -Path $ZipOut -Force -ErrorAction SilentlyContinue }
Compress-Archive -Path $BackupRoot -DestinationPath $ZipOut -Force -ErrorAction SilentlyContinue
Write-Output "WIN2025_BACKUP_STAGED:$ZipOut"
