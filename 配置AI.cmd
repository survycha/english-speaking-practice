@echo off
setlocal DisableDelayedExpansion
chcp 65001 >nul
call "%~dp0开始练习.cmd" --configure-ai
exit /b %errorlevel%
