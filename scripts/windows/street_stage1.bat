@echo off
rem Runs Stage 1 of docs/agents/street-reading-plan.md on 402: route and key checks, smoke test, reader evaluation.
cd /d "%~dp0..\.."
"%USERPROFILE%\py311\python.exe" scripts\street_stage1.py %*
pause
