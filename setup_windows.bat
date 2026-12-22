@echo off
setlocal EnableDelayedExpansion
cd /d "%~dp0"
set PYTHONUTF8=1
set OLLAMA_MAX_LOADED_MODELS=1

echo ============================================================
echo   J.A.R.V.I.S - Windows 10 / 11 One-Click Installer
echo ============================================================
echo.

REM 1. Find Python 3.9+
set "PY_CMD="
where py >nul 2>&1
if %errorlevel%==0 (
    py -3 -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 9) else 1)" >nul 2>&1
    if !errorlevel!==0 set "PY_CMD=py -3"
)
if not defined PY_CMD (
    where python >nul 2>&1
    if %errorlevel%==0 (
        python -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 9) else 1)" >nul 2>&1
        if !errorlevel!==0 set "PY_CMD=python"
    )
)
if not defined PY_CMD (
    echo [ERROR] Python 3.9+ was not found on PATH.
    echo Install it with:  winget install Python.Python.3.12
    echo Then close and re-run setup_windows.bat.
    pause
    exit /b 1
)
echo [1/6] Found Python: %PY_CMD%

REM 2. Create virtual environment
if not exist ".venv\Scripts\python.exe" (
    echo [2/6] Creating virtual environment (.venv)...
    %PY_CMD% -m venv .venv
    if !errorlevel! neq 0 (
        echo [ERROR] Failed to create .venv.
        pause
        exit /b 1
    )
) else (
    echo [2/6] Using existing .venv
)

REM 3. Install Python dependencies (platform-gated requirements.txt skips macOS pyobjc automatically)
echo [3/6] Installing Python dependencies...
".venv\Scripts\python.exe" -m pip install --upgrade pip >nul 2>&1
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if %errorlevel% neq 0 (
    echo [ERROR] pip install failed. Check your internet connection and retry.
    pause
    exit /b 1
)

REM 4. Copy safe starter config / contacts / profile templates if missing
echo [4/6] Preparing local config, contacts, and profile templates...
if not exist "config.json" if exist "config.example.json" copy /y "config.example.json" "config.json" >nul
if not exist "contacts.json" if exist "contacts.example.json" copy /y "contacts.example.json" "contacts.json" >nul
if not exist "aliases.json" if exist "aliases.example.json" copy /y "aliases.example.json" "aliases.json" >nul
if not exist "profile.md" if exist "profile.example.md" copy /y "profile.example.md" "profile.md" >nul

REM 5. Build initial 3D Knowledge Galaxy index
echo [5/6] Building 3D Knowledge Galaxy graph...
".venv\Scripts\python.exe" build.py
if %errorlevel% neq 0 (
    echo [WARN] build.py returned a warning; continuing...
)

REM Optional: Install Remotion Studio deps if Node.js is installed
where npm >nul 2>&1
if %errorlevel%==0 (
    if exist "remotion_studio\package.json" if not exist "remotion_studio\node_modules" (
        echo [Optional] Installing Remotion Shorts Studio packages...
        pushd remotion_studio
        call npm install
        popd
    )
) else (
    echo [Tip] Node.js not found - optional Shorts Studio requires Node.js LTS + ffmpeg:
    echo       winget install OpenJS.NodeJS.LTS Gyan.FFmpeg
)

REM 6. Create Desktop & Start Menu shortcuts with glowing JARVIS icon
echo [6/6] Creating Desktop and Start Menu shortcuts (JARVIS)...
".venv\Scripts\python.exe" scripts\create_windows_shortcut.py

echo.
echo ============================================================
echo   JARVIS Setup Complete!
echo   - Launch anytime from your Desktop, Start Menu ("JARVIS"),
echo     or by double-clicking JARVIS.bat
echo   - Inside JARVIS, click "GPU: LOCAL" (top-right) to add a
echo     free Gemini / Groq / Claude / ChatGPT API key or connect
echo     Gmail / Outlook IMAP inbox.
echo ============================================================
echo.
set /p LAUNCH_NOW="Launch JARVIS now? (Y/n): "
if /i not "%LAUNCH_NOW%"=="n" (
    call "%~dp0JARVIS.bat"
)
exit /b 0
