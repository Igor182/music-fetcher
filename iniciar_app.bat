@echo off
setlocal
cd /d "%~dp0"

set "PYTHONW_BIN=%~dp0.venv\Scripts\pythonw.exe"
set "PYTHON_BIN=%~dp0.venv\Scripts\python.exe"

if exist "%PYTHONW_BIN%" (
    start "" "%PYTHONW_BIN%" "%~dp0desktop_app.py" %*
    exit /b 0
)

if exist "%PYTHON_BIN%" (
    start "" "%PYTHON_BIN%" "%~dp0desktop_app.py" %*
    exit /b 0
)

echo [ERRO] Ambiente virtual nao encontrado em "%~dp0.venv".
echo        Execute na pasta do projeto:
echo          .\install.ps1
pause
exit /b 1
