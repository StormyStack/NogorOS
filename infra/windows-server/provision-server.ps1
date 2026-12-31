#requires -RunAsAdministrator
param([switch]$Resume)

# First-boot provisioning for the NogorOS Windows Server 2025 domain controller.
$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"

$Root = "C:\WinServer"
$LogDir = Join-Path $Root "Logs"
$TaskName = "NogorOS-FirstBootProvision"
$EnvFile = "C:\OEM\winserver.env"
$script:TranscriptStarted = $false

New-Item -ItemType Directory -Path $LogDir -Force | Out-Null
try {
    Start-Transcript -Path (Join-Path $LogDir "provision-server.log") -Append | Out-Null
    $script:TranscriptStarted = $true
} catch {
    Write-Output "Transcript could not start: $($_.Exception.Message)"
}

function Read-BootstrapEnvironment {
    if (-not (Test-Path -LiteralPath $EnvFile)) {
        throw "Missing C:\OEM\winserver.env. Copy winserver.env.example and set the required secrets before starting the container."
    }

    $values = @{}
    foreach ($line in Get-Content -LiteralPath $EnvFile) {
        $trimmed = $line.Trim()
        if (-not $trimmed -or $trimmed.StartsWith("#")) { continue }
        $separator = $trimmed.IndexOf("=")
        if ($separator -lt 1) { throw "Invalid entry in winserver.env; expected KEY=VALUE." }
        $key = $trimmed.Substring(0, $separator).Trim()
        $value = $trimmed.Substring($separator + 1).Trim()
        if (($value.StartsWith('"') -and $value.EndsWith('"')) -or
            ($value.StartsWith("'") -and $value.EndsWith("'"))) {
            $value = $value.Substring(1, $value.Length - 2)
        }
        if ($key -notmatch '^[A-Z_][A-Z0-9_]*$') {
            throw "Invalid key in winserver.env: $key"
        }
        $values[$key] = $value
    }
    return $values
}

function Test-StrongBootstrapPassword([string]$Password) {
    return (
        $Password.Length -ge 32 -and
        $Password -match '[A-Z]' -and
        $Password -match '[a-z]' -and
        $Password -match '[0-9]' -and
        $Password -match '[^A-Za-z0-9]'
    )
}

function Register-ProvisioningTask {
    $powershell = Join-Path $env:SystemRoot "System32\WindowsPowerShell\v1.0\powershell.exe"
    $action = New-ScheduledTaskAction `
        -Execute $powershell `
        -Argument '-NoProfile -ExecutionPolicy Bypass -File "C:\OEM\provision-server.ps1" -Resume'
    $trigger = New-ScheduledTaskTrigger -AtStartup
    $principal = New-ScheduledTaskPrincipal -UserId "SYSTEM" -LogonType ServiceAccount -RunLevel Highest
    $settings = New-ScheduledTaskSettingsSet `
        -StartWhenAvailable `
        -RestartCount 3 `
        -RestartInterval (New-TimeSpan -Minutes 5)
    Register-ScheduledTask `
        -TaskName $TaskName `
        -Action $action `
        -Trigger $trigger `
        -Principal $principal `
        -Settings $settings `
        -Force | Out-Null
}

function Restart-AfterStage([string]$Reason) {
    Write-Output "$Reason; scheduled provisioning will resume after restart."
    Start-Sleep -Seconds 2
    Restart-Computer -Force
    exit 0
}

function Invoke-VerifiedInstaller {
    param(
        [Parameter(Mandatory = $true)][string]$Path,
        [Parameter(Mandatory = $true)][string[]]$Arguments,
        [Parameter(Mandatory = $true)][string]$Name
    )
    $signature = Get-AuthenticodeSignature -FilePath $Path
    if ($signature.Status -ne "Valid" -or $signature.SignerCertificate.Subject -notmatch "Microsoft") {
        throw "$Name installer signature is not valid or not Microsoft-signed."
    }
    $process = Start-Process -FilePath $Path -ArgumentList $Arguments -Wait -PassThru
    if ($process.ExitCode -in @(3010, 1641)) {
        Restart-AfterStage "$Name requested a restart (exit $($process.ExitCode))"
    }
    if ($process.ExitCode -ne 0) {
        throw "$Name installer exited with code $($process.ExitCode)."
    }
}

function Ensure-DomainAccounts([hashtable]$Configuration, [string]$DomainName) {
    Import-Module ActiveDirectory -ErrorAction Stop
    $existingDomain = Get-ADDomain -ErrorAction Stop
    if ($existingDomain.DNSRoot -ine $DomainName) {
        throw "Existing AD domain '$($existingDomain.DNSRoot)' does not match configured domain '$DomainName'."
    }

    $adminName = $Configuration["USERNAME"]
    $servicePassword = ConvertTo-SecureString $Configuration["PASSWORD"] -AsPlainText -Force
    $adminUser = Get-ADUser -Filter "SamAccountName -eq '$adminName'" -ErrorAction SilentlyContinue
    if (-not $adminUser) {
        New-ADUser `
            -Name $adminName `
            -SamAccountName $adminName `
            -UserPrincipalName "$adminName@$DomainName" `
            -AccountPassword $servicePassword `
            -Enabled $true `
            -PasswordNeverExpires $true `
            -Path (Get-ADDomain).UsersContainer `
            -ErrorAction Stop | Out-Null
    } else {
        Set-ADAccountPassword -Identity $adminName -Reset -NewPassword $servicePassword -ErrorAction Stop
        Enable-ADAccount -Identity $adminName -ErrorAction Stop
    }

    $domainAdmins = @(Get-ADGroupMember -Identity "Domain Admins" -ErrorAction Stop)
    if (-not ($domainAdmins | Where-Object { $_.SamAccountName -ieq $adminName })) {
        Add-ADGroupMember -Identity "Domain Admins" -Members $adminName -ErrorAction Stop
    }

    $builtinAdminPassword = ConvertTo-SecureString `
        $Configuration["NOGOROS_BUILTIN_ADMIN_PASSWORD"] `
        -AsPlainText -Force
    Set-ADAccountPassword -Identity "Administrator" -Reset -NewPassword $builtinAdminPassword -ErrorAction Stop
    Enable-ADAccount -Identity "Administrator" -ErrorAction Stop
}

function Ensure-IisSite {
    $siteRoot = "C:\WinServer\public\Apps\live"
    New-Item -ItemType Directory -Path $siteRoot -Force | Out-Null
    Import-Module WebAdministration -ErrorAction Stop

    $poolName = "NogorOS"
    if (-not (Test-Path "IIS:\AppPools\$poolName")) {
        New-WebAppPool -Name $poolName | Out-Null
    }
    Set-ItemProperty "IIS:\AppPools\$poolName" -Name managedRuntimeVersion -Value ""
    Set-ItemProperty "IIS:\AppPools\$poolName" -Name startMode -Value "AlwaysRunning"

    $site = Get-Website -Name $poolName -ErrorAction SilentlyContinue
    if (-not $site) {
        $conflictingBinding = Get-WebBinding |
            Where-Object { $_.bindingInformation -match '^\*:8080:' }
        if ($conflictingBinding) {
            throw "IIS port 8080 is already bound by another site."
        }
        New-Website -Name $poolName -PhysicalPath $siteRoot -Port 8080 -ApplicationPool $poolName | Out-Null
    } else {
        Set-ItemProperty "IIS:\Sites\$poolName" -Name physicalPath -Value $siteRoot
    }

    Start-WebAppPool -Name $poolName
    Start-Website -Name $poolName
    $ruleName = "NogorOS-IIS-8080"
    if (-not (Get-NetFirewallRule -Name $ruleName -ErrorAction SilentlyContinue)) {
        New-NetFirewallRule `
            -Name $ruleName `
            -DisplayName "NogorOS IIS (habitat LAN)" `
            -Enabled True `
            -Direction Inbound `
            -Protocol TCP `
            -LocalPort 8080 `
            -RemoteAddress "172.29.0.0/16" `
            -Action Allow | Out-Null
    }
}

try {
    $config = Read-BootstrapEnvironment
    foreach ($required in @(
        "USERNAME",
        "PASSWORD",
        "NOGOROS_AD_DOMAIN",
        "NOGOROS_DSRM_PASSWORD",
        "NOGOROS_BUILTIN_ADMIN_PASSWORD"
    )) {
        if (-not $config.ContainsKey($required) -or -not $config[$required]) {
            throw "Required winserver.env entry is missing: $required"
        }
    }
    if ($config["USERNAME"] -notmatch '^[a-zA-Z][a-zA-Z0-9._-]{0,19}$') {
        throw "USERNAME in winserver.env is not a valid Windows account name."
    }
    if ($config["NOGOROS_AD_DOMAIN"] -notmatch '^(?=.{1,253}$)([a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?\.)+[a-zA-Z]{2,63}$') {
        throw "NOGOROS_AD_DOMAIN must be a fully qualified internal DNS domain."
    }
    $passwordNames = @("PASSWORD", "NOGOROS_DSRM_PASSWORD", "NOGOROS_BUILTIN_ADMIN_PASSWORD")
    $passwordValues = @($passwordNames | ForEach-Object { [string]$config[$_] })
    foreach ($name in $passwordNames) {
        if (-not (Test-StrongBootstrapPassword ([string]$config[$name]))) {
            throw "$name must be a unique, URL-safe random password with at least 32 characters and upper/lowercase, digit, and symbol characters."
        }
    }
    if (($passwordValues | Select-Object -Unique).Count -ne $passwordValues.Count) {
        throw "PASSWORD, NOGOROS_DSRM_PASSWORD, and NOGOROS_BUILTIN_ADMIN_PASSWORD must be different values."
    }

    Register-ProvisioningTask
    Write-Output "Starting idempotent Windows Server provisioning for $($config['NOGOROS_AD_DOMAIN'])."
    [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12

    $adFeatures = Install-WindowsFeature -Name AD-Domain-Services, DNS -IncludeManagementTools
    if (-not $adFeatures.Success) { throw "Installing AD DS/DNS Windows features failed." }
    if ($adFeatures.RestartNeeded -eq "Yes") {
        Restart-AfterStage "AD DS/DNS role installation"
    }

    $domain = $null
    try {
        Import-Module ActiveDirectory -ErrorAction Stop
        $domain = Get-ADDomain -ErrorAction Stop
    } catch {
        $domain = $null
    }
    $computerRole = (Get-CimInstance -ClassName Win32_ComputerSystem -ErrorAction Stop).DomainRole
    if (-not $domain -and $computerRole -in @(4, 5)) {
        for ($attempt = 0; $attempt -lt 30; $attempt++) {
            try {
                $domain = Get-ADDomain -ErrorAction Stop
                break
            } catch {
                if ($attempt -eq 29) { throw "AD DS did not become ready after the promotion reboot." }
                Start-Sleep -Seconds 5
            }
        }
    }
    if (-not $domain) {
        if ($computerRole -in @(4, 5)) {
            throw "Windows reports a domain controller role, but its AD domain is unavailable."
        }
        $dsrmPassword = ConvertTo-SecureString `
            $config["NOGOROS_DSRM_PASSWORD"] `
            -AsPlainText -Force
        $netbiosName = ($config["NOGOROS_AD_DOMAIN"] -split '\.')[0].ToUpperInvariant()
        if ($netbiosName.Length -gt 15) {
            throw "The first label of NOGOROS_AD_DOMAIN exceeds the 15-character NetBIOS limit."
        }
        Install-ADDSForest `
            -DomainName $config["NOGOROS_AD_DOMAIN"] `
            -DomainNetbiosName $netbiosName `
            -InstallDns `
            -SafeModeAdministratorPassword $dsrmPassword `
            -NoRebootOnCompletion `
            -Force
        Restart-AfterStage "AD DS forest promotion"
    }
    if ($domain.DNSRoot -ine $config["NOGOROS_AD_DOMAIN"]) {
        throw "Existing AD domain '$($domain.DNSRoot)' does not match configured domain '$($config['NOGOROS_AD_DOMAIN'])'."
    }
    Ensure-DomainAccounts -Configuration $config -DomainName $domain.DNSRoot

    $iisFeatures = @(
        "Web-Server",
        "Web-Default-Doc",
        "Web-Static-Content",
        "Web-Http-Errors",
        "Web-Http-Logging",
        "Web-Mgmt-Tools",
        "Web-Mgmt-Console",
        "Web-Mgmt-Service",
        "Web-ISAPI-Ext",
        "Web-ISAPI-Filter",
        "Web-WebSockets"
    )
    $iis = Install-WindowsFeature -Name $iisFeatures -IncludeManagementTools
    if (-not $iis.Success) { throw "Installing IIS features failed." }
    if ($iis.RestartNeeded -eq "Yes") {
        Restart-AfterStage "IIS role installation"
    }

    $installers = Join-Path $Root "Installers"
    New-Item -ItemType Directory -Path $installers -Force | Out-Null
    $hostingBundle = Join-Path $installers "dotnet-hosting-11-win-x64.exe"
    $hostingModule = Join-Path $env:ProgramFiles "IIS\Asp.Net Core Module\V2\aspnetcorev2.dll"
    if (-not (Test-Path $hostingModule)) {
        Invoke-WebRequest `
            -Uri "https://aka.ms/dotnet/11.0/dotnet-hosting-win.exe" `
            -OutFile $hostingBundle `
            -UseBasicParsing
        Invoke-VerifiedInstaller `
            -Path $hostingBundle `
            -Arguments @("/install", "/quiet", "/norestart") `
            -Name ".NET 11 ASP.NET Core Hosting Bundle"
    }

    $dotnetExe = Join-Path $env:ProgramFiles "dotnet\dotnet.exe"
    $sdkList = if (Test-Path $dotnetExe) { & $dotnetExe --list-sdks 2>$null } else { @() }
    if (-not ($sdkList | Where-Object { $_ -match '^11\.' })) {
        $dotnetInstallScript = Join-Path $installers "dotnet-install.ps1"
        Invoke-WebRequest `
            -Uri "https://dot.net/v1/dotnet-install.ps1" `
            -OutFile $dotnetInstallScript `
            -UseBasicParsing
        & $dotnetInstallScript -Channel "11.0" -Architecture "x64" -InstallDir (Join-Path $env:ProgramFiles "dotnet") -NoPath
        if ($null -ne $LASTEXITCODE -and $LASTEXITCODE -ne 0) {
            throw ".NET 11 SDK installation failed with exit code $LASTEXITCODE."
        }
    }
    $machinePath = [Environment]::GetEnvironmentVariable("Path", "Machine")
    $dotnetDir = Join-Path $env:ProgramFiles "dotnet"
    if ($machinePath -notlike "*$dotnetDir*") {
        [Environment]::SetEnvironmentVariable("Path", "$machinePath;$dotnetDir", "Machine")
    }
    $env:Path = "$env:Path;$dotnetDir"
    $sdkList = & $dotnetExe --list-sdks
    if (-not ($sdkList | Where-Object { $_ -match '^11\.' })) {
        throw ".NET 11 SDK verification failed."
    }

    $sqlService = Get-Service -Name 'MSSQL$SQLEXPRESS' -ErrorAction SilentlyContinue
    if (-not $sqlService) {
        $sqlInstaller = Join-Path $installers "SQL2025-SSEI-Expr.exe"
        $sqlMedia = Join-Path $installers "SQL2025ExpressMedia"
        if (-not (Test-Path $sqlInstaller)) {
            Invoke-WebRequest `
                -Uri "https://go.microsoft.com/fwlink/p/?linkid=2216019" `
                -OutFile $sqlInstaller `
                -UseBasicParsing
        }
        $download = Start-Process `
            -FilePath $sqlInstaller `
            -ArgumentList @("/Quiet", "/Action=Download", "/MediaType=Core", "/MediaPath=$sqlMedia") `
            -Wait `
            -PassThru
        if ($download.ExitCode -ne 0) {
            throw "SQL Server 2025 Express media download exited with code $($download.ExitCode)."
        }
        $sqlSetup = Get-ChildItem -Path $sqlMedia -Filter "setup.exe" -File -Recurse -ErrorAction SilentlyContinue |
            Select-Object -First 1
        if (-not $sqlSetup) { throw "SQL Server 2025 Express setup.exe was not found in downloaded media." }
        Invoke-VerifiedInstaller `
            -Path $sqlSetup.FullName `
            -Arguments @(
                "/Q",
                "/Action=Install",
                "/Features=SQLENGINE",
                "/InstanceName=SQLEXPRESS",
                "/SQLSVCStartupType=Automatic",
                '/SQLSYSADMINACCOUNTS="BUILTIN\Administrators"',
                "/TCPENABLED=1",
                "/IACCEPTSQLSERVERLICENSETERMS",
                "/SUPPRESSPRIVACYSTATEMENTNOTICE",
                "/ENU"
            ) `
            -Name "SQL Server 2025 Express"
    }

    Set-Service -Name 'MSSQL$SQLEXPRESS' -StartupType Automatic -ErrorAction Stop
    Start-Service -Name 'MSSQL$SQLEXPRESS' -ErrorAction Stop
    Ensure-IisSite

    foreach ($scriptName in @("isolate-ad-and-public.ps1", "setup-hermes-agent.ps1")) {
        $scriptPath = Join-Path "C:\OEM" $scriptName
        if (Test-Path -LiteralPath $scriptPath) {
            Write-Output "Running post-install configuration: $scriptName"
            $scriptOutput = & $scriptPath
            $scriptSucceeded = $?
            $scriptOutput | ForEach-Object { Write-Output $_ }
            if (-not $scriptSucceeded) {
                throw "$scriptName failed."
            }
            if (
                $scriptName -eq "isolate-ad-and-public.ps1" -and
                -not ($scriptOutput -match "AD_ISOLATION_AND_PUBLIC_READY")
            ) {
                throw "AD isolation script did not report its completion marker."
            }
        }
    }

    $services = @("NTDS", "DNS", "W3SVC", "MSSQL`$SQLEXPRESS", "sshd")
    foreach ($serviceName in $services) {
        $service = Get-Service -Name $serviceName -ErrorAction SilentlyContinue
        if (-not $service) { throw "Required service is missing after setup: $serviceName" }
        if ($serviceName -in @("NTDS", "DNS", "W3SVC", "MSSQL`$SQLEXPRESS", "sshd") -and $service.StartType -eq "Disabled") {
            Set-Service -Name $serviceName -StartupType Automatic
        }
        Start-Service -Name $serviceName -ErrorAction SilentlyContinue
    }

    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false -ErrorAction SilentlyContinue
    Write-Output "READY: AD DS $($domain.DNSRoot), IIS :8080, .NET 11 SDK, ASP.NET Core Hosting Bundle, and SQL Server 2025 Express."
} catch {
    Write-Error "Windows first-boot provisioning failed: $($_.Exception.Message)"
    exit 1
} finally {
    if ($script:TranscriptStarted) {
        Stop-Transcript | Out-Null
    }
}
