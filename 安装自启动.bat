@echo off
chcp 65001 >nul
cd /d "%~dp0"
set "PY="
for /f "usebackq delims=" %%P in (`python -c "import sys;print(sys.executable)" 2^>nul`) do set "PY=%%P"
if not defined PY for /f "usebackq delims=" %%P in (`py -3.12 -c "import sys;print(sys.executable)" 2^>nul`) do set "PY=%%P"
if not defined PY for /f "usebackq delims=" %%P in (`py -3 -c "import sys;print(sys.executable)" 2^>nul`) do set "PY=%%P"
if not defined PY (echo [ERROR] Python not found. Install python.org Python and tick "Add python.exe to PATH". & pause & exit /b 1)
for %%D in ("%PY%") do set "PYDIR=%%~dpD"
set "PYW=%PYDIR%pythonw.exe"
if not exist "%PYW%" set "PYW=%PY%"

echo === 安装耳机线控开机自启动 ===
"%PY%" install_autostart.py --install
echo.
"%PY%" install_autostart.py --status
echo.
echo 立即启动服务...
"%PY%" install_autostart.py --start
echo.
pause
