@echo off
REM Close Blender instances started for RigBridge.
REM Blender is asked to close first so it can prompt about unsaved work.

echo Closing Blender...
taskkill /IM blender.exe >nul 2>&1
if errorlevel 1 (
    echo No Blender process was running.
) else (
    echo Sent close request to Blender.
    echo If a save prompt is open, answer it to finish shutting down.
)
