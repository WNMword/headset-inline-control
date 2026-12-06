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

echo === 耳机线控诊断 ===
echo 先停掉常驻服务，避免它把按键吃掉。
"%PY%" headset_control.py --stop
echo.
echo 现在按耳机线控键（单击/双击/三击都试），下面会打印收到的事件。
echo 看完按 Ctrl+C 退出，服务会自动恢复。
echo.
"%PY%" headset_control.py --monitor
echo.
echo 恢复常驻服务...
start "" "%PYW%" "%~dp0headset_control.py"
pause
