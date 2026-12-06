@echo off
rem Starts SeizuCutter. On the first start uv is installed if it is missing,
rem then uv downloads Python and all packages (this takes a few minutes once).
cd /d "%~dp0"
set "UV=uv"
where uv >nul 2>nul
if errorlevel 1 set "UV=%USERPROFILE%\.local\bin\uv.exe"
if not "%UV%"=="uv" if not exist "%UV%" (
    echo uv is not installed yet, installing it now ...
    powershell -NoProfile -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
)
if not "%UV%"=="uv" if not exist "%UV%" (
    echo uv could not be installed. See README.md, section Installation.
    pause
    exit /b 1
)
"%UV%" run seizucutter %*
if errorlevel 1 pause
