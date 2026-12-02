@echo off
rem Copies a local model to 402 with resume; see scripts\copy_model.py.
cd /d "%~dp0..\.."
"%USERPROFILE%\py311\python.exe" scripts\copy_model.py %*
pause
