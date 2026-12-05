@echo off
setlocal
"%~dp0..\..\.venv\Scripts\python.exe" "%~dp0..\local_service.py" stop
exit /b %ERRORLEVEL%
