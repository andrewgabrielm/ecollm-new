@echo off
rem Build the exe (desktop\build.cmd), then the installer:
rem   dist\installer\ecolm-setup-<version>.exe
rem Requires Inno Setup 6 (winget install JRSoftware.InnoSetup --scope user).
setlocal
cd /d "%~dp0.."
set "ISCC=%LOCALAPPDATA%\Programs\Inno Setup 6\ISCC.exe"
if not exist "%ISCC%" set "ISCC=%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe"
if not exist "%ISCC%" (
  echo Inno Setup 6 was not found. Install it with:
  echo   winget install --id JRSoftware.InnoSetup -e --scope user
  exit /b 1
)
for /f "tokens=2 delims== " %%v in ('findstr /b /c:"version = " pyproject.toml') do set "VERSION=%%~v"
if "%SKIP_EXE%"=="" call "%~dp0build.cmd" || exit /b 1
"%ISCC%" /Q /DAppVersion=%VERSION% "%~dp0installer.iss" || exit /b 1
echo.
echo Installer: %CD%\dist\installer\ecolm-setup-%VERSION%.exe
