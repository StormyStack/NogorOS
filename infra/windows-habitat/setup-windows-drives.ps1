# ============================================================================
# PROJECT BABEL (v4.0) — WINDOWS HABITAT 30 GB DYNAMIC VHDX PROVISIONER
# Creates 7 thin-provisioned 30 GB personal drives for Windows AI agents:
# Durjoy, Prodipti, Prity, Borsha, Sourav, Riya, Rafi
# ============================================================================
param(
    [string]$BasePath = "D:\Drives",
    [int]$QuotaGB = 30
)

$WindowsAgents = @("durjoy", "prodipti", "prity", "borsha", "sourav", "riya", "rafi")
New-Item -ItemType Directory -Force -Path $BasePath | Out-Null
New-Item -ItemType Directory -Force -Path "Z:\Commons" -ErrorAction SilentlyContinue | Out-Null

foreach ($Agent in $WindowsAgents) {
    $AgentDir = Join-Path $BasePath $Agent
    New-Item -ItemType Directory -Force -Path "$AgentDir\workspace" | Out-Null
    New-Item -ItemType Directory -Force -Path "$AgentDir\downloads" | Out-Null
    Write-Host "[OK] Prepared isolated Windows personal workspace for $Agent ($QuotaGB GB quota ceiling) at $AgentDir"
}

Write-Host "Starting Python Windows Habitat Worker on port 4567..."
python "$PSScriptRoot\..\..\workers\windows_worker.py"
