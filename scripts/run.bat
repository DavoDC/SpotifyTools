@echo off
for %%I in ("%~dp0..") do set "REPO=%%~fI"
wt.exe -p "Git Bash" -d "%REPO%" "C:\Program Files\Git\bin\bash.exe" --login -i "%REPO:\=/%/scripts/run.sh"
if errorlevel 1 (
  echo [%date% %time%] run FAILED: could not start Windows Terminal ^(wt.exe^)
  cmd /k
  exit /b 1
)
