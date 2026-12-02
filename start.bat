@echo off
chcp 65001 >nul
cd /d "%~dp0"

if exist "C:\Users\neros\AppData\Local\Python\bin\python3.14.exe" (
    "C:\Users\neros\AppData\Local\Python\bin\python3.14.exe" main.py %*
) else (
    where py >nul 2>nul && (py -3 main.py %*) || (python main.py %*)
)
pause
