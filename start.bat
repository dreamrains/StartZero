@echo off
setlocal
set "PYTHONUTF8=1"

if not exist "%~dp0.venv\Scripts\python.exe" (
    >&2 echo Data Kratos cannot start: missing "%~dp0.venv\Scripts\python.exe".
    exit /b 1
)

if exist "%~dp0.env" (
    "%~dp0.venv\Scripts\python.exe" -m data_kratos --env-file "%~dp0.env" serve --open-browser %*
) else (
    "%~dp0.venv\Scripts\python.exe" -m data_kratos serve --open-browser %*
)
exit /b %errorlevel%
