@echo off
rem Opens the Qwen4 tools window (llama.cpp service, OpenCode, Codex) without a console window.
start "" pythonw.exe "%~dp0gui\llama_tools.py" %*
