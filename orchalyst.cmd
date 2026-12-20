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
set "CHECK=import sys; sys.exit(sys.version_info < (3, 10))"
rem Substring syntax fails on an undefined variable, and setlocal keeps this change here.
if not defined PATH set "PATH=;"
set "DIRS=%PATH:"=%"
rem Run each Python on PATH before choosing it. This skips Microsoft Store
rem aliases, which only print an install hint, and versions before 3.10.
for %%D in ("%DIRS:;=" "%") do if not defined PY call :probe "%%~D" py.exe -3
for %%N in (python3.15.exe python3.14.exe python3.13.exe python3.12.exe python3.11.exe python3.10.exe python.exe python3.exe) do (
  for %%D in ("%DIRS:;=" "%") do if not defined PY call :probe "%%~D" %%N
)
if not defined PY (
  echo orchalyst needs Python 3.10 or later, and none was found on PATH. 1>&2
  echo Install it from https://www.python.org/downloads/windows/ and select "Add python.exe to PATH". 1>&2
  echo Microsoft Store aliases and older versions are skipped. 1>&2
  exit /b 2
)
"%PY%" %PY_ARGS% -I -S -B "%APP%" %*
exit /b %errorlevel%

:probe
rem A relative PATH entry would resolve against the current folder, so probe
rem only absolute ones: a drive path or a UNC path.
if "%~1"=="" exit /b 1
set "DIR=%~1"
if not "%DIR:~1,2%"==":\" if not "%DIR:~0,2%"=="\\" exit /b 1
if not exist "%DIR%\%~2" exit /b 1
"%DIR%\%~2" %~3 -I -S -c "%CHECK%" >nul 2>&1 || exit /b 1
set "PY=%DIR%\%~2"
set "PY_ARGS=%~3"
exit /b 0
