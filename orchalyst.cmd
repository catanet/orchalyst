@echo off
setlocal DisableDelayedExpansion
set "APP=%~dp0orchalyst.pyz"
if not exist "%APP%" set "APP=%USERPROFILE%\.orchalyst\orchalyst.pyz"
if not exist "%APP%" (
  echo Place orchalyst.pyz next to this launcher. 1>&2
  exit /b 2
)
set "PY="
set "PY_ARGS="
rem Locate Python on PATH for a standalone release.
for %%P in (py.exe python3.15.exe python3.14.exe python3.13.exe python3.12.exe python3.11.exe python3.10.exe python.exe python3.exe) do (
  if not defined PY if not "%%~$PATH:P"=="" (
    set "PY=%%~$PATH:P"
    if /i "%%P"=="py.exe" set "PY_ARGS=-3"
  )
)
if not defined PY (
  echo Install Python 3.10 or later and add it to PATH. 1>&2
  exit /b 2
)
"%PY%" %PY_ARGS% -I -S -B "%APP%" %*
exit /b %errorlevel%
