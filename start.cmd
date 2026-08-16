@echo off
REM Launch Blender with RigBridge enabled and already listening for Claude.
REM Optionally pass a .blend to open:  start.cmd "C:\path\to\rig.blend"
REM Close the Blender window to stop it, or run stop.cmd.

setlocal
REM Newest first. 5.2 lives under the user profile because it was unpacked from
REM the MSI rather than installed (installing to Program Files needs admin).
set "BLENDER=C:\Users\%USERNAME%\Blender52\Blender Foundation\Blender 5.2\blender.exe"
if not exist "%BLENDER%" set "BLENDER=C:\Program Files\Blender Foundation\Blender 5.2\blender.exe"
if not exist "%BLENDER%" set "BLENDER=C:\Program Files\Blender Foundation\Blender 4.1\blender.exe"

if not exist "%BLENDER%" (
    echo Could not find Blender. Edit start.cmd and point BLENDER at your install.
    exit /b 1
)

echo Starting %BLENDER%
if "%~1"=="" (
    start "" "%BLENDER%" --python "%~dp0bootstrap.py"
) else (
    start "" "%BLENDER%" "%~1" --python "%~dp0bootstrap.py"
)
echo.
echo The RigBridge tab is in the 3D viewport sidebar (press N).
echo Claude reaches it on 127.0.0.1:8971.
endlocal
