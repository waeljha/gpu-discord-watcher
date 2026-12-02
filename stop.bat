@echo off
chcp 65001 >nul
cd /d "%~dp0"

if not exist ".watcher.pid" (
    echo Aucune instance en arriere-plan detectee (.watcher.pid absent).
    pause
    exit /b 0
)

set /p WATCHER_PID=<.watcher.pid
echo Arret de GPU Watcher (PID %WATCHER_PID%)...
taskkill /PID %WATCHER_PID% /F >nul 2>nul
if %ERRORLEVEL% EQU 0 (
    echo Instance arretee avec succes.
) else (
    echo Le processus %WATCHER_PID% n'etait plus actif.
)
del /f /q ".watcher.pid" >nul 2>nul
pause
