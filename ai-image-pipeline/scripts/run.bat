@echo off
setlocal
cd /d "%~dp0.."

if exist "%USERPROFILE%\.config\ai-image-pipeline\env" (
  for /f "usebackq tokens=1,* delims==" %%A in ("%USERPROFILE%\.config\ai-image-pipeline\env") do (
    set "%%A=%%B"
  )
)

if defined PYTHON (
  "%PYTHON%" -m app serve %*
) else (
  py -3.11 -m app serve %*
)
