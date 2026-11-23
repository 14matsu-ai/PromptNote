@echo off
setlocal EnableExtensions DisableDelayedExpansion
pushd "%~dp0" || exit /b 1

set "PROMPTNOTE_PYTHON_ARGS="
set "PROMPTNOTE_PROBE=import sys, PySide6; sys.exit(sys.version_info < (3, 11))"
for %%I in (
    "%~dp0.venv\Scripts\python.exe"
    "%LOCALAPPDATA%\Programs\Python\Python311\python.exe"
    "%USERPROFILE%\AppData\Local\Programs\Python\Python311\python.exe"
) do (
    if exist "%%~I" (
        "%%~I" -c "%PROMPTNOTE_PROBE%" >nul 2>&1
        if not errorlevel 1 (
            set "PROMPTNOTE_PYTHON=%%~I"
            goto launch
        )
    )
)

set "PROMPTNOTE_PYTHON=py"
set "PROMPTNOTE_PYTHON_ARGS=-3.11"
py -3.11 -c "%PROMPTNOTE_PROBE%" >nul 2>&1
if not errorlevel 1 goto launch

set "PROMPTNOTE_PYTHON=python"
set "PROMPTNOTE_PYTHON_ARGS="
python -c "%PROMPTNOTE_PROBE%" >nul 2>&1
if not errorlevel 1 goto launch

echo PromptNote requires Python 3.11 or later with PySide6.
echo Follow the setup instructions in README.md and try again.
set "PROMPTNOTE_STATUS=1"
goto failed

:launch
"%PROMPTNOTE_PYTHON%" %PROMPTNOTE_PYTHON_ARGS% -m promptnote %*
set "PROMPTNOTE_STATUS=%ERRORLEVEL%"
if "%PROMPTNOTE_STATUS%"=="0" goto finish

:failed
if "%~1"=="" pause

:finish
popd
exit /b %PROMPTNOTE_STATUS%
