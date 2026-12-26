@echo off
setlocal
cd /d "%~dp0"
title LeksikaLang AI Org Orchestrator

if not exist ".env" (
  echo [ERROR] File .env was not found.
  echo Copy .env.example to .env and fill in TG_BOT_TOKEN, GH_PAT and TELEGRAM_ALLOWED_USER_IDS.
  pause
  exit /b 1
)

where py >nul 2>nul
if not errorlevel 1 (
  set "PY_CMD=py -3"
) else (
  where python >nul 2>nul
  if errorlevel 1 (
    echo [ERROR] Python 3 was not found. Install Python 3.11 or newer and reopen this window.
    pause
    exit /b 1
  )
  set "PY_CMD=python"
)

if not exist ".venv\Scripts\python.exe" (
  echo [INFO] Creating virtual environment...
  %PY_CMD% -m venv .venv
  if errorlevel 1 goto :failed
)

echo [INFO] Installing/updating dependencies...
".venv\Scripts\python.exe" -m pip install --upgrade pip
if errorlevel 1 goto :failed
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 goto :failed

echo [INFO] Starting Telegram bot. Keep this window open.
".venv\Scripts\python.exe" bot.py
set "BOT_EXIT=%ERRORLEVEL%"
echo.
echo [INFO] Telegram bot stopped with exit code %BOT_EXIT%.
pause
exit /b %BOT_EXIT%

:failed
echo.
echo [ERROR] Setup failed. Read the error message above.
pause
exit /b 1
