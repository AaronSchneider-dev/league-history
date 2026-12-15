@echo off
setlocal
set "PYTHON=%~dp0backend\.venv\Scripts\python.exe"
if not exist "%PYTHON%" (
    echo Could not find Python virtualenv at "%PYTHON%".
    exit /b 1
)
set "PYTHONPATH=%~dp0backend"
if "%~1"=="" (
    "%PYTHON%" -m app.riot_import --all
) else if /i "%~1"=="--full" (
    "%PYTHON%" -m app.riot_import --all %*
) else (
    "%PYTHON%" -m app.riot_import %*
)
exit /b %ERRORLEVEL%
