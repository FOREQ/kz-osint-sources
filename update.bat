@echo off
setlocal enabledelayedexpansion
(
  set "KZ_OSINT_DIR=%~dp0"
  copy /Y "%~dp0setup.ps1" "%TEMP%\kz-osint-update.ps1" >nul
  powershell -NoProfile -ExecutionPolicy Bypass -File "%TEMP%\kz-osint-update.ps1"
  set "UPD_RC=!ERRORLEVEL!"
  del /Q "%TEMP%\kz-osint-update.ps1" >nul 2>&1
  echo.
  pause
  exit /b !UPD_RC!
)
