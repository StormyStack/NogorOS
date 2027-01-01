# ============================================================================
# NogorOS — Full Active Directory Isolation & Shared C:\WinServer\public Setup
# Idempotent script for Windows Server 2025 Datacenter Desktop Experience (AD DS Domain Controller)
#
# Enforces:
#   1. Diya and Masfi are Administrators + WinServerAgents; the other 10 agents
#      remain isolated standard users. All WinServerAgents may use RDP when needed.
#   2. Domain Controller logon rights (including SeRemoteInteractiveLogonRight)
#      granted to WinServerAgents SID so SSH and optional RDP work across GPO refreshes.
#   3. Per-agent OpenSSH keys in C:\ProgramData\ssh\agent_keys\<agent>.pub (ASCII,
#      no BOM) with sshd.exe -t syntax validation + automatic rollback on failure.
#   4. Strict NTFS isolation:
#        - C:\WinServer\Agents\<agent_id> : private to <agent_id> ONLY
#        - C:\WinServer\Agents            : Traverse-only (cannot list peers)
#        - C:\WinServer\Backups, AD, Logs, Scripts, IIS, SQL, C:\Users\nogoros-admin, C:\OEM : Admin ONLY
#        - C:\WinServer\public            : THE single shared folder everyone can read/write
#        - \\winserver\public             : SMB share for WinServerAgents
#   5. Least-privilege SQL Express (dbcreator only, NO sysadmin) & TCP 5000-5099 firewall rule.
# ============================================================================
$ErrorActionPreference = "Continue"

$BaseAgents = @("rifat","durjoy","rafi","sourav","masfi","shuvo","riya","prodipti","diya","prity","borsha","jannat")
$AdminAgents = @("diya","masfi")
$AgentPasswords = @{}
if ($env:NOGOROS_AGENT_CREDENTIALS_JSON) {
    try {
        $credentialPayload = $env:NOGOROS_AGENT_CREDENTIALS_JSON | ConvertFrom-Json -ErrorAction Stop
        foreach ($entry in $credentialPayload.PSObject.Properties) {
            $credentialId = $entry.Name.ToLower()
            if ($credentialId -match '^[a-z0-9_]+$' -and [string]$entry.Value) {
                $AgentPasswords[$credentialId] = [string]$entry.Value
            }
        }
    } catch {
        throw "The control plane supplied invalid agent credential data."
    }
}
$AgentList = [System.Collections.Generic.List[string]]::new()
foreach ($a in $BaseAgents) { [void]$AgentList.Add($a) }
if ($env:NOGOROS_EXTRA_AGENT) {
    $cleanExtra = ($env:NOGOROS_EXTRA_AGENT -replace '[^a-zA-Z0-9_]', '').ToLower()
    if ($cleanExtra -and -not $AgentList.Contains($cleanExtra)) {
        [void]$AgentList.Add($cleanExtra)
    }
}

function New-RandomStrongPassword {
    $upper = "ABCDEFGHJKLMNPQRSTUVWXYZ"
    $lower = "abcdefghijkmnopqrstuvwxyz"
    $digits = "23456789"
    $syms = "!@#$%^&*"
    $all = $upper + $lower + $digits + $syms
    $rng = [System.Security.Cryptography.RandomNumberGenerator]::Create()
    $bytes = New-Object byte[] 24
    $rng.GetBytes($bytes)
    $chars = @(
        $upper[$bytes[0] % $upper.Length],
        $lower[$bytes[1] % $lower.Length],
        $digits[$bytes[2] % $digits.Length],
        $syms[$bytes[3] % $syms.Length]
    )
    for ($i = 4; $i -lt 20; $i++) {
        $chars += $all[$bytes[$i] % $all.Length]
    }
    return (-join $chars)
}

function Set-StrictDirectoryAcl {
    param(
        [Parameter(Mandatory=$true)][string]$Path,
        [Parameter(Mandatory=$true)][array]$AccessRules
    )
    if (-not (Test-Path $Path)) {
        New-Item -ItemType Directory -Path $Path -Force | Out-Null
    }
    try {
        $acl = New-Object System.Security.AccessControl.DirectorySecurity
        $acl.SetAccessRuleProtection($true, $false)
        foreach ($r in $AccessRules) {
            $rule = New-Object System.Security.AccessControl.FileSystemAccessRule(
                $r.Identity, $r.Rights, $r.Inherit, $r.Propagate, "Allow"
            )
            $acl.AddAccessRule($rule)
        }
        Set-Acl -Path $Path -AclObject $acl
    } catch {
        Write-Output "ACL note on ${Path}: $($_.Exception.Message)"
    }
}

function Get-AgentCredentialFingerprint([string]$PlainText) {
    $sha256 = [System.Security.Cryptography.SHA256]::Create()
    try {
        $digest = $sha256.ComputeHash([System.Text.Encoding]::UTF8.GetBytes($PlainText))
        return [BitConverter]::ToString($digest).Replace("-", "").ToLowerInvariant()
    } finally {
        $sha256.Dispose()
    }
}

function Test-AgentCredentialFingerprint([string]$AgentId, [string]$PlainText) {
    $path = "C:\WinServer\AD\agent-credential-fingerprints\$AgentId.sha256"
    if (-not (Test-Path -LiteralPath $path)) { return $false }
    return ((Get-Content -LiteralPath $path -Raw).Trim() -ceq (Get-AgentCredentialFingerprint $PlainText))
}

function Save-AgentCredentialFingerprint([string]$AgentId, [string]$PlainText) {
    $directory = "C:\WinServer\AD\agent-credential-fingerprints"
    Set-StrictDirectoryAcl -Path $directory -AccessRules @(
        @{ Identity = "NT AUTHORITY\SYSTEM"; Rights = "FullControl"; Inherit = $InheritAll; Propagate = $PropNone },
        @{ Identity = "BUILTIN\Administrators"; Rights = "FullControl"; Inherit = $InheritAll; Propagate = $PropNone }
    )
    $path = Join-Path $directory "$AgentId.sha256"
    [System.IO.File]::WriteAllText(
        $path,
        (Get-AgentCredentialFingerprint $PlainText),
        (New-Object System.Text.ASCIIEncoding)
    )
    icacls $path /inheritance:r /grant "NT AUTHORITY\SYSTEM:F" /grant "BUILTIN\Administrators:F" | Out-Null
}

$InheritAll = [System.Security.AccessControl.InheritanceFlags]"ContainerInherit, ObjectInherit"
$InheritNone = [System.Security.AccessControl.InheritanceFlags]::None
$PropNone = [System.Security.AccessControl.PropagationFlags]::None

# ----------------------------------------------------------------------------
# 1. Detect Active Directory DS & Harden WinServerAgents Group / Accounts
# ----------------------------------------------------------------------------
$isAdDc = $false
$domainNetBios = $env:COMPUTERNAME
$domainDNS = ""
$domainDN = ""
$groupSid = ""
$acctPrefix = $env:COMPUTERNAME

if (Get-Module -ListAvailable -Name ActiveDirectory) {
    try {
        Import-Module ActiveDirectory -ErrorAction Stop
        $dom = Get-ADDomain -ErrorAction Stop
        if ($dom) {
            $isAdDc = $true
            $domainNetBios = $dom.NetBIOSName
            $domainDNS = $dom.DNSRoot
            $domainDN = $dom.DistinguishedName
            $acctPrefix = $domainNetBios
            Write-Output "[1/6] Active Directory domain detected: $domainNetBios ($domainDNS)"
        }
    } catch {
        Write-Output "[1/6] AD module present but domain query failed; using local account fallback."
    }
}
if (($env:NOGOROS_REQUIRE_AD -eq "true") -and (-not $isAdDc)) {
    throw "Active Directory is not ready; refusing local-account fallback."
}

$PrivilegedGroups = @(
    "Administrators",
    "Domain Admins",
    "Enterprise Admins",
    "Schema Admins",
    "Account Operators",
    "Server Operators",
    "Backup Operators",
    "Print Operators",
    "DnsAdmins",
    "Group Policy Creator Owners"
)

if ($isAdDc) {
    $agentsOu = "OU=Agents,$domainDN"
    if (-not (Get-ADOrganizationalUnit -Filter "Name -eq 'Agents'" -SearchBase $domainDN -ErrorAction SilentlyContinue)) {
        New-ADOrganizationalUnit -Name "Agents" -Path $domainDN -ProtectedFromAccidentalDeletion $false -ErrorAction SilentlyContinue | Out-Null
    }
    if (-not (Get-ADGroup -Filter "Name -eq 'WinServerAgents'" -ErrorAction SilentlyContinue)) {
        New-ADGroup -Name "WinServerAgents" -SamAccountName "WinServerAgents" -GroupCategory Security -GroupScope Global -Path $agentsOu -ErrorAction SilentlyContinue | Out-Null
    }
    $grpObj = Get-ADGroup -Identity "WinServerAgents" -ErrorAction SilentlyContinue
    if ($grpObj) { $groupSid = $grpObj.SID.Value }
    if ($grpObj) {
        $rdpGroup = Get-ADGroup -Identity "Remote Desktop Users" -ErrorAction Stop
        $rdpMembers = @(Get-ADGroupMember -Identity $rdpGroup -ErrorAction Stop)
        if (-not ($rdpMembers | Where-Object { $_.SID.Value -eq $grpObj.SID.Value })) {
            Add-ADGroupMember -Identity $rdpGroup -Members $grpObj -ErrorAction Stop
        }
        Write-Output "  Granted optional RDP logon to WinServerAgents."
    }

    foreach ($ag in $AgentList) {
        $u = Get-ADUser -Filter "SamAccountName -eq '$ag'" -ErrorAction SilentlyContinue
        $agentPassword = if ($AgentPasswords.ContainsKey($ag)) {
            $AgentPasswords[$ag]
        } else {
            ""
        }
        if (-not $u) {
            if (-not $agentPassword) { $agentPassword = New-RandomStrongPassword }
            $pw = ConvertTo-SecureString $agentPassword -AsPlainText -Force
            New-ADUser `
                -Name $ag `
                -SamAccountName $ag `
                -UserPrincipalName "$ag@$domainDNS" `
                -AccountPassword $pw `
                -Enabled $true `
                -PasswordNeverExpires $true `
                -CannotChangePassword $false `
                -Path $agentsOu `
                -ErrorAction Stop | Out-Null
            if ($agentPassword) { Save-AgentCredentialFingerprint -AgentId $ag -PlainText $agentPassword }
            Write-Output "  Created isolated AD user: $domainNetBios\$ag"
        } else {
            if (-not $u.Enabled) {
                Enable-ADAccount -Identity $ag -ErrorAction SilentlyContinue
            }
            if ($agentPassword -and -not (Test-AgentCredentialFingerprint -AgentId $ag -PlainText $agentPassword)) {
                $pw = ConvertTo-SecureString $agentPassword -AsPlainText -Force
                Set-ADAccountPassword -Identity $ag -Reset -NewPassword $pw -ErrorAction Stop
                Save-AgentCredentialFingerprint -AgentId $ag -PlainText $agentPassword
            }
        }
        Add-ADGroupMember -Identity "WinServerAgents" -Members $ag -ErrorAction SilentlyContinue
        if ($AdminAgents -contains $ag) {
            Add-ADGroupMember -Identity "Administrators" -Members $ag -ErrorAction SilentlyContinue
            Write-Output "  Granted WinServer Administrators access to: $domainNetBios\$ag"
            foreach ($pg in $PrivilegedGroups) {
                if ($pg -eq "Administrators") { continue }
                Remove-ADGroupMember -Identity $pg -Members $ag -Confirm:$false -ErrorAction SilentlyContinue
                Remove-LocalGroupMember -Group $pg -Member "$domainNetBios\$ag" -ErrorAction SilentlyContinue
            }
        } else {
            foreach ($pg in $PrivilegedGroups) {
                Remove-ADGroupMember -Identity $pg -Members $ag -Confirm:$false -ErrorAction SilentlyContinue
                Remove-LocalGroupMember -Group $pg -Member "$domainNetBios\$ag" -ErrorAction SilentlyContinue
            }
        }
    }
} else {
    Write-Output "[1/6] Non-AD mode: configuring local WinServerAgents group..."
    if (-not (Get-LocalGroup -Name "WinServerAgents" -ErrorAction SilentlyContinue)) {
        New-LocalGroup -Name "WinServerAgents" -Description "Isolated NogorOS AI Agents" -ErrorAction SilentlyContinue | Out-Null
    }
    $lgrp = Get-LocalGroup -Name "WinServerAgents" -ErrorAction SilentlyContinue
    if ($lgrp) { $groupSid = $lgrp.SID.Value }
    if ($lgrp) {
        $rdpMembers = @(Get-LocalGroupMember -Group "Remote Desktop Users" -ErrorAction Stop)
        if (-not ($rdpMembers | Where-Object { $_.SID -eq $lgrp.SID })) {
            Add-LocalGroupMember -Group "Remote Desktop Users" -Member $lgrp -ErrorAction Stop
        }
        Write-Output "  Granted optional RDP logon to WinServerAgents."
    }
    foreach ($ag in $AgentList) {
        $agentPassword = if ($AgentPasswords.ContainsKey($ag)) {
            $AgentPasswords[$ag]
        } else {
            ""
        }
        if (-not (Get-LocalUser -Name $ag -ErrorAction SilentlyContinue)) {
            if (-not $agentPassword) { $agentPassword = New-RandomStrongPassword }
            $pw = ConvertTo-SecureString $agentPassword -AsPlainText -Force
            New-LocalUser -Name $ag -Password $pw -PasswordNeverExpires -ErrorAction Stop | Out-Null
            if ($AgentPasswords.ContainsKey($ag)) {
                Save-AgentCredentialFingerprint -AgentId $ag -PlainText $agentPassword
            }
        } elseif ($agentPassword -and -not (Test-AgentCredentialFingerprint -AgentId $ag -PlainText $agentPassword)) {
            $pw = ConvertTo-SecureString $agentPassword -AsPlainText -Force
            Set-LocalUser -Name $ag -Password $pw -ErrorAction Stop
            Save-AgentCredentialFingerprint -AgentId $ag -PlainText $agentPassword
        }
        Add-LocalGroupMember -Group "WinServerAgents" -Member $ag -ErrorAction SilentlyContinue
        if ($AdminAgents -contains $ag) {
            Add-LocalGroupMember -Group "Administrators" -Member $ag -ErrorAction SilentlyContinue
            Write-Output "  Granted local WinServer Administrators access to: $ag"
        } else {
            Remove-LocalGroupMember -Group "Administrators" -Member $ag -ErrorAction SilentlyContinue
        }
    }
}

# ----------------------------------------------------------------------------
# 2. Grant Logon Rights on DC to WinServerAgents SID (No Admin Rights Needed)
# ----------------------------------------------------------------------------
Write-Output "[2/6] Granting SSH and optional RDP logon rights to WinServerAgents ($groupSid)..."
function Add-SidToPrivilegeLines {
    param([string]$Content, [string]$SidToken)
    $rights = @(
        "SeInteractiveLogonRight",
        "SeNetworkLogonRight",
        "SeBatchLogonRight",
        "SeRemoteInteractiveLogonRight"
    )
    $lines = $Content -split "`r?`n"
    $out = [System.Collections.Generic.List[string]]::new()
    $seen = @{}
    foreach ($line in $lines) {
        $updated = $line
        foreach ($r in $rights) {
            if ($line -match "^\s*$r\s*=\s*(.*)$") {
                $seen[$r] = $true
                $vals = $Matches[1].Trim()
                if ($vals -notmatch [regex]::Escape($SidToken)) {
                    $updated = if ($vals) { "$r = $vals,$SidToken" } else { "$r = $SidToken" }
                }
            }
        }
        [void]$out.Add($updated)
    }
    # Ensure missing rights are inserted under [Privilege Rights]
    $missing = @($rights | Where-Object { -not $seen.ContainsKey($_) })
    if ($missing.Count -gt 0) {
        $final = [System.Collections.Generic.List[string]]::new()
        $inserted = $false
        foreach ($l in $out) {
            [void]$final.Add($l)
            if (-not $inserted -and $l -match "^\s*\[Privilege Rights\]\s*$") {
                foreach ($m in $missing) { [void]$final.Add("$m = *S-1-5-32-544,$SidToken") }
                $inserted = $true
            }
        }
        if (-not $inserted) {
            [void]$final.Add("[Privilege Rights]")
            foreach ($m in $missing) { [void]$final.Add("$m = *S-1-5-32-544,$SidToken") }
        }
        return ($final -join "`r`n")
    }
    return ($out -join "`r`n")
}

if ($groupSid) {
    $sidToken = "*$groupSid"
    $tmpInf = "C:\Windows\Temp\nogoros_sec_export.inf"
    $tmpSdb = "C:\Windows\Temp\nogoros_sec.sdb"
    try {
        secedit /export /cfg $tmpInf /areas USER_RIGHTS | Out-Null
        if (Test-Path $tmpInf) {
            $rawSec = Get-Content -Path $tmpInf -Raw
            $newSec = Add-SidToPrivilegeLines -Content $rawSec -SidToken $sidToken
            [System.IO.File]::WriteAllText($tmpInf, $newSec, [System.Text.Encoding]::Unicode)
            secedit /configure /db $tmpSdb /cfg $tmpInf /areas USER_RIGHTS | Out-Null
        }
    } catch {
        Write-Output "secedit note: $($_.Exception.Message)"
    } finally {
        Remove-Item -Path $tmpInf, $tmpSdb, "$tmpSdb.jfm" -Force -ErrorAction SilentlyContinue
    }

    if ($isAdDc -and $domainDNS) {
        $dcGpoInf = Join-Path $env:SystemRoot "SYSVOL\sysvol\$domainDNS\Policies\{6AC1786C-016F-11D2-945F-00C04fB984F9}\Machine\Microsoft\Windows NT\SecEdit\GptTmpl.inf"
        if (Test-Path $dcGpoInf) {
            try {
                if (-not (Test-Path "$dcGpoInf.bak")) {
                    Copy-Item -Path $dcGpoInf -Destination "$dcGpoInf.bak" -Force
                }
                $rawBytes = [System.IO.File]::ReadAllBytes($dcGpoInf)
                $isUtf16Le = ($rawBytes.Length -ge 2 -and $rawBytes[0] -eq 0xFF -and $rawBytes[1] -eq 0xFE)
                $enc = if ($isUtf16Le) { [System.Text.Encoding]::Unicode } else { [System.Text.Encoding]::ASCII }
                $gpoText = $enc.GetString($rawBytes).TrimStart([char]0xFEFF)
                $gpoUpdated = Add-SidToPrivilegeLines -Content $gpoText -SidToken $sidToken
                [System.IO.File]::WriteAllText($dcGpoInf, $gpoUpdated, $enc)
                gpupdate /target:computer /force | Out-Null
            } catch {
                Write-Output "DC GPO update note: $($_.Exception.Message)"
            }
        }
    }
}

# ----------------------------------------------------------------------------
# 3. Per-Agent OpenSSH Authorized Keys (ASCII / No BOM) + sshd -t Validation
# ----------------------------------------------------------------------------
Write-Output "[3/6] Configuring per-agent isolated OpenSSH keys and validating sshd_config..."
$sshDir = "C:\ProgramData\ssh"
$agentKeysDir = Join-Path $sshDir "agent_keys"
$pubKey = ""
foreach ($kp in @(
    (Join-Path $sshDir "administrators_authorized_keys"),
    "C:\OEM\win2025_key.pub"
)) {
    if (Test-Path $kp) {
        $cand = (Get-Content -Path $kp -Raw -ErrorAction SilentlyContinue)
        if ($cand -and $cand.Trim()) {
            $pubKey = $cand.Trim()
            break
        }
    }
}

if ($pubKey) {
    $domKeysDir = Join-Path $agentKeysDir ($acctPrefix.ToLower())
    foreach ($kd in @($agentKeysDir, $domKeysDir)) {
        Set-StrictDirectoryAcl -Path $kd -AccessRules @(
            @{ Identity = "NT AUTHORITY\SYSTEM"; Rights = "FullControl"; Inherit = $InheritAll; Propagate = $PropNone },
            @{ Identity = "BUILTIN\Administrators"; Rights = "FullControl"; Inherit = $InheritAll; Propagate = $PropNone }
        )
    }
    $asciiNoBom = New-Object System.Text.ASCIIEncoding
    foreach ($ag in $AgentList) {
        foreach ($keyFile in @(
            (Join-Path $agentKeysDir "$ag.pub"),
            (Join-Path $domKeysDir "$ag.pub")
        )) {
            [System.IO.File]::WriteAllText($keyFile, ($pubKey + "`n"), $asciiNoBom)
            icacls $keyFile /inheritance:r /grant "NT AUTHORITY\SYSTEM:F" /grant "BUILTIN\Administrators:F" | Out-Null
        }
    }
}


$sshdCfg = Join-Path $sshDir "sshd_config"
$sshdBak = Join-Path $sshDir "sshd_config.bak"
if (Test-Path $sshdCfg) {
    Copy-Item -Path $sshdCfg -Destination $sshdBak -Force
    $cfgLines = (Get-Content -Path $sshdCfg -Raw).TrimStart([char]0xFEFF) -split "`r?`n"
    $globalPart = [System.Collections.Generic.List[string]]::new()
    $matchPart = [System.Collections.Generic.List[string]]::new()
    $inMatch = $false
    foreach ($line in $cfgLines) {
        if (-not $inMatch -and $line -match "^\s*Match\s+") {
            $inMatch = $true
        }
        if ($inMatch) {
            [void]$matchPart.Add($line)
        } else {
            if ($line -match "^\s*#?\s*(AuthorizedKeysFile|PubkeyAuthentication|PasswordAuthentication)\b") {
                continue
            }
            if ($line -match "^\s*AllowGroups\s+(.+)$") {
                $grpVals = $Matches[1].Trim()
                $domGrp = "$($acctPrefix.ToLower())\winserveragents"
                if ($grpVals -notmatch "(?i)winserveragents") {
                    $line = "AllowGroups $grpVals winserveragents $domGrp"
                }
            }
            [void]$globalPart.Add($line)
        }
    }
    [void]$globalPart.Add("PubkeyAuthentication yes")
    [void]$globalPart.Add("PasswordAuthentication yes")
    [void]$globalPart.Add("AuthorizedKeysFile __PROGRAMDATA__/ssh/agent_keys/%u.pub .ssh/authorized_keys")
    if ($matchPart.Count -eq 0) {
        [void]$matchPart.Add("Match Group administrators")
        [void]$matchPart.Add("       AuthorizedKeysFile __PROGRAMDATA__/ssh/administrators_authorized_keys")
    }
    $mergedCfg = (($globalPart + $matchPart) -join "`n") + "`n"
    [System.IO.File]::WriteAllText($sshdCfg, $mergedCfg, (New-Object System.Text.ASCIIEncoding))

    $sshdExe = Join-Path $env:SystemRoot "System32\OpenSSH\sshd.exe"
    if (-not (Test-Path $sshdExe)) {
        $cmdObj = Get-Command sshd -ErrorAction SilentlyContinue
        if ($cmdObj) { $sshdExe = $cmdObj.Source }
    }
    if ($sshdExe -and (Test-Path $sshdExe)) {
        $testOut = & $sshdExe -t 2>&1
        if ($LASTEXITCODE -ne 0) {
            Write-Error "sshd -t failed ($testOut); rolling back sshd_config!"
            Copy-Item -Path $sshdBak -Destination $sshdCfg -Force
            exit 1
        }
    }
    if (Get-Service sshd -ErrorAction SilentlyContinue) {
        Restart-Service sshd -Force
    }
}

# ----------------------------------------------------------------------------
# 4. Strict NTFS Isolation + Single Shared Folder C:\WinServer\public (SMB \\winserver\public)
# ----------------------------------------------------------------------------
Write-Output "[4/6] Applying strict NTFS isolation and configuring C:\WinServer\public..."
$baseDirs = @(
    "C:\WinServer",
    "C:\WinServer\Agents",
    "C:\WinServer\public",
    "C:\WinServer\public\Apps",
    "C:\WinServer\public\Logs",
    "C:\WinServer\public\bin",
    "C:\WinServer\Guardian",
    "C:\WinServer\Backups",
    "C:\WinServer\AD",
    "C:\WinServer\Logs"
)
foreach ($d in $baseDirs) {
    if (-not (Test-Path $d)) { New-Item -ItemType Directory -Path $d -Force | Out-Null }
}

# Migrate legacy C:\WinServer\Shared into C:\WinServer\public so only ONE shared folder exists
if (Test-Path "C:\WinServer\Shared") {
    Copy-Item -Path "C:\WinServer\Shared\*" -Destination "C:\WinServer\public" -Recurse -Force -ErrorAction SilentlyContinue
    Remove-Item -Path "C:\WinServer\Shared" -Recurse -Force -ErrorAction SilentlyContinue
}

$adminOnlyRules = @(
    @{ Identity = "NT AUTHORITY\SYSTEM"; Rights = "FullControl"; Inherit = $InheritAll; Propagate = $PropNone },
    @{ Identity = "BUILTIN\Administrators"; Rights = "FullControl"; Inherit = $InheritAll; Propagate = $PropNone }
)

# Root C:\WinServer: WinServerAgents can traverse/enter allowed subfolders ONLY (ThisFolderOnly)
Set-StrictDirectoryAcl -Path "C:\WinServer" -AccessRules @(
    @{ Identity = "NT AUTHORITY\SYSTEM"; Rights = "FullControl"; Inherit = $InheritAll; Propagate = $PropNone },
    @{ Identity = "BUILTIN\Administrators"; Rights = "FullControl"; Inherit = $InheritAll; Propagate = $PropNone },
    @{ Identity = "$acctPrefix\WinServerAgents"; Rights = "ReadAndExecute"; Inherit = $InheritNone; Propagate = $PropNone }
)

# Admin-only subdirectories & host paths
foreach ($locked in @(
    "C:\WinServer\Backups",
    "C:\WinServer\AD",
    "C:\WinServer\Evidence",
    "C:\WinServer\Scripts",
    "C:\WinServer\IIS",
    "C:\WinServer\SQL",
    "C:\WinServer\Logs",
    "C:\WinServer\Apps",
    "C:\WinServer\Guardian",
    "C:\Users\nogoros-admin",
    "C:\OEM"
)) {
    if (Test-Path $locked) {
        Set-StrictDirectoryAcl -Path $locked -AccessRules $adminOnlyRules
    }
}

# C:\WinServer\Agents parent: Traverse + Synchronize ONLY (agents CANNOT list sibling folders)
$traverseRights = [System.Security.AccessControl.FileSystemRights]"Traverse, Synchronize"
Set-StrictDirectoryAcl -Path "C:\WinServer\Agents" -AccessRules @(
    @{ Identity = "NT AUTHORITY\SYSTEM"; Rights = "FullControl"; Inherit = $InheritAll; Propagate = $PropNone },
    @{ Identity = "BUILTIN\Administrators"; Rights = "FullControl"; Inherit = $InheritAll; Propagate = $PropNone },
    @{ Identity = "$acctPrefix\WinServerAgents"; Rights = $traverseRights; Inherit = $InheritNone; Propagate = $PropNone }
)

# Per-agent strictly isolated private workspace + strip broad read ACEs from any existing C:\Users\<ag>* profile
foreach ($ag in $AgentList) {
    $agDir = Join-Path "C:\WinServer\Agents" $ag
    Set-StrictDirectoryAcl -Path $agDir -AccessRules @(
        @{ Identity = "NT AUTHORITY\SYSTEM"; Rights = "FullControl"; Inherit = $InheritAll; Propagate = $PropNone },
        @{ Identity = "BUILTIN\Administrators"; Rights = "FullControl"; Inherit = $InheritAll; Propagate = $PropNone },
        @{ Identity = "$acctPrefix\$ag"; Rights = "Modify"; Inherit = $InheritAll; Propagate = $PropNone }
    )
    Get-ChildItem -Path "C:\Users" -Directory -Filter "$ag*" -ErrorAction SilentlyContinue | ForEach-Object {
        try {
            $uAcl = Get-Acl -Path $_.FullName
            $uAcl.SetAccessRuleProtection($true, $true)
            foreach ($bad in @("BUILTIN\Users", "Everyone", "NT AUTHORITY\Authenticated Users")) {
                $uAcl.Access | Where-Object { $_.IdentityReference.Value -eq $bad } | ForEach-Object {
                    [void]$uAcl.RemoveAccessRule($_)
                }
            }
            Set-Acl -Path $_.FullName -AclObject $uAcl
        } catch {}
    }
}

# THE single shared folder: C:\WinServer\public (Modify for all WinServerAgents + IIS_IUSRS)
Set-StrictDirectoryAcl -Path "C:\WinServer\public" -AccessRules @(
    @{ Identity = "NT AUTHORITY\SYSTEM"; Rights = "FullControl"; Inherit = $InheritAll; Propagate = $PropNone },
    @{ Identity = "BUILTIN\Administrators"; Rights = "FullControl"; Inherit = $InheritAll; Propagate = $PropNone },
    @{ Identity = "BUILTIN\IIS_IUSRS"; Rights = "Modify"; Inherit = $InheritAll; Propagate = $PropNone },
    @{ Identity = "$acctPrefix\WinServerAgents"; Rights = "Modify"; Inherit = $InheritAll; Propagate = $PropNone }
)

# Keep C:\WinServer\public\bin & guardian_cli ReadAndExecute-only for WinServerAgents so ask-guardian CLI/token cannot be tampered with
foreach ($roPub in @("C:\WinServer\public\bin", "C:\WinServer\public\guardian_cli")) {
    if (Test-Path $roPub) {
        Set-StrictDirectoryAcl -Path $roPub -AccessRules @(
            @{ Identity = "NT AUTHORITY\SYSTEM"; Rights = "FullControl"; Inherit = $InheritAll; Propagate = $PropNone },
            @{ Identity = "BUILTIN\Administrators"; Rights = "FullControl"; Inherit = $InheritAll; Propagate = $PropNone },
            @{ Identity = "$acctPrefix\WinServerAgents"; Rights = "ReadAndExecute"; Inherit = $InheritAll; Propagate = $PropNone }
        )
    }
}

# Install a generic .NET pre-commit build gate in C:\WinServer\public\Apps\.git
$appsGitDir = "C:\WinServer\public\Apps\.git"
if (Test-Path $appsGitDir) {
    $hooksDir = Join-Path $appsGitDir "hooks"
    New-Item -ItemType Directory -Path $hooksDir -Force -ErrorAction SilentlyContinue | Out-Null
    $preCommitPath = Join-Path $hooksDir "pre-commit"
    $preCommitBody = "#!/bin/sh`nif ls C:/WinServer/public/Apps/project/*.csproj >/dev/null 2>&1; then`n  dotnet build C:/WinServer/public/Apps/project --nologo -v q || exit 1`nfi`nexit 0`n"
    $asciiNoBomHook = New-Object System.Text.ASCIIEncoding
    [System.IO.File]::WriteAllText($preCommitPath, $preCommitBody, $asciiNoBomHook)
    $postCommitPath = Join-Path $hooksDir "post-commit"
    $postCommitBody = "#!/bin/sh`ngit rev-parse HEAD > C:/WinServer/public/Logs/.ci_trigger 2>/dev/null || true`nexit 0`n"
    [System.IO.File]::WriteAllText($postCommitPath, $postCommitBody, $asciiNoBomHook)
    icacls $appsGitDir /reset /T /Q | Out-Null
}

# SMB Network Share \\winserver\public
if (Get-Command Get-SmbShare -ErrorAction SilentlyContinue) {
    $existingShare = Get-SmbShare -Name "public" -ErrorAction SilentlyContinue
    if (-not $existingShare) {
        New-SmbShare -Name "public" -Path "C:\WinServer\public" `
            -Description "NogorOS Shared Public Folder (All AD Agents)" `
            -FullAccess "BUILTIN\Administrators" `
            -ChangeAccess "$acctPrefix\WinServerAgents" `
            -ErrorAction SilentlyContinue | Out-Null
    } else {
        Grant-SmbShareAccess -Name "public" -AccountName "BUILTIN\Administrators" -AccessRight Full -Force -ErrorAction SilentlyContinue | Out-Null
        Grant-SmbShareAccess -Name "public" -AccountName "$acctPrefix\WinServerAgents" -AccessRight Change -Force -ErrorAction SilentlyContinue | Out-Null
    }
    Revoke-SmbShareAccess -Name "public" -AccountName "Everyone" -Force -ErrorAction SilentlyContinue | Out-Null
}

# ----------------------------------------------------------------------------
# 5. Least-Privilege SQL Express (WinServerAgents + IIS AppPools -> dbcreator & db_owner on user DBs, NO sysadmin)
# ----------------------------------------------------------------------------
Write-Output "[5/6] Configuring SQL Express permissions (WinServerAgents + IIS AppPools) & project ports 5000-5099..."
try {
    $sqlLogins = [System.Collections.Generic.List[string]]::new()
    [void]$sqlLogins.Add("$acctPrefix\WinServerAgents")

    $appPoolNames = [System.Collections.Generic.HashSet[string]]::new([System.StringComparer]::OrdinalIgnoreCase)
    foreach ($defaultPool in @("Project", "ProjectPool", "DefaultAppPool")) {
        [void]$appPoolNames.Add($defaultPool)
    }
    $appcmdExe = Join-Path $env:SystemRoot "System32\inetsrv\appcmd.exe"
    if (Test-Path $appcmdExe) {
        $detectedPools = & $appcmdExe list apppool /text:name 2>$null
        foreach ($p in $detectedPools) {
            $pn = ($p -as [string]).Trim()
            if ($pn) { [void]$appPoolNames.Add($pn) }
        }
    }
    foreach ($pn in $appPoolNames) {
        [void]$sqlLogins.Add("IIS AppPool\$pn")
    }

    $conn = New-Object System.Data.SqlClient.SqlConnection("Server=.\SQLEXPRESS;Database=master;Integrated Security=True;Encrypt=False;TrustServerCertificate=True;Connection Timeout=10;")
    $conn.Open()

    # Harden xp_cmdshell off & cap SQL Server Express buffer pool to 1024 MB (1 GB) for 6 GB WinServer RAM profile
    try {
        $cmdCfg = $conn.CreateCommand()
        $cmdCfg.CommandText = "EXEC sp_configure 'show advanced options', 1; RECONFIGURE; EXEC sp_configure 'xp_cmdshell', 0; RECONFIGURE; EXEC sp_configure 'max server memory (MB)', 1024; RECONFIGURE;"
        [void]$cmdCfg.ExecuteNonQuery()
    } catch {}

    # Provision Windows logins with dbcreator (and strip sysadmin) for project databases
    $activeSqlLogins = [System.Collections.Generic.List[string]]::new()
    foreach ($lg in $sqlLogins) {
        try {
            $escLg = $lg.Replace("'", "''")
            $brLg = $lg.Replace("]", "]]")
            $cmdLg = $conn.CreateCommand()
            $cmdLg.CommandText = @"
IF NOT EXISTS (SELECT 1 FROM sys.server_principals WHERE name = N'$escLg')
BEGIN
    CREATE LOGIN [$brLg] FROM WINDOWS;
END
ALTER SERVER ROLE [dbcreator] ADD MEMBER [$brLg];
IF IS_SRVROLEMEMBER('sysadmin', '$escLg') = 1
BEGIN
    ALTER SERVER ROLE [sysadmin] DROP MEMBER [$brLg];
END
"@
            [void]$cmdLg.ExecuteNonQuery()
            [void]$activeSqlLogins.Add($lg)
        } catch {}
    }

    # Grant db_owner inside [model] (template for all future DBs) AND all existing online user DBs
    # so a DB created by one agent is immediately usable by all 11 peers and by IIS (:8080)
    $targetDbs = [System.Collections.Generic.List[string]]::new()
    [void]$targetDbs.Add("model")
    $cmdDbs = $conn.CreateCommand()
    $cmdDbs.CommandText = "SELECT name FROM sys.databases WHERE database_id > 4 AND state_desc = 'ONLINE';"
    $rdr = $cmdDbs.ExecuteReader()
    while ($rdr.Read()) {
        $dn = ([string]$rdr.GetValue(0)).Trim()
        if ($dn) { [void]$targetDbs.Add($dn) }
    }
    $rdr.Close()

    foreach ($dbName in $targetDbs) {
        $brDb = $dbName.Replace("]", "]]")
        foreach ($lg in $activeSqlLogins) {
            try {
                $escLg = $lg.Replace("'", "''")
                $brLg = $lg.Replace("]", "]]")
                $cmdUsr = $conn.CreateCommand()
                $cmdUsr.CommandText = @"
USE [$brDb];
IF NOT EXISTS (SELECT 1 FROM sys.database_principals WHERE sid = SUSER_SID(N'$escLg'))
BEGIN
    CREATE USER [$brLg] FOR LOGIN [$brLg];
END
DECLARE @uname sysname = (SELECT TOP 1 name FROM sys.database_principals WHERE sid = SUSER_SID(N'$escLg'));
IF @uname IS NOT NULL AND @uname <> N'dbo'
BEGIN
    DECLARE @sql nvarchar(max) = N'ALTER ROLE [db_owner] ADD MEMBER [' + REPLACE(@uname, N']', N']]') + N'];';
    EXEC(@sql);
END
"@
                [void]$cmdUsr.ExecuteNonQuery()
            } catch {}
        }
    }
    $conn.Close()
} catch {
    Write-Output "SQL Express permission sync note: $($_.Exception.Message)"
}

if (-not (Get-NetFirewallRule -Name "NogorOS-ProjectApps-In-TCP" -ErrorAction SilentlyContinue)) {
    New-NetFirewallRule `
        -Name "NogorOS-ProjectApps-In-TCP" `
        -DisplayName "NogorOS Project Apps (Kestrel TCP 5000-5099)" `
        -Enabled True -Direction Inbound -Protocol TCP -Action Allow `
        -LocalPort 5000-5099 -RemoteAddress 172.29.0.0/16 | Out-Null
}

Write-Output "[6/6] AD_ISOLATION_AND_PUBLIC_READY"
