@echo off
setlocal DisableDelayedExpansion
chcp 65001 >nul
(
    "%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe" -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%~dp0pronounce_update.ps1" %*
    if errorlevel 1 (
        if "%~1"=="" pause
        exit /b 1
    )
    if "%~1"=="" pause
    exit /b 0
)
