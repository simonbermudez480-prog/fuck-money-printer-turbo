@echo off
rem Abre Videos Educativos. Si falta el programa nuevo, abre la interfaz anterior.
cd /d "%~dp0"
if exist "%~dp0tools\ffmpeg\bin\ffmpeg.exe" set "PATH=%~dp0tools\ffmpeg\bin;%PATH%"
if exist "%~dp0Videos Educativos.exe" (
    start "" "%~dp0Videos Educativos.exe"
    exit /b
)
if exist "%~dp0.venv\Scripts\pythonw.exe" (
    start "" "%~dp0.venv\Scripts\pythonw.exe" app.py
    exit /b
)
where pythonw >nul 2>&1
if %errorlevel%==0 (
    start "" pythonw app.py
) else (
    start "" python app.py
)
