@echo off
REM ============================================================================
REM Project Babel — dockurr/windows Auto-Run OEM Bootstrap Wrapper
REM Executed automatically by Windows Setup on first boot from C:\OEM\
REM ============================================================================
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "C:\OEM\bootstrap-server-core.ps1" >> "C:\BankLab\Logs\bootstrap_oem.log" 2>&1
