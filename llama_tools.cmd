@echo off
rem Opens the PyAgentDeck window without a console window.
setlocal
set "PYW=pythonw.exe"
if exist "%LOCALAPPDATA%\Programs\Python\Python313\pythonw.exe" set "PYW=%LOCALAPPDATA%\Programs\Python\Python313\pythonw.exe"
if exist "%~dp0runtime\pythonw.exe" set "PYW=%~dp0runtime\pythonw.exe"
start "" "%PYW%" "%~dp0gui\llama_tools.py" %*
endlocal
