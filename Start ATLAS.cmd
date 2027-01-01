@echo off
rem Starts ATLAS in the background (no console) and opens its window.
cd /d "%~dp0"
start "" ".venv\Scripts\pythonw.exe" -m atlas.app
