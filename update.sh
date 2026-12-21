#!/usr/bin/env bash

# Go to the folder of this script
cd "$(dirname "$0")" || exit 1

# The update runs with the environment start.sh makes
if [ ! -x .venv/bin/python ]; then
    echo "TaleWeaver is not installed yet. Run start.sh first."
    exit 1
fi

# Update with git or from GitHub
.venv/bin/python -m taleweaver.update
