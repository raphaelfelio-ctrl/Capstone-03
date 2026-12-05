@echo off
cd /d "%~dp0"
if exist "backend\app\telegram_bot.py" cd /d "%~dp0backend"
if exist "..\app\telegram_bot.py" cd /d "%~dp0.."

if not exist ".venv\Scripts\python.exe" (
    echo [ERROR] Virtual environment .venv tidak ditemukan di %CD%
    echo Jalankan setup.bat terlebih dahulu untuk membuat .venv dan menginstal dependensi.
    pause
    exit /b 1
)

.venv\Scripts\python.exe -m app.telegram_bot
pause