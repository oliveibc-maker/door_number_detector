@echo off
rem Packs the dev capture for the Stage 1 reader test on another machine, without coordinates.
cd /d "%~dp0..\.."
"%USERPROFILE%\py311\python.exe" scripts\export_stage1.py %*
pause
