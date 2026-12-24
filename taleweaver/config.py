import copy
import json
import os
import threading
import time
from typing import Any, Dict, Optional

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
        # Where a settings.json that can't be read goes, so its API key isn't lost
        self.broken_path: Optional[str] = None
        self.broken_moved = False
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
            settings = self._read(path)
        except ValueError:
            settings = None
        if _has_sections(settings, self.defaults):
            return settings
        logger.error(f"Failed to use {path}, starting with the default settings")
        self.broken_path = f"{path}.broken-{time.strftime('%Y%m%d-%H%M%S')}"
        return {}

    def get(self, key: str) -> Any:
        try:
            return _find(self.settings, key)
        except KeyError:
            return _find(self.defaults, key)

    def set(self, key: str, value: Any) -> None:
        *parents, last = key.split('.')
        with SAVE_LOCK:
            # Only now, the start script reads the settings before the game does
            if self.broken_path and not self.broken_moved:
                replace_file(self.settings_path, self.broken_path)
                self.broken_moved = True
            settings = copy.deepcopy(self.settings)
            section = settings
            for part in parents:
                section = section.setdefault(part, {})
            section[last] = value
            write_json(self.settings_path, settings)
            # Only now, or trying again after a failed save would find nothing to save
            self.settings = settings


def write_json(path: str, data: Dict[str, Any]) -> None:
    with SAVE_LOCK:
        # A broken character from an imported file becomes a ?, or every save would fail
        with open(f"{path}.tmp", 'w', encoding='utf-8', errors='replace') as f:
            json.dump(data, f, indent=4, ensure_ascii=False)
            # On disk before the swap, or a power cut can leave the new file empty
            f.flush()
            os.fsync(f.fileno())
        # Swapped in only when it's whole, so a crash never leaves half a file
        replace_file(f"{path}.tmp", path)


def replace_file(path: str, new_path: str) -> None:
    for _ in range(SAVE_TRIES - 1):
        try:
            os.replace(path, new_path)
            return
        except PermissionError:
            time.sleep(SAVE_WAIT)
    os.replace(path, new_path)


def _has_sections(settings: Any, defaults: Dict[str, Any]) -> bool:
    # A section that isn't one, like "ai_settings": null, would stop the game at every start
    return isinstance(settings, dict) and all(_has_sections(settings[key], section) for key, section in defaults.items()
                                              if key in settings and isinstance(section, dict))


def _find(data: Dict[str, Any], key: str) -> Any:
    for part in key.split('.'):
        data = data[part]
    return data
