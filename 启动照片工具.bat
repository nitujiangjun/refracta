@echo off
rem Double-click to launch the photo picker GUI.
cd /d "%~dp0"

where pythonw >nul 2>nul
if errorlevel 1 (
    echo pythonw not found.
    echo Install Python 3.10+ and run: pip install -e .
    pause
    exit /b 1
)

start "" pythonw -m photo_tool.gui
exit /b 0
