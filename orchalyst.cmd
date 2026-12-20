@echo off
setlocal DisableDelayedExpansion
rem A variable named ERRORLEVEL would hide the exit code that the last line returns.
set "ERRORLEVEL="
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
set "Q=""
setlocal EnableDelayedExpansion
rem Read PATH only through delayed expansion, which never expands its text again,
rem and mark each boundary between entries with a vertical bar, which no folder
rem name can contain.
set "DIRS=!PATH:;=|!"
set "BARE=!PATH:"=!"
if not "!BARE!"=="!PATH!" (
  rem A quoted entry may contain semicolons, so only those outside quotes are
  rem boundaries, and the quotes themselves are dropped.
  set "DIRS="
  set "INQ="
  for /l %%I in (0,1,32767) do (
    set "C=!PATH:~%%I,1!"
    if defined C (
      if "!C!"=="!Q!" (
        if defined INQ (set "INQ=") else set "INQ=1"
      ) else if "!C!"==";" (
        if defined INQ (set "DIRS=!DIRS!;") else set "DIRS=!DIRS!|"
      ) else set "DIRS=!DIRS!!C!"
    )
  )
)
rem Visit PATH in order and, in each folder, py -3 and then the python names
rem below, using the first that runs Python 3.10 or later. This skips Microsoft
rem Store aliases, which only print an install hint, and older versions.
rem PATH text then stays in FOR variables, which cmd never expands a second time.
for %%D in ("!DIRS:|=" "!") do if not defined PY (
  rem The first pass turns delayed expansion off, so folder names keep every
  rem exclamation mark before any entry is used.
  if "!!"=="" endlocal
  rem A relative entry would resolve against the current folder, so probe only
  rem drive paths, with either slash, and UNC paths.
  set "ABS="
  for /f "tokens=1* delims=:" %%A in ("%%~D") do if not "%%~B"=="" (
    set "ABS=1"
    for /f "delims=ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz" %%X in ("%%~A") do set "ABS="
    for /f "tokens=* delims=\/" %%C in ("%%~B") do if "%%~B"=="%%~C" set "ABS="
  )
  for /f "tokens=* delims=\/" %%C in ("%%~D") do (
    if "%%~D"=="\\%%~C" set "ABS=1"
    if "%%~D"=="//%%~C" set "ABS=1"
  )
  if defined ABS for %%N in (py.exe python3.15.exe python3.14.exe python3.13.exe python3.12.exe python3.11.exe python3.10.exe python.exe python3.exe) do (
    if not defined PY for %%F in ("%%~D\%%N") do if exist "%%~F" (
      rem An empty file that is not an app alias cannot run, and Windows may
      rem show a dialog for it, so it is never started.
      set "RUN=1"
      if "%%~zF"=="0" set "RUN="
      for /f "tokens=1* delims=l" %%X in ("x%%~aFx") do if not "%%~Y"=="" set "RUN=1"
      if defined RUN if /i "%%N"=="py.exe" (
        "%%~F" -3 -I -S -c "%CHECK%" <nul >nul 2>&1 && set "PY=%%~F" && set "PY_ARGS=-3"
      ) else (
        "%%~F" -I -S -c "%CHECK%" <nul >nul 2>&1 && set "PY=%%~F"
      )
    )
  )
)
if not defined PY (
  echo orchalyst needs Python 3.10 or later, and none was found on PATH. 1>&2
  echo Install it from https://www.python.org/downloads/windows/ and select "Add python.exe to PATH". 1>&2
  echo Microsoft Store aliases and older versions are skipped. 1>&2
  exit /b 2
)
"%PY%" %PY_ARGS% -I -S -B "%APP%" %*
exit /b %errorlevel%
