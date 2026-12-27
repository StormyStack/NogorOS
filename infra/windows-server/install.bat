@echo off
REM ============================================================================
REM Project Babel — dockurr/windows Auto-Run OEM Bootstrap Wrapper
REM Executed automatically by Windows Setup on first boot from C:\OEM\
REM ============================================================================
if not exist "C:\WinServer\Logs" mkdir "C:\WinServer\Logs"
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "C:\OEM\bootstrap-server-core.ps1" >> "C:\WinServer\Logs\bootstrap_oem.log" 2>&1
