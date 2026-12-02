@echo off
rem Runs Stage 1 of docs/agents/street-reading-plan.md on 402 with a local model: starts llama-server, smoke test, reader evaluation.
cd /d "%~dp0..\.."
"%USERPROFILE%\py311\python.exe" scripts\street_stage1_local.py %*
pause
