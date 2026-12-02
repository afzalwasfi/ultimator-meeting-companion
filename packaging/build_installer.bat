@echo off
rem Builds output\Ultimator Meeting Companion Setup.exe (standalone: Python + models included).
rem Needs: the project's .venv (run "Start Ultimator Meeting Companion.bat" once) and Inno Setup 6
rem (winget install JRSoftware.InnoSetup).
cd /d "%~dp0"
set "PY=..\.venv\Scripts\python.exe"
if not exist "%PY%" (
  echo Run "Start Ultimator Meeting Companion.bat" once first to create the Python environment.
  goto :err
)
echo [1/4] Installing PyInstaller...
"%PY%" -m pip install --quiet pyinstaller || goto :err
echo [2/4] Collecting speech + memory models...
"%PY%" collect_models.py || goto :err
echo [3/4] Building the standalone app (a few minutes)...
"%PY%" -m PyInstaller ultimator.spec --noconfirm --clean --distpath dist --workpath build --log-level WARN || goto :err
echo [4/4] Building the installer (a few minutes)...
set "ISCC=%LOCALAPPDATA%\Programs\Inno Setup 6\ISCC.exe"
if not exist "%ISCC%" set "ISCC=%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe"
if not exist "%ISCC%" (
  echo Inno Setup 6 not found. Install it with: winget install JRSoftware.InnoSetup
  goto :err
)
"%ISCC%" /Q installer.iss || goto :err
echo.
echo Done: %~dp0output\Ultimator Meeting Companion Setup.exe
exit /b 0
:err
echo Build failed.
pause
exit /b 1
