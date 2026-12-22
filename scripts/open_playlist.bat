@echo off
echo [%date% %time%] open_playlist start
echo.
cd /d "%~dp0..\src"
if errorlevel 1 (
  echo [%date% %time%] open_playlist FAILED: cannot cd to src
  cmd /k
  exit /b 1
)
python -m spotify_tools.open_playlist
set "RC=%ERRORLEVEL%"
if not "%RC%"=="0" (
  echo [%date% %time%] open_playlist FAILED with exit code %RC%
  cmd /k
  exit /b %RC%
)
echo.
echo [%date% %time%] open_playlist done
cmd /k
