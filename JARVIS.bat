@echo off
setlocal
cd /d "%~dp0"
set PYTHONUTF8=1
set OLLAMA_MAX_LOADED_MODELS=1

if not exist ".venv\Scripts\python.exe" (
    echo [JARVIS] First-time setup needed. Running setup_windows.bat...
    call "%~dp0setup_windows.bat"
    exit /b %errorlevel%
)

if exist ".venv\Scripts\pythonw.exe" (
    start "" ".venv\Scripts\pythonw.exe" "%~dp0scripts\launch_jarvis_windows.py"
) else (
    ".venv\Scripts\python.exe" "%~dp0scripts\launch_jarvis_windows.py"
)
exit /b 0
