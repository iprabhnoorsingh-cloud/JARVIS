@echo off
setlocal EnableDelayedExpansion
cd /d "%~dp0"
set "PYTHONUTF8=1"
set "OLLAMA_MAX_LOADED_MODELS=1"

echo ============================================================
echo   J.A.R.V.I.S - Windows 10 / 11 One-Click Installer
echo ============================================================
echo.

REM 1. Detect Python 3.9+ cleanly without nested parentheses blocks
set "PY_CMD="

py -3 -c "import sys; sys.exit(0 if sys.version_info.major >= 3 and sys.version_info.minor >= 9 else 1)" >nul 2>&1
if not errorlevel 1 (
    set "PY_CMD=py -3"
    goto :found_py
)

python -c "import sys; sys.exit(0 if sys.version_info.major >= 3 and sys.version_info.minor >= 9 else 1)" >nul 2>&1
if not errorlevel 1 (
    set "PY_CMD=python"
    goto :found_py
)

python3 -c "import sys; sys.exit(0 if sys.version_info.major >= 3 and sys.version_info.minor >= 9 else 1)" >nul 2>&1
if not errorlevel 1 (
    set "PY_CMD=python3"
    goto :found_py
)

echo [ERROR] Python 3.9+ was not found on PATH.
echo Install it with:  winget install Python.Python.3.12
echo Then close and re-run setup_windows.bat.
pause
exit /b 1

:found_py
echo [1/6] Found Python: %PY_CMD%

REM 2. Create virtual environment
if exist ".venv\Scripts\python.exe" goto :venv_ready
echo [2/6] Creating virtual environment .venv...
%PY_CMD% -m venv .venv
if errorlevel 1 (
    echo [ERROR] Failed to create .venv.
    pause
    exit /b 1
)
goto :install_deps

:venv_ready
echo [2/6] Using existing .venv

:install_deps
REM 3. Install Python dependencies (platform-gated requirements.txt skips macOS pyobjc automatically)
echo [3/6] Installing Python dependencies...
".venv\Scripts\python.exe" -m pip install --upgrade pip >nul 2>&1
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 (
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

REM Ask first-time Default Music App preference (flat goto labels - cmd.exe safe)
".venv\Scripts\python.exe" -c "import json, pathlib, sys; p = pathlib.Path('config.json'); d = json.loads(p.read_text(encoding='utf-8')) if p.exists() else {}; sys.exit(0 if d.get('default_music_app') else 1)" >nul 2>&1
if not errorlevel 1 goto :after_music_pref
echo.
echo Choose your default Music App for voice playback:
echo   1. Spotify
echo   2. Apple Music
echo   3. YouTube
echo   4. YouTube Music
echo   [Enter] Ask me later
set "MUSIC_CHOICE="
set /p "MUSIC_CHOICE=Enter 1-4 or press Enter: "
set "MUSIC_APP_VAL="
if "%MUSIC_CHOICE%"=="1" set "MUSIC_APP_VAL=spotify"
if "%MUSIC_CHOICE%"=="2" set "MUSIC_APP_VAL=apple_music"
if "%MUSIC_CHOICE%"=="3" set "MUSIC_APP_VAL=youtube"
if "%MUSIC_CHOICE%"=="4" set "MUSIC_APP_VAL=youtube_music"
if "%MUSIC_APP_VAL%"=="" goto :after_music_pref
".venv\Scripts\python.exe" -c "import json, pathlib, sys; p = pathlib.Path('config.json'); d = json.loads(p.read_text(encoding='utf-8')) if p.exists() else {}; d['default_music_app'] = sys.argv[1]; p.write_text(json.dumps(d, indent=2) + '\n', encoding='utf-8')" "%MUSIC_APP_VAL%"
echo [OK] Saved default music app: %MUSIC_APP_VAL%
:after_music_pref

REM 5. Build initial 3D Knowledge Galaxy index
echo [5/6] Building 3D Knowledge Galaxy graph...
".venv\Scripts\python.exe" build.py
if errorlevel 1 echo [WARN] build.py returned a warning; continuing...

REM Optional: Install Remotion Studio deps if Node.js is installed
where npm >nul 2>&1
if errorlevel 1 goto :skip_remotion
if not exist "remotion_studio\package.json" goto :skip_remotion
if exist "remotion_studio\node_modules" goto :skip_remotion
echo [Optional] Installing Remotion Shorts Studio packages...
pushd remotion_studio
call npm install
popd
goto :create_shortcuts

:skip_remotion
where npm >nul 2>&1
if errorlevel 1 (
    echo [Tip] Node.js not found - optional Shorts Studio requires Node.js LTS + ffmpeg:
    echo       winget install OpenJS.NodeJS.LTS Gyan.FFmpeg
)

:create_shortcuts
REM 6. Create Desktop & Start Menu shortcuts with glowing JARVIS icon
echo [6/6] Creating Desktop and Start Menu shortcuts for JARVIS...
".venv\Scripts\python.exe" scripts\create_windows_shortcut.py

echo.
echo ============================================================
echo   JARVIS Setup Complete!
echo   - Launch anytime from your Desktop, Start Menu, or JARVIS.bat
echo   - Inside JARVIS, click "GPU: LOCAL" in the top-right bar to add
echo     a free Gemini / Groq / Claude / ChatGPT API key or connect
echo     your Gmail / Outlook IMAP inbox.
echo ============================================================
echo.
set "LAUNCH_NOW=Y"
set /p "LAUNCH_NOW=Launch JARVIS now? [Y/n]: "
if /i "%LAUNCH_NOW%"=="n" exit /b 0
call "%~dp0JARVIS.bat"
exit /b 0
