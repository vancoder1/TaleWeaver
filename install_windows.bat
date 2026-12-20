@echo off
setlocal enabledelayedexpansion
if not defined in_subprocess (cmd /k set in_subprocess=y ^& %0 %*) & exit

:: Ensure Miniconda/Anaconda is installed and conda is in PATH
where conda >nul 2>nul
if errorlevel 1 (
    echo Conda is not installed or not found in PATH. Please install Miniconda/Anaconda and ensure conda is in your PATH.
    goto end
)

:: Define environment name and Python version
set ENV_NAME=taleweaver
set PYTHON_VERSION=3.13.18

:: Deactivate any active conda environment
call conda deactivate

:: Check if the environment already exists
call conda env list | findstr /C:"%ENV_NAME%" >nul
if %errorlevel% neq 0 (
    echo Creating conda environment %ENV_NAME% with Python %PYTHON_VERSION%
    call conda create -y -n %ENV_NAME% python=%PYTHON_VERSION%
) else (
    echo Conda environment %ENV_NAME% already exists.
)

:: Activate the conda environment
call conda activate %ENV_NAME%
if %errorlevel% neq 0 (
    echo Failed to activate conda environment %ENV_NAME%.
    goto end
)

:: Install requirements
if exist requirements.txt (
    echo Installing requirements from requirements.txt
    pip install -r requirements.txt
) else (
    echo requirements.txt not found.
    goto end
)

:: Download the offline model if Ollama is installed
where ollama >nul 2>nul
if errorlevel 1 (
    echo Ollama is not installed. Get it from https://ollama.com to play offline, or pick an online provider in Game master.
    goto run
)
for /f "delims=" %%m in ('python -c "from taleweaver.config import Config; print(Config().get('ai_settings.providers.Ollama.model'))"') do set OLLAMA_MODEL=%%m
if not defined OLLAMA_MODEL (
    echo Failed to read the offline model from config\config.json.
    goto run
)
echo Downloading the offline model %OLLAMA_MODEL%, this can take a while
ollama pull %OLLAMA_MODEL%
if errorlevel 1 (
    echo Failed to download %OLLAMA_MODEL%. Make sure Ollama is running, or pick an online provider in Game master.
)

:run
:: Run TaleWeaver
if exist taleweaver\__main__.py (
    echo Starting TaleWeaver
    python -m taleweaver
) else (
    echo taleweaver folder not found.
    goto end
)

:: Deactivate conda environment before exit
call conda deactivate

:end
pause
endlocal