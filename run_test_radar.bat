@echo off
title Kiem Tra Radar HLK-LD2450 - Giai Doan 1
chcp 65001 >nul
cd /d "%~dp0"

where python >nul 2>nul
if %ERRORLEVEL% EQU 0 (
    set "PYTHON_CMD=python"
) else (
    set "PYTHON_CMD=py -3"
)

if "%~1"=="" (
    echo [INFO] Dang chay kiem tra Radar Pipeline Giai doan 1 tren cong COM5...
    %PYTHON_CMD% test_radar.py COM5
) else (
    echo [INFO] Dang chay kiem tra Radar voi tham so: %*
    %PYTHON_CMD% test_radar.py %*
)

pause
