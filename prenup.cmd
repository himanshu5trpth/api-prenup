@echo off
setlocal
set "SCRIPT_DIR=%~dp0"
python "%SCRIPT_DIR%api-prenup\scripts\prenup.py" %*
exit /b %ERRORLEVEL%
