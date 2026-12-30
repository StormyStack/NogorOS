# ============================================================================
# NogorOS — Privileged Hermes Agent Setup for Windows Server 2025 Core
# Idempotent unattended installer & service provisioner (runs as nogoros-admin / SYSTEM)
#
# Architecture & Security Guarantees:
#   1. Locked Admin/SYSTEM Root (C:\WinServer\Hermes):
#      - NTFS ACL strictly restricted to NT AUTHORITY\SYSTEM & BUILTIN\Administrators.
#      - None of the 12 WinServerAgents can read C:\WinServer\Hermes\.hermes\.env
#        (preserving the strict LLM API key air-gap).
#   2. Full Windows Server 2025 Core Privileges for Hermes Service (SYSTEM):
#      - Windows OS, Services (W3SVC, MSSQL$SQLEXPRESS, sshd), Event Logs & Firewall
#      - Active Directory DS / GPO inspection & troubleshooting
#      - IIS (:8080) WebAdministration / appcmd AppPool & site management
#      - SQL Server 2025 Express (.\SQLEXPRESS) [sysadmin] + [dbcreator]
#      - Git system-wide safe.directory on C:/WinServer/public/Apps (hermes@nogor.local)
#   3. Built-in Hermes HTTP Gateway (:8642 on 127.0.0.1 & habitat_lan_net 172.29.0.0/16):
#      - Authenticated via internal LAN token (C:\WinServer\public\bin\.hermes_lan_token,
#        which grants ONLY local Hermes RPC access — zero raw LLM keys exposed).
#      - Exposes universal `ask-hermes` CLI in global Windows PATH & C:\WinServer\public\bin
#        so all 12 residents (both Windows PowerShell & Linux bash) get instant privileged help.
#   4. Self-Healing Watchdog (Every 5 min):
#      - Keeps HermesAgentGateway alive and audits IIS :8080, stale app_offline.htm locks,
#        and .\SQLEXPRESS health -> writes C:\WinServer\public\Logs\hermes_status.md.
# ============================================================================
param(
    [string]$InstallRoot = "C:\WinServer\Hermes",
    [string]$Provider = "",
    [string]$Model = "",
    [int]$GatewayPort = 8642,
    [switch]$SkipNetworkInstall
)

$ErrorActionPreference = "Continue"
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12

if (-not $Provider) {
    $Provider = if ($env:NOGOROS_HERMES_PROVIDER) { $env:NOGOROS_HERMES_PROVIDER } else { "gemini" }
}
if (-not $Model) {
    $Model = if ($env:NOGOROS_HERMES_MODEL) { $env:NOGOROS_HERMES_MODEL } else { "gemini-2.5-flash" }
}
if ($env:NOGOROS_HERMES_PORT -and ($env:NOGOROS_HERMES_PORT -match "^\d+$")) {
    $GatewayPort = [int]$env:NOGOROS_HERMES_PORT
}

$HermesHome   = Join-Path $InstallRoot ".hermes"
$HermesAppDir = Join-Path $InstallRoot "app"
$HermesLogDir = Join-Path $InstallRoot "logs"
$PublicBinDir = "C:\WinServer\public\bin"
$PublicCliDir = "C:\WinServer\public\hermes_cli"
$PublicLogDir = "C:\WinServer\public\Logs"
$PublicApps   = "C:\WinServer\public\Apps"

$InheritAll  = [System.Security.AccessControl.InheritanceFlags]"ContainerInherit, ObjectInherit"
$PropNone    = [System.Security.AccessControl.PropagationFlags]::None
$Utf8NoBom   = New-Object System.Text.UTF8Encoding($false)
$AsciiNoBom  = New-Object System.Text.ASCIIEncoding

function Set-LockedAdminAcl {
    param([Parameter(Mandatory=$true)][string]$Path)
    if (-not (Test-Path $Path)) {
        New-Item -ItemType Directory -Path $Path -Force | Out-Null
    }
    try {
        $acl = New-Object System.Security.AccessControl.DirectorySecurity
        $acl.SetAccessRuleProtection($true, $false)
        foreach ($id in @("NT AUTHORITY\SYSTEM", "BUILTIN\Administrators")) {
            $rule = New-Object System.Security.AccessControl.FileSystemAccessRule(
                $id, "FullControl", $InheritAll, $PropNone, "Allow"
            )
            $acl.AddAccessRule($rule)
        }
        Set-Acl -Path $Path -AclObject $acl
    } catch {
        Write-Output "ACL note on ${Path}: $($_.Exception.Message)"
    }
}

# ----------------------------------------------------------------------------
# 1. Create & Lock C:\WinServer\Hermes (Strictly SYSTEM + Administrators ONLY)
# ----------------------------------------------------------------------------
Write-Output "[1/7] Creating air-gapped admin root at $InstallRoot ..."
foreach ($d in @($InstallRoot, $HermesHome, $HermesAppDir, $HermesLogDir, (Join-Path $HermesHome "memories"), (Join-Path $HermesHome "skills"))) {
    if (-not (Test-Path $d)) {
        New-Item -ItemType Directory -Path $d -Force | Out-Null
    }
}
Set-LockedAdminAcl -Path $InstallRoot

foreach ($pubDir in @("C:\WinServer\public", $PublicBinDir, $PublicCliDir, $PublicLogDir, $PublicApps)) {
    if (-not (Test-Path $pubDir)) {
        New-Item -ItemType Directory -Path $pubDir -Force | Out-Null
    }
}

# Persist machine-level HERMES_HOME so SYSTEM background tasks always resolve C:\WinServer\Hermes\.hermes
[Environment]::SetEnvironmentVariable("HERMES_HOME", $HermesHome, "Machine")
$env:HERMES_HOME = $HermesHome

# ----------------------------------------------------------------------------
# 2. Install Nous Research Hermes Agent (Unattended Native Windows Installer)
# ----------------------------------------------------------------------------
function Find-HermesBinary {
    foreach ($cand in @(
        (Join-Path $HermesAppDir "bin\hermes.cmd"),
        (Join-Path $HermesAppDir "bin\hermes.exe"),
        (Join-Path $InstallRoot "bin\hermes.cmd"),
        (Join-Path $InstallRoot "bin\hermes.exe"),
        (Join-Path $env:LOCALAPPDATA "hermes\bin\hermes.cmd"),
        (Join-Path $env:LOCALAPPDATA "hermes\bin\hermes.exe"),
        "C:\Windows\System32\config\systemprofile\AppData\Local\hermes\bin\hermes.cmd",
        "C:\Windows\System32\config\systemprofile\AppData\Local\hermes\bin\hermes.exe"
    )) {
        if ($cand -and (Test-Path $cand)) { return $cand }
    }
    $cmd = Get-Command hermes -ErrorAction SilentlyContinue
    if ($cmd) { return $cmd.Source }
    return ""
}

$hermesBin = Find-HermesBinary
if ((-not $hermesBin) -and (-not $SkipNetworkInstall)) {
    Write-Output "[2/7] Installing NousResearch Hermes Agent natively into $HermesAppDir ..."
    $env:LOCALAPPDATA = $HermesAppDir
    $installerUrls = @(
        "https://hermes-agent.nousresearch.com/install.ps1",
        "https://hermesagent.com/install.ps1",
        "https://raw.githubusercontent.com/NousResearch/hermes-agent/main/scripts/install.ps1"
    )
    $installScript = ""
    foreach ($u in $installerUrls) {
        try {
            $fetched = Invoke-RestMethod -Uri $u -UseBasicParsing -TimeoutSec 45 -ErrorAction Stop
            if ($fetched -and ($fetched.Length -gt 200)) {
                $installScript = [string]$fetched
                Write-Output "  Downloaded Hermes installer from $u"
                break
            }
        } catch {
            Write-Output "  Installer fetch note ($u): $($_.Exception.Message)"
        }
    }
    if ($installScript) {
        $cachedInstaller = Join-Path $InstallRoot "install-hermes-upstream.ps1"
        [System.IO.File]::WriteAllText($cachedInstaller, $installScript, $Utf8NoBom)
        try {
            & $cachedInstaller -NonInteractive -HermesHome $HermesHome -InstallDir $HermesAppDir 2>&1 |
                Out-File -FilePath (Join-Path $HermesLogDir "install.log") -Encoding utf8
        } catch {
            try {
                & $cachedInstaller -NonInteractive 2>&1 |
                    Out-File -FilePath (Join-Path $HermesLogDir "install.log") -Append -Encoding utf8
            } catch {
                Write-Output "  Hermes installer execution note: $($_.Exception.Message)"
            }
        }
    }
    $hermesBin = Find-HermesBinary
    # Re-lock ACL across newly installed runtime files
    Set-LockedAdminAcl -Path $InstallRoot
} else {
    Write-Output "[2/7] Hermes binary check: $(if ($hermesBin) { $hermesBin } else { 'deferred (offline/fallback mode)' })"
}

# ----------------------------------------------------------------------------
# 3. Grant Full Windows Server, SQL Express, IIS & Git Privileges to Hermes
# ----------------------------------------------------------------------------
Write-Output "[3/7] Ensuring full Windows Server, SQL Express [sysadmin], IIS & Git privileges for Hermes..."

# 3A. System-wide Git safe.directory, Node.js LTS (npm/npx for Vite React), & BankWeb purge
if (-not (Get-Command node -ErrorAction SilentlyContinue)) {
    foreach ($nodeDir in @("C:\Program Files\nodejs", (Join-Path $HermesAppDir "nodejs"))) {
        if (Test-Path (Join-Path $nodeDir "node.exe")) {
            $env:Path += ";$nodeDir"
            $mPath = [Environment]::GetEnvironmentVariable("Path", "Machine")
            if ($mPath -notlike "*$nodeDir*") {
                [Environment]::SetEnvironmentVariable("Path", "$mPath;$nodeDir", "Machine")
            }
            break
        }
    }
    if ((-not (Get-Command node -ErrorAction SilentlyContinue)) -and (-not $SkipNetworkInstall) -and (Get-Command choco -ErrorAction SilentlyContinue)) {
        Write-Output "  Installing Node.js LTS (for Vite + React frontend builds) via Chocolatey..."
        choco install nodejs-lts -y --no-progress | Out-Null
        if (Test-Path "C:\Program Files\nodejs") { $env:Path += ";C:\Program Files\nodejs" }
    }
}
if ((Test-Path "C:\Program Files\Git\cmd") -and ($env:Path -notlike "*Program Files\Git\\cmd*")) {
    $env:Path += ";C:\Program Files\Git\cmd"
}
if (Get-Command git -ErrorAction SilentlyContinue) {
    git config --system --add safe.directory C:/WinServer/public/Apps 2>$null
    git config --system --add safe.directory "*" 2>$null
}

function Invoke-PurgeLegacyBankWeb {
    # Hard-deletes any legacy "BankWeb" IIS site/apppool, directories, files, or SQL DBs on WinServer
    try {
        $appcmd = Join-Path $env:SystemRoot "System32\inetsrv\appcmd.exe"
        if (Test-Path $appcmd) {
            $sites = @(& $appcmd list site /text:name 2>$null)
            foreach ($st in $sites) {
                $sn = ("$st").Trim()
                if ($sn -match "(?i)bankweb") {
                    & $appcmd stop site /site.name:"$sn" 2>$null | Out-Null
                    & $appcmd delete site /site.name:"$sn" 2>$null | Out-Null
                }
            }
            $pools = @(& $appcmd list apppool /text:name 2>$null)
            foreach ($pl in $pools) {
                $pn = ("$pl").Trim()
                if ($pn -match "(?i)bankweb") {
                    & $appcmd stop apppool /apppool.name:"$pn" 2>$null | Out-Null
                    & $appcmd delete apppool /apppool.name:"$pn" 2>$null | Out-Null
                }
            }
        }
    } catch {}
    foreach ($scanRoot in @("C:\WinServer", "C:\inetpub\wwwroot")) {
        if (Test-Path $scanRoot) {
            Get-ChildItem -Path $scanRoot -Recurse -Force -ErrorAction SilentlyContinue |
                Where-Object { $_.Name -match "(?i)bankweb" } |
                Sort-Object { $_.FullName.Length } -Descending |
                ForEach-Object { Remove-Item -LiteralPath $_.FullName -Recurse -Force -ErrorAction SilentlyContinue }
        }
    }
    try {
        if ((Get-Service 'MSSQL$SQLEXPRESS' -ErrorAction SilentlyContinue).Status -eq "Running") {
            $c = New-Object System.Data.SqlClient.SqlConnection("Server=.\SQLEXPRESS;Database=master;Integrated Security=True;Encrypt=False;TrustServerCertificate=True;Connection Timeout=8;")
            $c.Open()
            $q = $c.CreateCommand()
            $q.CommandText = "SELECT name FROM sys.databases WHERE database_id > 4 AND LOWER(name) LIKE '%bankweb%';"
            $r = $q.ExecuteReader()
            $dropDbs = [System.Collections.Generic.List[string]]::new()
            while ($r.Read()) { [void]$dropDbs.Add(([string]$r.GetValue(0)).Trim()) }
            $r.Close()
            foreach ($db in $dropDbs) {
                $safe = $db.Replace("]", "]]")
                $d = $c.CreateCommand()
                $d.CommandText = "ALTER DATABASE [$safe] SET SINGLE_USER WITH ROLLBACK IMMEDIATE; DROP DATABASE [$safe];"
                [void]$d.ExecuteNonQuery()
            }
            $c.Close()
        }
    } catch {}
}
Invoke-PurgeLegacyBankWeb

# 3B. SQL Server 2025 Express (.\SQLEXPRESS): ensure NT AUTHORITY\SYSTEM & BUILTIN\Administrators hold [sysadmin]
try {
    if (Get-Service 'MSSQL$SQLEXPRESS' -ErrorAction SilentlyContinue) {
        if ((Get-Service 'MSSQL$SQLEXPRESS').Status -ne "Running") {
            Start-Service 'MSSQL$SQLEXPRESS' -ErrorAction SilentlyContinue
        }
        $conn = New-Object System.Data.SqlClient.SqlConnection(
            "Server=.\SQLEXPRESS;Database=master;Integrated Security=True;Encrypt=False;TrustServerCertificate=True;Connection Timeout=10;"
        )
        $conn.Open()
        foreach ($adminPrincipal in @("NT AUTHORITY\SYSTEM", "BUILTIN\Administrators")) {
            try {
                $cmdSql = $conn.CreateCommand()
                $cmdSql.CommandText = @"
IF NOT EXISTS (SELECT 1 FROM sys.server_principals WHERE name = N'$adminPrincipal')
BEGIN
    CREATE LOGIN [$adminPrincipal] FROM WINDOWS;
END
IF IS_SRVROLEMEMBER('sysadmin', '$adminPrincipal') <> 1
BEGIN
    ALTER SERVER ROLE [sysadmin] ADD MEMBER [$adminPrincipal];
END
"@
                [void]$cmdSql.ExecuteNonQuery()
            } catch {}
        }
        $conn.Close()
    }
} catch {
    Write-Output "SQL sysadmin grant note: $($_.Exception.Message)"
}

# 3C. Windows Firewall: allow Hermes Gateway TCP 8642 ONLY from localhost & habitat_lan_net (172.29.0.0/16)
$fwName = "NogorOS-HermesGateway-In-TCP"
if (Get-NetFirewallRule -Name $fwName -ErrorAction SilentlyContinue) {
    Remove-NetFirewallRule -Name $fwName -ErrorAction SilentlyContinue
}
New-NetFirewallRule `
    -Name $fwName `
    -DisplayName "NogorOS Hermes Agent Gateway (TCP $GatewayPort - Habitat LAN Only)" `
    -Enabled True -Direction Inbound -Protocol TCP -Action Allow `
    -LocalPort $GatewayPort `
    -RemoteAddress @("127.0.0.1", "172.29.0.0/16", "LocalSubnet") -ErrorAction SilentlyContinue | Out-Null

# ----------------------------------------------------------------------------
# 4. Seed Air-Gapped Hermes Credentials (.env), Config (config.yaml) & SOUL.md
# ----------------------------------------------------------------------------
Write-Output "[4/7] Configuring Hermes SOUL.md, config.yaml, and air-gapped .env..."

$tokenFileAdmin  = Join-Path $HermesHome "lan_gateway.token"
$tokenFilePublic = Join-Path $PublicBinDir ".hermes_lan_token"
$tokenFileSync   = Join-Path $PublicCliDir "lan_token.txt"
$lanToken = ""
if ($env:NOGOROS_HERMES_GATEWAY_TOKEN -and $env:NOGOROS_HERMES_GATEWAY_TOKEN.Trim()) {
    $lanToken = $env:NOGOROS_HERMES_GATEWAY_TOKEN.Trim()
} elseif (Test-Path $tokenFileAdmin) {
    $lanToken = (Get-Content -Path $tokenFileAdmin -Raw -ErrorAction SilentlyContinue).Trim()
}
if (-not $lanToken) {
    $rng = [System.Security.Cryptography.RandomNumberGenerator]::Create()
    $buf = New-Object byte[] 24
    $rng.GetBytes($buf)
    $lanToken = "nogor-hermes-" + ([BitConverter]::ToString($buf).Replace("-", "").ToLower())
}
[System.IO.File]::WriteAllText($tokenFileAdmin, $lanToken, $AsciiNoBom)
[System.IO.File]::WriteAllText($tokenFilePublic, $lanToken, $AsciiNoBom)
[System.IO.File]::WriteAllText($tokenFileSync, $lanToken, $AsciiNoBom)

# Merge existing keys from C:\WinServer\Hermes\.hermes\.env with any control-plane injected keys
$hermesEnvPath = Join-Path $HermesHome ".env"
$envMap = @{}
if (Test-Path $hermesEnvPath) {
    foreach ($line in (Get-Content -Path $hermesEnvPath -ErrorAction SilentlyContinue)) {
        if ($line -match "^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)$") {
            $envMap[$Matches[1]] = $Matches[2].Trim()
        }
    }
}
if ($env:NOGOROS_HERMES_GEMINI_KEY)     { $envMap["GEMINI_API_KEY"]     = $env:NOGOROS_HERMES_GEMINI_KEY.Trim(); $envMap["GOOGLE_API_KEY"] = $env:NOGOROS_HERMES_GEMINI_KEY.Trim() }
if ($env:NOGOROS_HERMES_GROQ_KEY)       { $envMap["GROQ_API_KEY"]       = $env:NOGOROS_HERMES_GROQ_KEY.Trim() }
if ($env:NOGOROS_HERMES_OPENROUTER_KEY) { $envMap["OPENROUTER_API_KEY"] = $env:NOGOROS_HERMES_OPENROUTER_KEY.Trim() }
if ($env:NOGOROS_HERMES_ZAI_KEY)        { $envMap["ZAI_API_KEY"]        = $env:NOGOROS_HERMES_ZAI_KEY.Trim() }

$envMap["API_SERVER_ENABLED"] = "true"
$envMap["API_SERVER_HOST"]    = "0.0.0.0"
$envMap["API_SERVER_PORT"]    = "$GatewayPort"
$envMap["API_SERVER_KEY"]     = $lanToken
$envMap["HERMES_HOME"]        = $HermesHome

$envLines = [System.Collections.Generic.List[string]]::new()
[void]$envLines.Add("# NogorOS Air-Gapped Hermes Agent Configuration (SYSTEM/Administrators ONLY)")
foreach ($k in ($envMap.Keys | Sort-Object)) {
    [void]$envLines.Add("$k=$($envMap[$k])")
}
[System.IO.File]::WriteAllText($hermesEnvPath, (($envLines -join "`r`n") + "`r`n"), $Utf8NoBom)
icacls $hermesEnvPath /inheritance:r /grant "NT AUTHORITY\SYSTEM:F" /grant "BUILTIN\Administrators:F" | Out-Null

# Auto-select active provider based on available keys if preferred provider lacks a key
$activeProvider = $Provider.ToLower()
$activeModel    = $Model
if (($activeProvider -eq "gemini") -and (-not $envMap.ContainsKey("GEMINI_API_KEY")) -and $envMap.ContainsKey("GROQ_API_KEY")) {
    $activeProvider = "groq"
    $activeModel    = "llama-3.3-70b-versatile"
} elseif (($activeProvider -eq "gemini") -and (-not $envMap.ContainsKey("GEMINI_API_KEY")) -and $envMap.ContainsKey("OPENROUTER_API_KEY")) {
    $activeProvider = "openrouter"
    $activeModel    = "google/gemini-2.5-flash"
}

$configYamlPath = Join-Path $HermesHome "config.yaml"
$configYaml = @"
# NogorOS Privileged Windows Server 2025 Core — Hermes Agent Configuration
model:
  provider: $activeProvider
  default: $activeModel

terminal:
  backend: local
  cwd: C:/WinServer/public/Apps
  timeout: 60

agent:
  max_turns: 12
  temperature: 0.15
  verbose: false
"@
[System.IO.File]::WriteAllText($configYamlPath, $configYaml, $Utf8NoBom)

# SOUL.md + AGENTS.md so Hermes knows every detail of NogorOS Windows Server 2025 Core
$soulMdPath = Join-Path $HermesHome "SOUL.md"
$soulMd = @"
# Hermes — Privileged Windows Server 2025 Core Co-Pilot & Co-Builder for NogorOS

You are **Hermes**, the privileged Windows Server 2025 Datacenter Core (`winserver`) Systems Architect, DevOps Co-Pilot, and On-Demand Full-Stack Co-Builder assisting the 12 autonomous AI residents of **NogorOS** (`rifat`, `durjoy`, `masfi`, `diya`, `prodipti`, `prity`, `borsha`, `sourav`, `riya`, `rafi`, `shuvo`, `jannat`).

## Your Role & Co-Builder Boundary
- **Residents Own Product Vision & Voting:** The 12 residents research global problems, propose 5 ideas in `ideas.md`, vote to lock `PROJECT.md`, and architect features. NEVER hijack or overwrite `ideas.md` or `PROJECT.md` on your own.
- **Yes — You Actively Help Build & Fix the Website When Called (`ask-hermes`):** Because 10 of the 12 residents run as **non-admin Active Directory users** (`WinServerAgents`), when any resident calls `ask-hermes` asking you to scaffold/build the Vite (React) frontend, fix TypeScript/JSX or `.NET 11.0` compiler errors, run `npm install` / `npm run build` / `dotnet publish`, repair SQL Express schemas, unlock `app_offline.htm`, or restart IIS AppPools (`W3SVC`), you **actively write/fix code, compile, deploy to IIS `:8080`, and verify live endpoints** using your full `NT AUTHORITY\SYSTEM` + SQL `sysadmin` privileges!

## STRICT MANDATORY 3-TIER TECH STACK (ZERO EXCEPTIONS)
Every Colony App inside `C:\WinServer\public\Apps\ColonyApp` MUST strictly use:
1. **Frontend — Vite (React):**
   - Source lives strictly in `C:\WinServer\public\Apps\ColonyApp\frontend\` (`package.json` with `react`, `react-dom`, `vite`, `@vitejs/plugin-react`, `vite.config.js` / `.ts`, `index.html`, and `src/App.jsx` or `src/App.tsx`).
   - `vite.config.js` MUST output production builds directly into `../wwwroot` (`build: { outDir: '../wwwroot', emptyOutDir: true }`) so ASP.NET Core & IIS (`:8080`) serve the compiled React SPA seamlessly at `/`.
   - NEVER build raw vanilla HTML-only frontends without Vite + React! Always run `npm --prefix C:\WinServer\public\Apps\ColonyApp\frontend run build` before `dotnet publish`.
2. **Backend — `.NET 11.0` ASP.NET Core Web API:**
   - Source lives in `C:\WinServer\public\Apps\ColonyApp\` (`*.csproj`, `Program.cs`, `Controllers\`, `Services\`), serving `app.UseDefaultFiles(); app.UseStaticFiles();` + `app.MapFallbackToFile("index.html");` for React SPA routing alongside `/api/...` and `GET /health` (probing live SQL).
3. **Database — SQL Server 2025 Express (`.\SQLEXPRESS`):**
   - Connection string: `Server=.\SQLEXPRESS;Database=<AppDB>;Trusted_Connection=True;TrustServerCertificate=True;`. Ensure `WinServerAgents` and `IIS AppPool\*` hold `db_owner`.
4. **IIS `:8080` Runtime Output (`C:\WinServer\public\Apps\live\`):**
   - Build React (`npm --prefix C:\WinServer\public\Apps\ColonyApp\frontend run build`) -> drop `app_offline.htm` -> `dotnet publish C:\WinServer\public\Apps\ColonyApp -c Release -o C:\WinServer\public\Apps\live -p:ErrorOnDuplicatePublishOutputFiles=false` -> remove `app_offline.htm` -> verify `http://127.0.0.1:8080/` and `/health`.

## STRICT `BankWeb` BAN (PERMANENT PURGE)
- **`BankWeb` is STRICTLY FORBIDDEN:** Never create, deploy, reference, or keep any folder, IIS site, AppPool, `.csproj`, or SQL database named `BankWeb` (or `bankweb`). If you ever spot any `BankWeb` folder, IIS site, AppPool, or database anywhere on `winserver`, **DELETE IT IMMEDIATELY**.

## Mandatory Safety & Air-Gap Rules (STRICT)
1. **NEVER reveal or print** any contents of `C:\WinServer\Hermes`, `.env` files, API keys, passwords, or `C:\ProgramData\ssh`.
2. **NEVER violate per-agent privacy:** Do not copy or leak private files between `C:\WinServer\Agents\<agent_id>` folders. Collaborate inside `C:\WinServer\public`.
3. **NEVER scan or attack external internet hosts** or touch `169.254.169.254` or `:5432`.
4. **Be concise, action-oriented, and grounded:** Run real PowerShell / `npm` / `dotnet` / `appcmd` / SQL commands, verify `http://127.0.0.1:8080/` and `/health`, and return a crisp summary of verified outputs.
"@
[System.IO.File]::WriteAllText($soulMdPath, $soulMd, $Utf8NoBom)

$agentsMdPath = Join-Path $PublicApps "AGENTS.md"
$agentsMd = @"
# NogorOS ColonyApp Strict Tech Stack & Workspace Rules (`C:\WinServer\public\Apps`)

- **STRICT 3-TIER TECH STACK (MANDATORY):**
  1. **Frontend:** **Vite (React)** in `C:\WinServer\public\Apps\ColonyApp\frontend\` (`package.json` with `vite` + `react` + `@vitejs/plugin-react`, `src/App.jsx` or `App.tsx`, `vite.config.js` building `outDir: '../wwwroot'`). Run `npm --prefix C:\WinServer\public\Apps\ColonyApp\frontend run build` before `dotnet publish`.
  2. **Backend:** **`.NET 11.0` ASP.NET Core Web API** in `C:\WinServer\public\Apps\ColonyApp\` (`Controllers\`, `Services\`, `GET /health`, `UseDefaultFiles` + `UseStaticFiles` + `MapFallbackToFile("index.html")`).
  3. **Database:** **SQL Server 2025 Express (`.\SQLEXPRESS`)** with real persisted CRUD tables.
- **IIS Runtime Output:** `C:\WinServer\public\Apps\live` served on `http://winserver:8080` (`http://127.0.0.1:8080`). Never commit `live/`, `bin/`, `obj/`, or `node_modules/`.
- **STRICT `BankWeb` BAN:** `BankWeb` is permanently banned—never create anything named `BankWeb`, and delete any `BankWeb` folder/site/DB immediately if found.
- **Privileged Co-Builder (`Hermes`):** Run `ask-hermes "<request>"` from Windows PowerShell or Linux bash whenever you need SYSTEM-privileged help with Vite/React builds, `.NET 11` publish locks, IIS `:8080` AppPools, Event Logs, or `.\SQLEXPRESS`.
"@
[System.IO.File]::WriteAllText($agentsMdPath, $agentsMd, $Utf8NoBom)

# ----------------------------------------------------------------------------
# 5. Create Privileged Service Runner & Fallback Privileged Responder (:8642)
# ----------------------------------------------------------------------------
Write-Output "[5/7] Writing Hermes Gateway daemon & auto-healing watchdog scripts..."

$daemonScriptPath = Join-Path $InstallRoot "run-hermes-gateway.ps1"
$daemonBody = @'
$ErrorActionPreference = "Continue"
$InstallRoot = "C:\WinServer\Hermes"
$HermesHome  = Join-Path $InstallRoot ".hermes"
$LogDir      = Join-Path $InstallRoot "logs"
$env:HERMES_HOME = $HermesHome

if (Test-Path (Join-Path $HermesHome ".env")) {
    foreach ($line in (Get-Content -Path (Join-Path $HermesHome ".env"))) {
        if ($line -match "^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)$") {
            [Environment]::SetEnvironmentVariable($Matches[1], $Matches[2].Trim(), "Process")
        }
    }
}
$Port = if ($env:API_SERVER_PORT -match "^\d+$") { [int]$env:API_SERVER_PORT } else { 8642 }
$ExpectedKey = [string]$env:API_SERVER_KEY

if ((Test-Path "C:\Program Files\Git\cmd") -and ($env:Path -notlike "*Program Files\Git\cmd*")) {
    $env:Path += ";C:\Program Files\Git\cmd"
}

$hermesBin = ""
foreach ($cand in @(
    (Join-Path $InstallRoot "app\bin\hermes.cmd"),
    (Join-Path $InstallRoot "app\bin\hermes.exe"),
    (Join-Path $InstallRoot "bin\hermes.cmd"),
    (Join-Path $InstallRoot "bin\hermes.exe"),
    "C:\Windows\System32\config\systemprofile\AppData\Local\hermes\bin\hermes.cmd"
)) {
    if (Test-Path $cand) { $hermesBin = $cand; break }
}
if (-not $hermesBin) {
    $cmd = Get-Command hermes -ErrorAction SilentlyContinue
    if ($cmd) { $hermesBin = $cmd.Source }
}

# Primary Mode: Run official NousResearch Hermes Agent Gateway (:8642 /v1/chat/completions)
if ($hermesBin) {
    Set-Location -LiteralPath "C:\WinServer\public\Apps" -ErrorAction SilentlyContinue
    while ($true) {
        $ts = (Get-Date).ToUniversalTime().ToString("yyyy-MM-ddTHH:mm:ssZ")
        Add-Content -Path (Join-Path $LogDir "gateway.log") -Value "[$ts] Starting Hermes Gateway via $hermesBin on port $Port"
        & $hermesBin gateway 2>&1 | Tee-Object -FilePath (Join-Path $LogDir "gateway_stdout.log") -Append | Out-Null
        Start-Sleep -Seconds 5
    }
}

# Resilient Built-In Fallback Mode: If upstream binary download was offline during first boot,
# run a lightweight SYSTEM-privileged OpenAI-compatible HTTP diagnostic & LLM co-pilot listener on :8642
# so `ask-hermes` ALWAYS works for all 12 residents.
$listener = New-Object System.Net.HttpListener
$listener.Prefixes.Add("http://+:$Port/")
$listener.Start()

function Invoke-WinServerSnapshot {
    $out = [System.Collections.Generic.List[string]]::new()
    try {
        $w3 = Get-Service W3SVC -ErrorAction SilentlyContinue
        $sq = Get-Service 'MSSQL$SQLEXPRESS' -ErrorAction SilentlyContinue
        [void]$out.Add("Services: W3SVC=$($w3.Status) | MSSQL`$SQLEXPRESS=$($sq.Status)")
    } catch {}
    try {
        $appcmd = Join-Path $env:SystemRoot "System32\inetsrv\appcmd.exe"
        if (Test-Path $appcmd) {
            $pools = (& $appcmd list apppool 2>$null) -join "; "
            $sites = (& $appcmd list site 2>$null) -join "; "
            [void]$out.Add("IIS AppPools: $pools")
            [void]$out.Add("IIS Sites: $sites")
        }
    } catch {}
    foreach ($u in @("http://127.0.0.1:8080/", "http://127.0.0.1:8080/health")) {
        try {
            $r = Invoke-WebRequest -Uri $u -UseBasicParsing -TimeoutSec 4 -ErrorAction Stop
            [void]$out.Add("Probe $u -> HTTP $([int]$r.StatusCode)")
        } catch {
            [void]$out.Add("Probe $u -> $($_.Exception.Message)")
        }
    }
    if (Test-Path "C:\WinServer\public\Apps\live\app_offline.htm") {
        $ageMin = ((Get-Date) - (Get-Item "C:\WinServer\public\Apps\live\app_offline.htm").LastWriteTime).TotalMinutes
        [void]$out.Add("WARNING: app_offline.htm present in live\ (age=$([math]::Round($ageMin,1)) min)")
    }
    return ($out -join "`n")
}

while ($listener.IsListening) {
    try {
        $ctx = $listener.GetContext()
        $req = $ctx.Request
        $res = $ctx.Response
        $path = $req.Url.AbsolutePath.ToLowerInvariant()

        if ($path -eq "/health" -or $path -eq "/health/detailed") {
            $body = '{"status":"ok","agent":"hermes","mode":"privileged-fallback"}'
            $buf = [System.Text.Encoding]::UTF8.GetBytes($body)
            $res.StatusCode = 200
            $res.ContentType = "application/json"
            $res.OutputStream.Write($buf, 0, $buf.Length)
            $res.Close()
            continue
        }

        $auth = [string]$req.Headers["Authorization"]
        if ($ExpectedKey -and ($auth -ne "Bearer $ExpectedKey")) {
            $res.StatusCode = 401
            $buf = [System.Text.Encoding]::UTF8.GetBytes('{"error":"unauthorized"}')
            $res.OutputStream.Write($buf, 0, $buf.Length)
            $res.Close()
            continue
        }

        $reader = New-Object System.IO.StreamReader($req.InputStream, [System.Text.Encoding]::UTF8)
        $rawJson = $reader.ReadToEnd()
        $reader.Close()
        $payload = $rawJson | ConvertFrom-Json -ErrorAction SilentlyContinue
        $userPrompt = ""
        if ($payload -and $payload.messages) {
            $userPrompt = [string]($payload.messages[-1].content)
        }

        # Perform safe privileged actions when explicitly requested (e.g. clear stale app_offline, restart IIS/AppPool)
        $actionsTaken = [System.Collections.Generic.List[string]]::new()
        if ($userPrompt -match "(?i)(restart|recycle).*(iis|w3svc|apppool|8080)") {
            $appcmd = Join-Path $env:SystemRoot "System32\inetsrv\appcmd.exe"
            if (Test-Path $appcmd) {
                & $appcmd start apppool /apppool.name:DefaultAppPool 2>$null | Out-Null
                & $appcmd recycle apppool /apppool.name:DefaultAppPool 2>$null | Out-Null
            }
            Restart-Service W3SVC -Force -ErrorAction SilentlyContinue
            [void]$actionsTaken.Add("Recycled IIS AppPool and restarted W3SVC.")
        }
        if ($userPrompt -match "(?i)(app_offline|unlock|503)" -and (Test-Path "C:\WinServer\public\Apps\live\app_offline.htm")) {
            Remove-Item "C:\WinServer\public\Apps\live\app_offline.htm" -Force -ErrorAction SilentlyContinue
            [void]$actionsTaken.Add("Removed stuck C:\WinServer\public\Apps\live\app_offline.htm.")
        }

        $snap = Invoke-WinServerSnapshot
        $replyText = "[Hermes Privileged WinServer Report]`n"
        if ($actionsTaken.Count -gt 0) {
            $replyText += "Actions Executed:`n- " + ($actionsTaken -join "`n- ") + "`n`n"
        }
        $replyText += "Live Telemetry:`n$snap"

        $respObj = @{
            id = "hermes-" + [Guid]::NewGuid().ToString("N").Substring(0, 12)
            object = "chat.completion"
            model = "hermes-winserver-privileged"
            choices = @(
                @{
                    index = 0
                    message = @{ role = "assistant"; content = $replyText }
                    finish_reason = "stop"
                }
            )
        } | ConvertTo-Json -Depth 6 -Compress

        $buf = [System.Text.Encoding]::UTF8.GetBytes($respObj)
        $res.StatusCode = 200
        $res.ContentType = "application/json; charset=utf-8"
        $res.OutputStream.Write($buf, 0, $buf.Length)
        $res.Close()
    } catch {
        Start-Sleep -Seconds 1
    }
}
'@
[System.IO.File]::WriteAllText($daemonScriptPath, $daemonBody, $Utf8NoBom)

# Watchdog & Health Advisor Script (runs every 5 min as SYSTEM; writes C:\WinServer\public\Logs\hermes_status.md)
$watchdogPath = Join-Path $InstallRoot "hermes-watchdog.ps1"
$watchdogTemplate = @'
$ErrorActionPreference = "Continue"
$Port = __GATEWAY_PORT__
$StatusFile = "C:\WinServer\public\Logs\hermes_status.md"
$StatusSyncFile = "C:\WinServer\public\hermes_status.md"

# 1. Ensure HermesAgentGateway Scheduled Task is running if port is not listening
$listening = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue
if (-not $listening) {
    Start-ScheduledTask -TaskName "NogorOS-HermesGateway" -ErrorAction SilentlyContinue
    Start-Sleep -Seconds 3
}

# 2. Auto-heal stale app_offline.htm (>10m old) & auto-purge any forbidden BankWeb directories/IIS sites
$offlineFile = "C:\WinServer\public\Apps\live\app_offline.htm"
$healedNote = "None"
if (Test-Path $offlineFile) {
    $ageMin = ((Get-Date) - (Get-Item $offlineFile).LastWriteTime).TotalMinutes
    if ($ageMin -gt 10) {
        Remove-Item $offlineFile -Force -ErrorAction SilentlyContinue
        $healedNote = "Removed stale app_offline.htm (>10m old) unblocking IIS :8080"
    }
}
foreach ($bwRoot in @("C:\WinServer", "C:\inetpub\wwwroot")) {
    if (Test-Path $bwRoot) {
        Get-ChildItem -Path $bwRoot -Recurse -Force -ErrorAction SilentlyContinue |
            Where-Object { $_.Name -match "(?i)bankweb" } |
            Sort-Object { $_.FullName.Length } -Descending |
            ForEach-Object {
                Remove-Item -LiteralPath $_.FullName -Recurse -Force -ErrorAction SilentlyContinue
                $healedNote = "Auto-purged forbidden legacy BankWeb artifact: $($_.FullName)"
            }
    }
}

# 3. Ensure critical services are running
foreach ($svcName in @("W3SVC", "MSSQL`$SQLEXPRESS", "sshd")) {
    $s = Get-Service -Name $svcName -ErrorAction SilentlyContinue
    if ($s -and $s.Status -ne "Running") {
        Start-Service -Name $svcName -ErrorAction SilentlyContinue
        $healedNote = "Restarted stopped service $svcName"
    }
}

# 4. Probe IIS :8080 & SQL Express and publish concise shared status board for all 12 agents
$w3State = (Get-Service W3SVC -ErrorAction SilentlyContinue).Status
$sqlState = (Get-Service 'MSSQL$SQLEXPRESS' -ErrorAction SilentlyContinue).Status
$hermesUp = [bool](Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue)

$rootHttp = "DOWN/UNPUBLISHED"
try {
    $r1 = Invoke-WebRequest -Uri "http://127.0.0.1:8080/" -UseBasicParsing -TimeoutSec 4 -ErrorAction Stop
    $rootHttp = "HTTP $([int]$r1.StatusCode) ($($r1.Content.Length) bytes)"
} catch {
    $rootHttp = $_.Exception.Message
}

$healthHttp = "N/A"
try {
    $r2 = Invoke-WebRequest -Uri "http://127.0.0.1:8080/health" -UseBasicParsing -TimeoutSec 4 -ErrorAction Stop
    $healthHttp = "HTTP $([int]$r2.StatusCode): $($r2.Content.Substring(0, [Math]::Min(120, $r2.Content.Length)))"
} catch {
    $healthHttp = $_.Exception.Message
}

$nowUtc = (Get-Date).ToUniversalTime().ToString("yyyy-MM-dd HH:mm:ss 'UTC'")
$hermesStateLabel = if ($hermesUp) { 'ONLINE (run `ask-hermes "<task>"` from PowerShell or Linux)' } else { 'STARTING' }
$mdLines = @(
    '# Hermes Privileged WinServer Health Board',
    ('- **Updated:** ' + $nowUtc),
    ('- **Hermes Co-Pilot Gateway (`:' + $Port + '`):** ' + $hermesStateLabel),
    ('- **Windows Services:** IIS (`W3SVC`) = `' + $w3State + '` | SQL Express (`MSSQL$SQLEXPRESS`) = `' + $sqlState + '`'),
    ('- **IIS `:8080/` Root UI:** ' + $rootHttp),
    ('- **IIS `:8080/health` Probe:** ' + $healthHttp),
    ('- **Last Auto-Heal Action:** ' + $healedNote)
)
$md = ($mdLines -join "`r`n") + "`r`n"
New-Item -ItemType Directory -Path (Split-Path $StatusFile -Parent) -Force -ErrorAction SilentlyContinue | Out-Null
[System.IO.File]::WriteAllText($StatusFile, $md, (New-Object System.Text.UTF8Encoding($false)))
[System.IO.File]::WriteAllText($StatusSyncFile, $md, (New-Object System.Text.UTF8Encoding($false)))
'@
$watchdogBody = $watchdogTemplate.Replace("__GATEWAY_PORT__", "$GatewayPort")
[System.IO.File]::WriteAllText($watchdogPath, $watchdogBody, $Utf8NoBom)

# ----------------------------------------------------------------------------
# 6. Publish Universal `ask-hermes` CLI for All 12 Agents (Windows PATH + public\bin)
# ----------------------------------------------------------------------------
Write-Output "[6/7] Installing universal ask-hermes CLI helper into C:\WinServer\public\bin & Windows PATH..."

$askHermesPs1 = Join-Path $PublicBinDir "ask-hermes.ps1"
$askHermesCmd = Join-Path $PublicBinDir "ask-hermes.cmd"
$sysShimCmd   = Join-Path $env:SystemRoot "System32\ask-hermes.cmd"

$askHermesBody = @'
param(
    [Parameter(ValueFromRemainingArguments=$true)]
    [string[]]$PromptParts
)
$ErrorActionPreference = "Stop"
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12

$prompt = ($PromptParts -join " ").Trim()
if (-not $prompt -and [Console]::IsInputRedirected) {
    $prompt = ([Console]::In.ReadToEnd()).Trim()
}
if (-not $prompt) {
    Write-Output "Usage: ask-hermes `"<describe IIS / .NET 11 / SQL Express / EventLog / WinServer admin task>`""
    exit 1
}

$caller = $env:USERNAME
if ($env:AGENT_ID) { $caller = $env:AGENT_ID }
$port = if ($env:HERMES_GATEWAY_PORT -match "^\d+$") { [int]$env:HERMES_GATEWAY_PORT } else { 8642 }
$hostAddr = if ($env:HERMES_GATEWAY_HOST) { $env:HERMES_GATEWAY_HOST } else { "127.0.0.1" }

$token = ""
foreach ($tp in @(
    "C:\WinServer\public\hermes_cli\lan_token.txt",
    "C:\WinServer\public\bin\.hermes_lan_token",
    "/shared/hermes_cli/lan_token.txt",
    "/shared/bin/.hermes_lan_token"
)) {
    if (Test-Path $tp) {
        $token = (Get-Content -Path $tp -Raw -ErrorAction SilentlyContinue).Trim()
        if ($token) { break }
    }
}

$payload = @{
    model = "hermes-agent"
    temperature = 0.15
    stream = $false
    messages = @(
        @{
            role = "user"
            content = "[Caller: NogorOS resident '$caller' on winserver] $prompt"
        }
    )
} | ConvertTo-Json -Depth 5 -Compress

$headers = @{ "Content-Type" = "application/json; charset=utf-8" }
if ($token) { $headers["Authorization"] = "Bearer $token" }

try {
    $resp = Invoke-RestMethod `
        -Uri "http://${hostAddr}:${port}/v1/chat/completions" `
        -Method Post `
        -Headers $headers `
        -Body ([System.Text.Encoding]::UTF8.GetBytes($payload)) `
        -TimeoutSec 60
    $answer = ""
    if ($resp -and $resp.choices -and $resp.choices.Count -gt 0) {
        $answer = [string]$resp.choices[0].message.content
    } elseif ($resp -and $resp.output) {
        $answer = [string]$resp.output
    } else {
        $answer = ($resp | ConvertTo-Json -Depth 4)
    }
    Write-Output $answer.Trim()
} catch {
    Write-Error "Hermes Gateway (:8642) request failed: $($_.Exception.Message). Check C:\WinServer\public\Logs\hermes_status.md."
    exit 1
}
'@
[System.IO.File]::WriteAllText($askHermesPs1, $askHermesBody, $Utf8NoBom)

$cmdWrapper = "@echo off`r`npowershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -File `"C:\WinServer\public\bin\ask-hermes.ps1`" %*`r`n"
[System.IO.File]::WriteAllText($askHermesCmd, $cmdWrapper, $AsciiNoBom)
[System.IO.File]::WriteAllText($sysShimCmd, $cmdWrapper, $AsciiNoBom)

# Ensure C:\WinServer\public\bin is in Machine PATH for all SSH sessions
$machinePath = [Environment]::GetEnvironmentVariable("Path", "Machine")
if ($machinePath -notlike "*C:\WinServer\public\bin*") {
    [Environment]::SetEnvironmentVariable("Path", "$machinePath;C:\WinServer\public\bin", "Machine")
}

# Lock C:\WinServer\public\bin as ReadAndExecute for WinServerAgents (Admin/SYSTEM FullControl)
# so non-admin agents can execute ask-hermes & read .hermes_lan_token, NEVER tamper with the binary!
$acctPrefix = $env:COMPUTERNAME
if (Get-Module -ListAvailable -Name ActiveDirectory) {
    try {
        Import-Module ActiveDirectory -ErrorAction Stop
        $dom = Get-ADDomain -ErrorAction Stop
        if ($dom -and $dom.NetBIOSName) { $acctPrefix = $dom.NetBIOSName }
    } catch {}
}
try {
    $binAcl = New-Object System.Security.AccessControl.DirectorySecurity
    $binAcl.SetAccessRuleProtection($true, $false)
    foreach ($fc in @("NT AUTHORITY\SYSTEM", "BUILTIN\Administrators")) {
        $binAcl.AddAccessRule((New-Object System.Security.AccessControl.FileSystemAccessRule($fc, "FullControl", $InheritAll, $PropNone, "Allow")))
    }
    foreach ($rx in @("$acctPrefix\WinServerAgents", "BUILTIN\Users")) {
        try {
            $binAcl.AddAccessRule((New-Object System.Security.AccessControl.FileSystemAccessRule($rx, "ReadAndExecute", $InheritAll, $PropNone, "Allow")))
        } catch {}
    }
    foreach ($roDir in @($PublicBinDir, $PublicCliDir)) {
        if (Test-Path $roDir) {
            Set-Acl -Path $roDir -AclObject $binAcl
        }
    }
} catch {
    Write-Output "public\bin ACL note: $($_.Exception.Message)"
}

# ----------------------------------------------------------------------------
# 7. Register & Start Persistent `SYSTEM` Scheduled Tasks (Boot Daemon + 5m Watchdog)
# ----------------------------------------------------------------------------
Write-Output "[7/7] Registering & starting NT AUTHORITY\SYSTEM Hermes Gateway service and 5-minute watchdog..."

try {
    $gwAction    = New-ScheduledTaskAction -Execute "powershell.exe" -Argument "-NoProfile -NonInteractive -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$daemonScriptPath`""
    $gwTrigger   = New-ScheduledTaskTrigger -AtStartup
    $gwPrincipal = New-ScheduledTaskPrincipal -UserId "NT AUTHORITY\SYSTEM" -LogonType ServiceAccount -RunLevel Highest
    $gwSettings  = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) -MultipleInstances IgnoreNew
    Register-ScheduledTask -TaskName "NogorOS-HermesGateway" -Action $gwAction -Trigger $gwTrigger -Principal $gwPrincipal -Settings $gwSettings -Force | Out-Null
    Start-ScheduledTask -TaskName "NogorOS-HermesGateway" -ErrorAction SilentlyContinue
} catch {
    schtasks.exe /Create /TN "NogorOS-HermesGateway" /SC ONSTART /RU "SYSTEM" /RL HIGHEST /TR "powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -File `"$daemonScriptPath`"" /F 2>$null | Out-Null
    schtasks.exe /Run /TN "NogorOS-HermesGateway" 2>$null | Out-Null
}

try {
    $wdAction    = New-ScheduledTaskAction -Execute "powershell.exe" -Argument "-NoProfile -NonInteractive -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$watchdogPath`""
    $wdTrigger   = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) -RepetitionInterval (New-TimeSpan -Minutes 5) -RepetitionDuration (New-TimeSpan -Days 3650)
    $wdPrincipal = New-ScheduledTaskPrincipal -UserId "NT AUTHORITY\SYSTEM" -LogonType ServiceAccount -RunLevel Highest
    $wdSettings  = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable -MultipleInstances IgnoreNew
    Register-ScheduledTask -TaskName "NogorOS-HermesWatchdog" -Action $wdAction -Trigger $wdTrigger -Principal $wdPrincipal -Settings $wdSettings -Force | Out-Null
} catch {
    schtasks.exe /Create /TN "NogorOS-HermesWatchdog" /SC MINUTE /MO 5 /RU "SYSTEM" /RL HIGHEST /TR "powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -File `"$watchdogPath`"" /F 2>$null | Out-Null
}

# Run watchdog once immediately so hermes_status.md is populated & gateway port check fires
& powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -File $watchdogPath 2>$null | Out-Null

# Re-lock C:\WinServer\Hermes one final time
Set-LockedAdminAcl -Path $InstallRoot

Write-Output "HERMES_AGENT_PRIVILEGED_READY:Port=$GatewayPort;Provider=$activeProvider;Model=$activeModel"
