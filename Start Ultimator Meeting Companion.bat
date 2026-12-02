@echo off
cd /d "%~dp0"
if not exist ".venv\Scripts\pythonw.exe" (
  echo First-time setup: creating environment and installing packages...
  "%LOCALAPPDATA%\Programs\Python\Python312\python.exe" -m venv .venv || goto :err
  ".venv\Scripts\python.exe" -m pip install -r requirements.txt || goto :err
)
start "" ".venv\Scripts\pythonw.exe" -m app.main %*
exit /b 0
:err
echo Setup failed. Make sure Python 3.12 is installed.
pause
