@echo off
rem Step 3 of docs\agents\door-sequence-plan.md: without arguments it only previews the spend.
cd /d "%~dp0..\.."
"%USERPROFILE%\py311\python.exe" scripts\street_step3.py %*
pause
