@echo off
setlocal enabledelayedexpansion
if not defined in_subprocess (cmd /k set in_subprocess=y ^& "%~f0" %*) & exit

:: Change to project directory
cd /d "%~dp0"
if errorlevel 1 (
    echo Failed to change to project directory.
    goto end
)

:: The update runs with the environment start_windows.bat makes
.venv\Scripts\python.exe -c "" >nul 2>nul
if errorlevel 1 (
    echo TaleWeaver is not ready yet. Run start_windows.bat first.
    goto end
)

:: Update with git or from GitHub, in one block so cmd reads it all before the update replaces this file
(
    .venv\Scripts\python.exe -m taleweaver.update
    if errorlevel 1 echo Failed to update TaleWeaver.
    pause
    exit /b
)

:end
pause
endlocal
