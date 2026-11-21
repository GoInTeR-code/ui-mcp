@echo off
setlocal
set "DIR=%~dp0"
if "%DIR:~-1%"=="\" set "DIR=%DIR:~0,-1%"

where python >nul 2>nul
if errorlevel 1 (
  echo Python not found in PATH. Install Python 3.10+ from https://www.python.org/downloads/
  exit /b 1
)

echo Creating virtual environment in "%DIR%\.venv"...
python -m venv "%DIR%\.venv"
if errorlevel 1 exit /b 1

call "%DIR%\.venv\Scripts\activate.bat"
python -m pip install --upgrade pip
python -m pip install -r "%DIR%\requirements-windows.txt"
if errorlevel 1 exit /b 1

echo.
echo Checking environment...
python "%DIR%\run.py" --diagnostics

echo.
echo Add this to %USERPROFILE%\.config\opencode\opencode.jsonc:
echo   "mcp": { "servers": { "screen": { "type": "local", "command": ["%DIR%\\.venv\\Scripts\\python.exe", "%DIR%\\run.py"] } } }
echo (escape backslashes as \\ in JSON)
endlocal
