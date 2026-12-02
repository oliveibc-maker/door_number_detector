@echo off
rem Runs docs/agents/address-lookup-plan.md on 402; asks before any paid capture.
cd /d "%~dp0..\.."
"%USERPROFILE%\py311\python.exe" scripts\windows\address_plan.py %*
pause
