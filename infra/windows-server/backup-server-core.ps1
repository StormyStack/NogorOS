# ============================================================================
# NogorOS — Windows Server 2025 Application- & VSS-Consistent Backup
# Runs via OpenSSH / WinRM pre-backup hook before tar/R2 sync.
# Captures: AD DS/GPO, IIS config, SQL Express .bak, Windows service inventory,
#           Security/Sysmon .evtx logs, and C:\WinServer\ workspace files.
#           (Mailpit/Exchange removed — Stalwart Mail is backed up separately in root/stalwart_backup/)
# ============================================================================
param(
    [string]$BackupRoot = "C:\WinServer\Backups\winserver_backup"
)

$ErrorActionPreference = "Continue"
$Timestamp = (Get-Date).ToUniversalTime().ToString("yyyyMMddTHHmmssZ")

if (Test-Path $BackupRoot) {
    Remove-Item -Path $BackupRoot -Recurse -Force -ErrorAction SilentlyContinue
}
$SubDirs = @(
    "01_AD_DS",
    "02_Service_Inventory",
    "03_IIS_Config",
    "04_SQL_Express",
    "05_Event_Logs",
    "06_WinServer_Workspace"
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
    & $appcmd add backup "NogorOSCore_$Timestamp" 2>&1 | Out-File (Join-Path $BackupRoot "03_IIS_Config\appcmd_backup.log") -Encoding utf8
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

# 3. SQL Server Express Consistent .bak Dumps (via built-in .NET SqlClient + SQL InstanceDefaultBackupPath to avoid OS Error 5 ACL blocks)
$sqlDir = Join-Path $BackupRoot "04_SQL_Express"
try {
    $connStr = "Server=.\SQLEXPRESS;Database=master;Integrated Security=True;Encrypt=False;TrustServerCertificate=True;Connection Timeout=10;"
    $conn = New-Object System.Data.SqlClient.SqlConnection($connStr)
    $conn.Open()

    $cmdPath = $conn.CreateCommand()
    $cmdPath.CommandText = "SELECT CAST(SERVERPROPERTY('InstanceDefaultBackupPath') AS NVARCHAR(4000));"
    $sqlDefaultBakDir = ([string]$cmdPath.ExecuteScalar()).Trim()
    if (-not $sqlDefaultBakDir -or -not (Test-Path $sqlDefaultBakDir)) {
        $sqlDefaultBakDir = "C:\Windows\Temp"
    }

    $cmdDbs = $conn.CreateCommand()
    $cmdDbs.CommandText = "SELECT name FROM sys.databases WHERE database_id > 4 AND state_desc = 'ONLINE';"
    $reader = $cmdDbs.ExecuteReader()
    $dbNames = New-Object System.Collections.Generic.List[string]
    while ($reader.Read()) {
        $n = ([string]$reader.GetValue(0)).Trim()
        if ($n) { [void]$dbNames.Add($n) }
    }
    $reader.Close()

    foreach ($name in $dbNames) {
        $tmpBak = Join-Path $sqlDefaultBakDir "${name}_nogoros_stage.bak"
        $finalBak = Join-Path $sqlDir "$name.bak"
        if (Test-Path $tmpBak) { Remove-Item -Path $tmpBak -Force -ErrorAction SilentlyContinue }
        try {
            $safeDb = $name.Replace("]", "]]")
            $safePath = $tmpBak.Replace("'", "''")
            $cmdBak = $conn.CreateCommand()
            $cmdBak.CommandTimeout = 180
            $cmdBak.CommandText = "BACKUP DATABASE [$safeDb] TO DISK = N'$safePath' WITH COPY_ONLY, INIT, CHECKSUM;"
            [void]$cmdBak.ExecuteNonQuery()
            if (Test-Path $tmpBak) {
                Move-Item -Path $tmpBak -Destination $finalBak -Force
                "OK: Backed up [$name] -> $finalBak ($((Get-Item $finalBak).Length) bytes)" | Out-File (Join-Path $sqlDir "${name}_backup.log") -Encoding utf8
            }
        } catch {
            "ERROR backing up [$name]: $($_.Exception.Message)" | Out-File (Join-Path $sqlDir "${name}_backup.log") -Encoding utf8
        } finally {
            if (Test-Path $tmpBak) { Remove-Item -Path $tmpBak -Force -ErrorAction SilentlyContinue }
        }
    }
    $conn.Close()
} catch {
    "SQL Express connection/export note: $($_.Exception.Message)" | Out-File (Join-Path $sqlDir "sql_export_note.txt") -Encoding utf8
}

# 4. Windows Service Config Inventory (Mailpit/Exchange removed; Stalwart Mail backed up at root/stalwart_backup/)
Get-Service | Select-Object Name, Status, StartType | ConvertTo-Json -Depth 2 | Out-File (Join-Path $BackupRoot "02_Service_Inventory\services.json") -Encoding utf8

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

# 6. C:\WinServer Workspace Files (includes hidden Apps\.git history + Guardian learned skills/memories while excluding Guardian runtime binaries & raw .env secrets)
if (Test-Path "C:\WinServer") {
    $skipExts = @(".msi", ".zip", ".iso", ".cab", ".tmp", ".img", ".vhdx", ".qcow2", ".nupkg", ".pdb")
    $skipBuildDirs = @("bin", "obj", "node_modules", ".vs", "__pycache__")
    Get-ChildItem -Path "C:\WinServer" -Force -Exclude @("Backups", "Guardian") | ForEach-Object {
        $srcRoot = $_.FullName
        $dstRoot = Join-Path (Join-Path $BackupRoot "06_WinServer_Workspace") $_.Name
        if ($_.PSIsContainer) {
            Get-ChildItem -Path $srcRoot -Recurse -File -Force -ErrorAction SilentlyContinue | Where-Object {
                if ($skipExts -contains $_.Extension.ToLower()) { return $false }
                $relParts = $_.FullName.Substring($srcRoot.Length).TrimStart("\").Split("\")
                foreach ($seg in $relParts[0..([Math]::Max(0, $relParts.Length - 2))]) {
                    if ($skipBuildDirs -contains $seg.ToLower()) { return $false }
                }
                # Skip Apps\live compiled binaries (.dll/.exe) since project source + .git rebuilds live cleanly,
                # while keeping web.config and wwwroot assets intact
                if ($_.FullName -match "(?i)^C:\\WinServer\\public\\Apps\\live\\" -and ($_.Extension.ToLower() -in @(".dll", ".exe"))) {
                    return $false
                }
                return $true
            } | ForEach-Object {
                $rel = $_.FullName.Substring($srcRoot.Length).TrimStart("\")
                $target = Join-Path $dstRoot $rel
                $targetParent = Split-Path $target -Parent
                New-Item -ItemType Directory -Path $targetParent -Force -ErrorAction SilentlyContinue | Out-Null
                Copy-Item -Path $_.FullName -Destination $target -Force -ErrorAction SilentlyContinue
                # Clear ReadOnly/Hidden on staged copy so archiving & restore never skip .git objects
                try {
                    $copied = Get-Item -LiteralPath $target -Force -ErrorAction SilentlyContinue
                    if ($copied) { $copied.Attributes = [System.IO.FileAttributes]::Normal }
                } catch {}
            }
        } elseif ($skipExts -notcontains $_.Extension.ToLower()) {
            New-Item -ItemType Directory -Path (Join-Path $BackupRoot "06_WinServer_Workspace") -Force -ErrorAction SilentlyContinue | Out-Null
            Copy-Item -Path $srcRoot -Destination $dstRoot -Force -ErrorAction SilentlyContinue
        }
    }

    # 6B. Backup Guardian learned skills, memories, SOUL.md & config.yaml ONLY (strictly skip app\ runtime bloat & raw .env / token secrets)
    $guardianStateSrc = "C:\WinServer\Guardian\.guardian"
    if (Test-Path $guardianStateSrc) {
        $guardianStateDst = Join-Path $BackupRoot "06_WinServer_Workspace\Guardian\.guardian"
        New-Item -ItemType Directory -Path $guardianStateDst -Force -ErrorAction SilentlyContinue | Out-Null
        foreach ($safeItem in @("SOUL.md", "MEMORY.md", "USER.md", "config.yaml", "memories", "skills")) {
            $cand = Join-Path $guardianStateSrc $safeItem
            if (Test-Path $cand) {
                Copy-Item -Path $cand -Destination (Join-Path $guardianStateDst $safeItem) -Recurse -Force -ErrorAction SilentlyContinue
            }
        }
    }
}

$manifest = @{
    hostname = $env:COMPUTERNAME
    exported_at = $Timestamp
    edition = "Windows Server 2025 Datacenter Desktop Experience (Evaluation)"
    staging_path = $BackupRoot
    includes_apps_git = (Test-Path "C:\WinServer\public\Apps\.git")
    includes_guardian_skills = (Test-Path "C:\WinServer\Guardian\.guardian")
}
$manifest | ConvertTo-Json -Depth 3 | Out-File (Join-Path $BackupRoot "export_manifest.json") -Encoding utf8
if (Test-Path "C:\OEM\restore-server-core.ps1") {
    Copy-Item -Path "C:\OEM\restore-server-core.ps1" -Destination $BackupRoot -Force -ErrorAction SilentlyContinue
}
if (Test-Path "C:\OEM\provision-server.ps1") {
    Copy-Item -Path "C:\OEM\provision-server.ps1" -Destination $BackupRoot -Force -ErrorAction SilentlyContinue
}
if (Test-Path "C:\OEM\isolate-ad-and-public.ps1") {
    Copy-Item -Path "C:\OEM\isolate-ad-and-public.ps1" -Destination $BackupRoot -Force -ErrorAction SilentlyContinue
}
if (Test-Path "C:\OEM\setup-guardian-agent.ps1") {
    Copy-Item -Path "C:\OEM\setup-guardian-agent.ps1" -Destination $BackupRoot -Force -ErrorAction SilentlyContinue
}
$ZipOut = "C:\WinServer\Backups\win2025_staging.zip"
if (Test-Path $ZipOut) { Remove-Item -Path $ZipOut -Force -ErrorAction SilentlyContinue }
Add-Type -AssemblyName System.IO.Compression.FileSystem
[System.IO.Compression.ZipFile]::CreateFromDirectory(
    $BackupRoot,
    $ZipOut,
    [System.IO.Compression.CompressionLevel]::Optimal,
    $true
)
if (Test-Path $ZipOut) {
    Remove-Item -Path $BackupRoot -Recurse -Force -ErrorAction SilentlyContinue
}
Write-Output "WIN2025_BACKUP_STAGED:$ZipOut"
