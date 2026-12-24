@echo off
setlocal enabledelayedexpansion
if not defined in_subprocess (cmd /k set in_subprocess=y ^& "%~f0" %*) & exit

:: Change to project directory
cd /d "%~dp0"
if errorlevel 1 (
    echo Failed to change to project directory.
    goto end
)

:: Find uv, it can be on PATH or in the user's .local\bin
set "PATH=%PATH%;%USERPROFILE%\.local\bin"
where uv >nul 2>nul
if errorlevel 1 (
    echo uv is not installed, installing it for your user
    set UV_NO_MODIFY_PATH=1
    powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
)
where uv >nul 2>nul
if errorlevel 1 (
    echo Failed to install uv. See https://docs.astral.sh/uv/getting-started/installation/ to install it yourself.
    goto end
)

:: Create the environment, uv downloads Python 3.13 if it's missing
:: One from another PC or a removed Python doesn't run anymore, so it's made again
.venv\Scripts\python.exe -c "" >nul 2>nul
if errorlevel 1 (
    echo Creating the environment with Python 3.13
    uv venv --python 3.13 --clear .venv
    if errorlevel 1 (
        echo Failed to create the environment.
        goto end
    )
)

:: Install requirements, this is quick when nothing changed
if not exist requirements.txt (
    echo requirements.txt not found.
    goto end
)
echo Installing requirements from requirements.txt
uv pip install --python .venv\Scripts\python.exe -r requirements.txt
if errorlevel 1 (
    echo Failed to install requirements.
    goto end
)

:: An online provider doesn't need the offline model
for /f "delims=" %%p in ('.venv\Scripts\python.exe -c "from taleweaver.config import Config; print(Config().get('ai_settings.provider'))"') do set PROVIDER=%%p
if defined PROVIDER if not "%PROVIDER%"=="Ollama" (
    echo Playing with %PROVIDER%
    goto run
)

:: Download the offline model if Ollama is installed
where ollama >nul 2>nul
if errorlevel 1 (
    echo Ollama is not installed. Get it from https://ollama.com to play offline, or pick an online provider in the settings.
    goto run
)
for /f "delims=" %%m in ('.venv\Scripts\python.exe -c "from taleweaver.config import Config; print(Config().get('ai_settings.providers.Ollama.model'))"') do set OLLAMA_MODEL=%%m
if not defined OLLAMA_MODEL (
    echo Failed to read the offline model from config\config.json.
    goto run
)
ollama list >nul 2>nul
if errorlevel 1 (
    echo Ollama isn't running. Start it to play offline, or pick an online provider in the settings.
    goto run
)
ollama show %OLLAMA_MODEL% >nul 2>nul
if not errorlevel 1 goto run
echo Downloading the offline model %OLLAMA_MODEL%, this can take a while
ollama pull %OLLAMA_MODEL%
if errorlevel 1 (
    echo Failed to download %OLLAMA_MODEL%. Try again later, or pick an online provider in the settings.
)

:run
:: Run TaleWeaver
echo Starting TaleWeaver
.venv\Scripts\python.exe -m taleweaver

:end
pause
endlocal
