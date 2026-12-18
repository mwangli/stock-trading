@echo off
setlocal
set "BASH="
for /f "delims=" %%G in ('where git.exe 2^>nul') do if not defined BASH if exist "%%~dpG..\bin\bash.exe" set "BASH=%%~dpG..\bin\bash.exe"
if not defined BASH if exist "%ProgramFiles%\Git\bin\bash.exe" set "BASH=%ProgramFiles%\Git\bin\bash.exe"
if not defined BASH (
  echo Git Bash not found. Install Git for Windows and try again.
  pause
  exit /b 1
)
"%BASH%" "%~dp0deploy\deploy.sh"
set "RESULT=%ERRORLEVEL%"
if not "%RESULT%"=="0" echo Deployment failed with exit code %RESULT%.
if "%RESULT%"=="0" echo Deployment completed.
pause
exit /b %RESULT%
