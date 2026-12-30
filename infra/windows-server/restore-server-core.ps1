# ============================================================================
# NogorOS — Universal One-Command Restore for Windows Server (GUI & Core)
# Works identically on Windows Server Desktop Experience (GUI) AND Server Core.
# Restores C:\WinServer\, AD DS (OUs/Users), IIS configs, and SQL Express .bak dumps.
# (Mailpit/Exchange removed — Stalwart Mail is restored separately from root/stalwart_backup/)
# Usage:
#   powershell -ExecutionPolicy Bypass -File .\restore-server-core.ps1 -BackupZip C:\WinServer\Backups\win2025_staging.zip
# ============================================================================
param(
    [string]$BackupZip = "C:\WinServer\Backups\win2025_staging.zip",
    [string]$DefaultRestoredUserPassword = "ChangeMe#WinSrv2026!"
)

$ErrorActionPreference = "Continue"

if (-not (Test-Path $BackupZip)) {
    Write-Error "Backup ZIP not found: $BackupZip"
    exit 1
}

$StageDir = "C:\WinServer\Backups\restore_tmp"
if (Test-Path $StageDir) { Remove-Item -Path $StageDir -Recurse -Force -ErrorAction SilentlyContinue }
New-Item -ItemType Directory -Path $StageDir -Force | Out-Null

Write-Output "[1/6] Extracting $BackupZip ..."
Expand-Archive -Path $BackupZip -DestinationPath $StageDir -Force

$RootDir = Join-Path $StageDir "winserver_backup"
if (-not (Test-Path $RootDir)) { $RootDir = $StageDir }

function Resolve-BackupFolder([string[]]$Candidates) {
    foreach ($c in $Candidates) {
        $p = Join-Path $RootDir $c
        if (Test-Path $p) { return $p }
    }
    return (Join-Path $RootDir $Candidates[0])
}

# 1. Restore C:\WinServer workspace files (including hidden Apps\.git repository & .gitignore)
$wsSrc = Resolve-BackupFolder @("06_WinServer_Workspace", "workspace")
if (Test-Path $wsSrc) {
    Write-Output "[2/6] Restoring C:\WinServer workspace files (with Apps\.git history)..."
    New-Item -ItemType Directory -Path "C:\WinServer" -Force | Out-Null
    Get-ChildItem -Path $wsSrc -Force | ForEach-Object {
        Copy-Item -Path $_.FullName -Destination "C:\WinServer" -Recurse -Force -ErrorAction SilentlyContinue
    }
}

# 2. Mailpit/Exchange removed (Stalwart Mail is restored separately on Linux host from stalwart_backup/)
Write-Output "[3/6] Skipping legacy Mailpit/Exchange restore (using Stalwart Mail container on Linux host)."

# 3. Restore AD DS OUs, Groups & Agent Users (if AD DS is installed on this server)
$adSrc = Resolve-BackupFolder @("01_AD_DS", "ad_gpo")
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
                if (-not $sam -or $sam -in @("Administrator", "Guest", "krbtgt", "DefaultAccount", "WDAGUtilityAccount", "nogoros-admin")) {
                    continue
                }
                if (-not (Get-ADUser -Identity $sam -ErrorAction SilentlyContinue)) {
                    $upn = if ($u.UserPrincipalName) { $u.UserPrincipalName } else { "$sam@winserver.local" }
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
$iisSrc = Resolve-BackupFolder @("03_IIS_Config", "iis")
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

# 5. Restore SQL Express .bak databases (via built-in .NET SqlClient + InstanceDefaultBackupPath so MSSQL$SQLEXPRESS never hits ACL error 5)
$sqlSrc = Resolve-BackupFolder @("04_SQL_Express", "sql")
if (Test-Path $sqlSrc) {
    $bakFiles = @(Get-ChildItem -Path $sqlSrc -Filter "*.bak" -ErrorAction SilentlyContinue)
    if ($bakFiles.Count -gt 0) {
        if ((-not (Get-Service 'MSSQL$SQLEXPRESS' -ErrorAction SilentlyContinue)) -and (Get-Command choco -ErrorAction SilentlyContinue)) {
            choco install sql-server-express -y | Out-Null
        }
        if (Get-Service 'MSSQL$SQLEXPRESS' -ErrorAction SilentlyContinue) {
            Write-Output "[6/6] Restoring SQL Server Express .bak databases..."
            Start-Service 'MSSQL$SQLEXPRESS' -ErrorAction SilentlyContinue
            try {
                $conn = New-Object System.Data.SqlClient.SqlConnection("Server=.\SQLEXPRESS;Database=master;Integrated Security=True;Encrypt=False;TrustServerCertificate=True;Connection Timeout=15;")
                $conn.Open()
                $cmdPath = $conn.CreateCommand()
                $cmdPath.CommandText = "SELECT CAST(SERVERPROPERTY('InstanceDefaultBackupPath') AS NVARCHAR(4000));"
                $sqlDefaultBakDir = ([string]$cmdPath.ExecuteScalar()).Trim()
                if (-not $sqlDefaultBakDir -or -not (Test-Path $sqlDefaultBakDir)) {
                    $sqlDefaultBakDir = "C:\Windows\Temp"
                }
                foreach ($bf in $bakFiles) {
                    $dbName = $bf.BaseName
                    $stageBak = Join-Path $sqlDefaultBakDir "${dbName}_restore_stage.bak"
                    Copy-Item -Path $bf.FullName -Destination $stageBak -Force
                    try {
                        $safeDb = $dbName.Replace("]", "]]")
                        $safePath = $stageBak.Replace("'", "''")
                        $cmdRes = $conn.CreateCommand()
                        $cmdRes.CommandTimeout = 180
                        $cmdRes.CommandText = "IF DB_ID(N'$($dbName.Replace("'", "''"))') IS NOT NULL ALTER DATABASE [$safeDb] SET SINGLE_USER WITH ROLLBACK IMMEDIATE; RESTORE DATABASE [$safeDb] FROM DISK = N'$safePath' WITH REPLACE; ALTER DATABASE [$safeDb] SET MULTI_USER;"
                        [void]$cmdRes.ExecuteNonQuery()
                        Write-Output "  Restored SQL DB: $dbName"
                    } catch {
                        Write-Output "  SQL restore warning for ${dbName}: $($_.Exception.Message)"
                    } finally {
                        Remove-Item -Path $stageBak -Force -ErrorAction SilentlyContinue
                    }
                }
                $conn.Close()
            } catch {
                Write-Output "  SQL connection warning during restore: $($_.Exception.Message)"
            }
        }
    }
}

Remove-Item -Path $StageDir -Recurse -Force -ErrorAction SilentlyContinue

# Re-apply strict AD isolation, C:\WinServer\public permissions, and privileged Hermes Agent co-pilot after restore
foreach ($isoScript in @(
    (Join-Path $PSScriptRoot "isolate-ad-and-public.ps1"),
    "C:\OEM\isolate-ad-and-public.ps1"
)) {
    if (Test-Path $isoScript) {
        & $isoScript
        break
    }
}
foreach ($hermesScript in @(
    (Join-Path $PSScriptRoot "setup-hermes-agent.ps1"),
    "C:\OEM\setup-hermes-agent.ps1"
)) {
    if (Test-Path $hermesScript) {
        & $hermesScript
        break
    }
}

# Ensure Node.js LTS (Vite React), Git safe.directory, shared .git ACL inheritance, and live IIS publish from ColonyApp source
if ((-not (Get-Command node -ErrorAction SilentlyContinue)) -and (Get-Command choco -ErrorAction SilentlyContinue)) {
    choco install nodejs-lts -y --no-progress | Out-Null
}
if (Test-Path "C:\Program Files\nodejs") {
    $env:Path += ";C:\Program Files\nodejs"
}
if ((-not (Test-Path "C:\Program Files\Git\cmd\git.exe")) -and (-not (Get-Command git -ErrorAction SilentlyContinue)) -and (Get-Command choco -ErrorAction SilentlyContinue)) {
    choco install git -y | Out-Null
}
if (Test-Path "C:\Program Files\Git\cmd") {
    $env:Path += ";C:\Program Files\Git\cmd"
}
if (Get-Command git -ErrorAction SilentlyContinue) {
    git config --global --add safe.directory C:/WinServer/public/Apps 2>$null
}
if (Test-Path "C:\WinServer\public\Apps\.git") {
    icacls "C:\WinServer\public\Apps\.git" /reset /T /Q | Out-Null
}
# Purge any restored legacy BankWeb folders before rebuilding
Get-ChildItem -Path "C:\WinServer", "C:\inetpub\wwwroot" -Recurse -Force -ErrorAction SilentlyContinue |
    Where-Object { $_.Name -match "(?i)bankweb" } |
    Sort-Object { $_.FullName.Length } -Descending |
    ForEach-Object { Remove-Item -LiteralPath $_.FullName -Recurse -Force -ErrorAction SilentlyContinue }

$vitePkg = "C:\WinServer\public\Apps\ColonyApp\frontend\package.json"
if ((Test-Path $vitePkg) -and (Get-Command npm -ErrorAction SilentlyContinue)) {
    Write-Output "Building Vite (React) frontend into ColonyApp\wwwroot..."
    npm --prefix "C:\WinServer\public\Apps\ColonyApp\frontend" install --no-audit --no-fund 2>$null | Out-Null
    npm --prefix "C:\WinServer\public\Apps\ColonyApp\frontend" run build 2>$null | Out-Null
}
$colonyCsproj = Get-ChildItem -Path "C:\WinServer\public\Apps\ColonyApp" -Filter "*.csproj" -ErrorAction SilentlyContinue | Select-Object -First 1
if ($colonyCsproj -and (Get-Command dotnet -ErrorAction SilentlyContinue)) {
    Write-Output "Rebuilding IIS live output from restored ColonyApp source..."
    New-Item -ItemType Directory -Path "C:\WinServer\public\Apps\live" -Force -ErrorAction SilentlyContinue | Out-Null
    'Restoring...' | Set-Content "C:\WinServer\public\Apps\live\app_offline.htm" -ErrorAction SilentlyContinue
    Start-Sleep -Seconds 2
    dotnet publish $colonyCsproj.FullName -c Release -o "C:\WinServer\public\Apps\live" -p:ErrorOnDuplicatePublishOutputFiles=false | Out-Null
    Remove-Item "C:\WinServer\public\Apps\live\app_offline.htm" -Force -ErrorAction SilentlyContinue
}

Write-Output "RESTORE COMPLETE from $BackupZip"
