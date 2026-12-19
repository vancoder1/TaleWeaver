import json
import os
from typing import Any, Dict

from loguru import logger

DEFAULTS_PATH = 'config/config.json'
# Everything changed in the UI goes here, it's git-ignored so keys never get pushed
SETTINGS_PATH = 'config/settings.json'


class Config:
    def __init__(self, defaults_path: str = DEFAULTS_PATH, settings_path: str = SETTINGS_PATH):
        self.settings_path = settings_path
        self.defaults = self._read(defaults_path)
        self.settings = self._read(settings_path) if os.path.exists(settings_path) else {}

    def _read(self, path: str) -> Dict[str, Any]:
        try:
            with open(path, 'r', encoding='utf-8') as f:
                return json.load(f)
        except json.JSONDecodeError as e:
            logger.error(f"Failed to read {path}: {e}")
            raise

    def get(self, key: str) -> Any:
        try:
            return _find(self.settings, key)
        except KeyError:
            return _find(self.defaults, key)

    def set(self, key: str, value: Any) -> None:
        *parents, last = key.split('.')
        section = self.settings
        for part in parents:
            section = section.setdefault(part, {})
        section[last] = value
        with open(self.settings_path, 'w', encoding='utf-8') as f:
            json.dump(self.settings, f, indent=4, ensure_ascii=False)


def _find(data: Dict[str, Any], key: str) -> Any:
    for part in key.split('.'):
        data = data[part]
    return data
