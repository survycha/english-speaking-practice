@echo off
setlocal DisableDelayedExpansion
if not "%~1"=="" (
    set "PRONOUNCE_DEDICATED_CONSOLE="
    goto prepare
)
if "%PRONOUNCE_DEDICATED_CONSOLE%"=="1" goto prepare
if not exist "%SystemRoot%\System32\conhost.exe" goto prepare
set "PRONOUNCE_DEDICATED_CONSOLE=1"
start "" /d "%~dp0." "%SystemRoot%\System32\conhost.exe" "%ComSpec%" /d /c ".\%~nx0"
if not errorlevel 1 exit /b 0
set "PRONOUNCE_DEDICATED_CONSOLE="

:prepare
chcp 65001 >nul
set "PYTHON_MANAGER_AUTOMATIC_INSTALL=false"
set "CHECK_PYTHON=import sys, sysconfig; sys.exit(0 if sys.implementation.name == 'cpython' and (3, 10) <= sys.version_info[:2] <= (3, 13) and sysconfig.get_platform() == 'win-amd64' else 1)"
set "PRACTICE_PYTHON=%~dp0.pronounce-venv\Scripts\python.exe"
set "PRACTICE_TAG="

if exist "%PRACTICE_PYTHON%" (
    "%PRACTICE_PYTHON%" -c "%CHECK_PYTHON%" >nul 2>&1
    if not errorlevel 1 goto launch
)

for %%V in (3.12 3.11 3.10 3.13) do (
    py.exe -%%V -c "%CHECK_PYTHON%" >nul 2>&1
    if not errorlevel 1 (
        set "PRACTICE_PYTHON=py.exe"
        set "PRACTICE_TAG=-%%V"
        goto launch
    )
)

for %%V in (312 311 310 313) do (
    if exist "%LOCALAPPDATA%\Programs\Python\Python%%V\python.exe" (
        "%LOCALAPPDATA%\Programs\Python\Python%%V\python.exe" -c "%CHECK_PYTHON%" >nul 2>&1
        if not errorlevel 1 (
            set "PRACTICE_PYTHON=%LOCALAPPDATA%\Programs\Python\Python%%V\python.exe"
            goto launch
        )
    )
)

for /f "delims=" %%P in ('where.exe python.exe 2^>nul') do (
    if /i not "%%~dpP"=="%LOCALAPPDATA%\Microsoft\WindowsApps\" (
        "%%P" -c "%CHECK_PYTHON%" >nul 2>&1
        if not errorlevel 1 (
            set "PRACTICE_PYTHON=%%P"
            goto launch
        )
    )
)

echo 请先安装 64 位 Python 3.10 到 3.13，再双击本文件。
echo Python 下载地址：https://www.python.org/downloads/windows/
pause
exit /b 1

:launch
"%PRACTICE_PYTHON%" %PRACTICE_TAG% -B -X utf8 "%~dp0pronounce_setup.py" %*
set "PRACTICE_EXIT=%errorlevel%"
if not "%PRACTICE_EXIT%"=="0" pause
exit /b %PRACTICE_EXIT%
