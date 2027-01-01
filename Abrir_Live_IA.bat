@echo off
rem Abre el servidor local de «El Cronista IA LIVE» y su Panel de Control en el navegador.
cd /d "%~dp0"
if exist "%~dp0tools\ffmpeg\bin\ffmpeg.exe" set "PATH=%~dp0tools\ffmpeg\bin;%PATH%"
echo Iniciando El Cronista IA LIVE (http://127.0.0.1:8765/control)...
set "PY=python"
if exist "%~dp0.venv\Scripts\python.exe" set "PY=%~dp0.venv\Scripts\python.exe"
"%PY%" -m live_avatar.live_bridge --open-control
pause
