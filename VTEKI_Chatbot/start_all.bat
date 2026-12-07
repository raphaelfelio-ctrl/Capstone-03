
@echo off
title V-TEKI Application Launcher

echo =====================================
echo       V-TEKI APPLICATION
echo =====================================

echo.
echo [1/3] Memeriksa backend...

if not exist "%~dp0backend\.venv\Scripts\python.exe" (
    echo Backend belum diinstall.
    echo Jalankan setup.bat terlebih dahulu.
    pause
    exit /b 1
)

echo [2/3] Menjalankan backend...
start "VTEKI Backend" cmd /k "cd /d "%~dp0backend" && .venv\Scripts\python.exe -m uvicorn app.main:app --reload"

echo.
echo [3/3] Menjalankan React Frontend...

if not exist "%~dp0frontend\node_modules" (
    echo Menginstall dependency frontend...
    cd /d "%~dp0frontend"
    call npm install
)

start "VTEKI Frontend" cmd /k "cd /d "%~dp0frontend" && npm run dev"

echo.
echo Menunggu aplikasi berjalan...
timeout /t 6 /nobreak >nul

start http://localhost:5173

echo.
echo V-TEKI berhasil dijalankan.
echo Frontend: http://localhost:5173
echo Backend : http://127.0.0.1:8000
echo.
pause
