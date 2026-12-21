import json
import os
from typing import Dict, List, Optional

LOCALES_DIR = os.path.join(os.path.dirname(__file__), 'locales')
FALLBACK = 'en'


class Texts:
    def __init__(self, locales_dir: str = LOCALES_DIR):
        self.locales = self._initialize_locales(locales_dir)

    def _initialize_locales(self, locales_dir: str) -> Dict[str, Dict[str, str]]:
        locales = {}
        for file in os.listdir(locales_dir):
            if file.endswith('.json'):
                with open(os.path.join(locales_dir, file), 'r', encoding='utf-8') as f:
                    locales[file[:-5]] = json.load(f)
        return locales

    def get(self, language: str, key: str, **values: object) -> str:
        # A text missing in a language shows in English rather than not at all
        text = self.locales.get(language, {}).get(key) or self.locales[FALLBACK][key]
        return text.format(**values) if values else text


def pick_language(accept_language: str, codes: List[str]) -> Optional[str]:
    # "ru-RU,ru;q=0.9,en;q=0.8", browsers already list them best first
    for tag in accept_language.split(','):
        tag = tag.split(';')[0].strip().lower()
        for code in codes:
            if tag == code.lower() or tag.split('-')[0] == code.lower().split('-')[0]:
                return code
    return None
