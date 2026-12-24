#!/usr/bin/env bash

# Go to the folder of this script
cd "$(dirname "$0")" || exit 1

# Find uv, it can be on PATH or in ~/.local/bin
export PATH="$PATH:$HOME/.local/bin"
if ! command -v uv >/dev/null 2>&1; then
    echo "uv is not installed, installing it for your user"
    export UV_NO_MODIFY_PATH=1
    if command -v curl >/dev/null 2>&1; then
        curl -LsSf https://astral.sh/uv/install.sh | sh
    elif command -v wget >/dev/null 2>&1; then
        wget -qO- https://astral.sh/uv/install.sh | sh
    else
        echo "Neither curl nor wget is installed. Please install one of them and run this script again."
        exit 1
    fi
    if ! command -v uv >/dev/null 2>&1; then
        echo "Failed to install uv. See https://docs.astral.sh/uv/getting-started/installation/ to install it yourself."
        exit 1
    fi
fi

# Create the environment, uv downloads Python 3.13 if it's missing
# One from another PC or a removed Python doesn't run anymore, so it's made again
if ! .venv/bin/python -c "" >/dev/null 2>&1; then
    echo "Creating the environment with Python 3.13"
    uv venv --python 3.13 --clear .venv || { echo "Failed to create the environment."; exit 1; }
fi

# Install requirements, this is quick when nothing changed
if [ ! -f requirements.txt ]; then
    echo "requirements.txt not found."
    exit 1
fi
echo "Installing requirements from requirements.txt"
uv pip install --python .venv/bin/python -r requirements.txt || { echo "Failed to install requirements."; exit 1; }

# Download the offline model if Ollama is installed, an online provider doesn't need it
PROVIDER=$(.venv/bin/python -c "from taleweaver.config import Config; print(Config().get('ai_settings.provider'))")
if [ -n "$PROVIDER" ] && [ "$PROVIDER" != "Ollama" ]; then
    echo "Playing with $PROVIDER"
elif command -v ollama >/dev/null 2>&1; then
    OLLAMA_MODEL=$(.venv/bin/python -c "from taleweaver.config import Config; print(Config().get('ai_settings.providers.Ollama.model'))")
    if [ -z "$OLLAMA_MODEL" ]; then
        echo "Failed to read the offline model from config/config.json."
    elif ! ollama list >/dev/null 2>&1; then
        echo "Ollama isn't running. Start it to play offline, or pick an online provider in the settings."
    elif ! ollama show "$OLLAMA_MODEL" >/dev/null 2>&1; then
        echo "Downloading the offline model $OLLAMA_MODEL, this can take a while"
        ollama pull "$OLLAMA_MODEL" || echo "Failed to download $OLLAMA_MODEL. Try again later, or pick an online provider in the settings."
    fi
else
    echo "Ollama is not installed. Get it from https://ollama.com to play offline, or pick an online provider in the settings."
fi

# Run TaleWeaver
echo "Starting TaleWeaver"
exec .venv/bin/python -m taleweaver
