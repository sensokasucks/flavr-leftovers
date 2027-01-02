@echo off
REM ============================================================
REM Fridge Stream Core - one-time install (Windows)
REM Double-click this file after extracting / cloning the folder.
REM
REM Keep this file plain ASCII with Windows (CRLF) line endings.
REM cmd.exe misreads .bat files saved with Unix (LF) endings or
REM fancy characters like long dashes, and runs chopped-up words
REM as commands. The repo's .gitattributes forces CRLF on checkout.
REM ============================================================
setlocal EnableExtensions
cd /d "%~dp0"

echo.
echo === Fridge Stream Core - install ===
echo.

REM --- 1) Locate Python ---
where py >nul 2>&1
if %ERRORLEVEL%==0 (
  set "PY=py -3"
) else (
  where python >nul 2>&1
  if %ERRORLEVEL%==0 (
    set "PY=python"
  ) else (
    echo [ERROR] Python was not found on PATH.
    echo Install Python 3.10+ from https://www.python.org/downloads/
    echo During setup, tick "Add python.exe to PATH".
    echo.
    pause
    exit /b 1
  )
)

echo Using: %PY%
%PY% --version
if errorlevel 1 (
  echo [ERROR] Could not run Python.
  pause
  exit /b 1
)

REM --- 2) Create virtual environment if missing ---
if not exist ".venv\Scripts\python.exe" (
  echo.
  echo Creating virtual environment in .venv ...
  %PY% -m venv .venv
  if errorlevel 1 (
    echo [ERROR] Failed to create .venv
    pause
    exit /b 1
  )
) else (
  echo Virtual environment already exists: .venv
)

REM --- 3) Install / upgrade dependencies ---
echo.
echo Installing Python packages from requirements.txt ...
".venv\Scripts\python.exe" -m pip install --upgrade pip
REM --upgrade: an older install gets the newer floors of requirements.txt too (helper scan 2026-12-17)
".venv\Scripts\python.exe" -m pip install --upgrade -r requirements.txt
if errorlevel 1 (
  echo [ERROR] pip install failed.
  pause
  exit /b 1
)

REM --- 4) Seed config files if missing ---
if not exist "config\config.yaml" (
  if exist "config\config.example.yaml" (
    echo Copying config\config.example.yaml -^> config\config.yaml
    copy /Y "config\config.example.yaml" "config\config.yaml" >nul
  )
) else (
  echo config\config.yaml already present - leaving it alone
)

if not exist "config\commands.json" (
  if exist "config\commands.example.json" (
    echo Copying config\commands.example.json -^> config\commands.json
    copy /Y "config\commands.example.json" "config\commands.json" >nul
  )
) else (
  echo config\commands.json already present - leaving it alone
)

if not exist "data" mkdir data

REM --- 5) Offer first-run wizard ---
echo.
echo Install finished.
echo.
set /p RUN_WIZARD="Run the first-run setup wizard now? (Y/n): "
if /I "%RUN_WIZARD%"=="n" goto done
if /I "%RUN_WIZARD%"=="no" goto done

echo.
".venv\Scripts\python.exe" wizard.py
if errorlevel 1 (
  echo Wizard exited with an error - you can run wizard.py later.
)

:done
echo.
echo ----------------------------------------------------------
echo  To start Stream Core later:  double-click "START Stream Core.bat" in the main folder
echo                               (or start.bat in this folder)
echo  Dashboard:                   opens signed in the first time Stream Core starts.
echo                               Later: "Open Stream Core dashboard" next to START Stream Core.bat
echo  Chat overlay:                http://127.0.0.1:3850/overlay/chat.html
echo ----------------------------------------------------------
echo.
pause
endlocal
