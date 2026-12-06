@echo off
title Phan Mem Canh Bao Va Cham Tich Hop Radar va Camera
chcp 65001 >nul
cd /d "%~dp0"

echo =====================================================================
echo   PHAN MEM CANH BAO VA CHAM TICH HOP RADAR VA CAMERA
echo   Khoa Dien tu va Tri tue Nhan tao - Truong DHBK Da Nang
echo =====================================================================
echo [INFO] Dang khoi dong giao dien giam sat thoi gian thuc...

where python >nul 2>nul
if %ERRORLEVEL% EQU 0 (
    python main.py
) else (
    py -3 main.py
)

if %ERRORLEVEL% NEQ 0 (
    echo.
    echo [LOI] Chuong trinh bi dung hoac xay ra su co ngoai y muon!
    pause
)
