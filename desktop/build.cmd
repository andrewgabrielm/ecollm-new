@echo off
rem Build dist\ecolm\ecolm.exe. Requires the root .venv with the desktop extra:
rem   uv venv --python 3.11 .venv
rem   uv sync --locked --extra privacy-model --extra desktop
setlocal
cd /d "%~dp0.."
if not exist ".venv\Scripts\python.exe" (
  echo The project .venv is missing. See the comments at the top of this file.
  exit /b 1
)
pushd frontend
call npm run build || (popd & exit /b 1)
popd
".venv\Scripts\python.exe" -m PyInstaller --noconfirm --clean --distpath dist --workpath build\pyinstaller desktop\ecolm.spec || exit /b 1
echo.
echo Built: %CD%\dist\ecolm\ecolm.exe
