import json
import os
import threading
import time
from typing import Any, Dict

from loguru import logger

DEFAULTS_PATH = 'config/config.json'
# Everything changed in the UI goes here, it's git-ignored so keys never get pushed
SETTINGS_PATH = 'config/settings.json'
# OneDrive or an antivirus can hold a file for a moment, this waits about a second
SAVE_TRIES = 5
SAVE_WAIT = 0.25
# Two saves at the same moment would take each other's .tmp file
SAVE_LOCK = threading.RLock()


class Config:
    def __init__(self, defaults_path: str = DEFAULTS_PATH, settings_path: str = SETTINGS_PATH):
        self.settings_path = settings_path
        self.defaults = self._read(defaults_path)
        self.settings = self._read_settings(settings_path)

    def _read(self, path: str) -> Dict[str, Any]:
        try:
            # Notepad can add a BOM when the file is edited by hand
            with open(path, 'r', encoding='utf-8-sig') as f:
                return json.load(f)
        except ValueError as e:
            logger.error(f"Failed to read {path}: {e}")
            raise

    def _read_settings(self, path: str) -> Dict[str, Any]:
        if not os.path.exists(path):
            return {}
        try:
            return self._read(path)
        except ValueError:
            # Kept, the API key can still be copied out of it
            os.replace(path, f"{path}.broken")
            logger.error(f"Started with the default settings, the broken ones are in {path}.broken")
            return {}

    def get(self, key: str) -> Any:
        try:
            return _find(self.settings, key)
        except KeyError:
            return _find(self.defaults, key)

    def set(self, key: str, value: Any) -> None:
        *parents, last = key.split('.')
        with SAVE_LOCK:
            section = self.settings
            for part in parents:
                section = section.setdefault(part, {})
            section[last] = value
            write_json(self.settings_path, self.settings)


def write_json(path: str, data: Dict[str, Any]) -> None:
    with SAVE_LOCK:
        # A broken character from an imported file becomes a ?, or every save would fail
        with open(f"{path}.tmp", 'w', encoding='utf-8', errors='replace') as f:
            json.dump(data, f, indent=4, ensure_ascii=False)
            # On disk before the swap, or a power cut can leave the new file empty
            f.flush()
            os.fsync(f.fileno())
        # Swapped in only when it's whole, so a crash never leaves half a file
        for _ in range(SAVE_TRIES - 1):
            try:
                os.replace(f"{path}.tmp", path)
                return
            except PermissionError:
                time.sleep(SAVE_WAIT)
        os.replace(f"{path}.tmp", path)


def _find(data: Dict[str, Any], key: str) -> Any:
    for part in key.split('.'):
        data = data[part]
    return data
