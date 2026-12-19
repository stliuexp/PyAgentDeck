@echo off
rem Starts serve.ps1 for this process only, leaving the machine's execution policy untouched.
rem Close this window (or press Ctrl+C) to stop the server.
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0serve.ps1" %*
