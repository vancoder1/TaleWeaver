import json
import os
import re
from dataclasses import asdict, dataclass, field
from typing import Dict, List

# The name becomes a file name, so no slashes, dots or other surprises
STORY_NAME = re.compile(r'[\w -]{1,50}')


@dataclass
class Story:
    name: str
    setting: str
    language: str
    # The story bible, short sentences about the world as it is now
    facts: List[str] = field(default_factory=list)
    # What happened so far, oldest first, the oldest get merged to keep it short
    chapters: List[str] = field(default_factory=list)
    # What the game master sees, in English, only the recent part
    messages: List[Dict[str, str]] = field(default_factory=list)
    # What the player sees, in their language, from the start
    chat: List[Dict[str, str]] = field(default_factory=list)

    def save(self, stories_dir: str) -> None:
        os.makedirs(stories_dir, exist_ok=True)
        with open(_story_path(stories_dir, self.name), 'w', encoding='utf-8') as f:
            json.dump(asdict(self), f, indent=4, ensure_ascii=False)

    @classmethod
    def load(cls, stories_dir: str, name: str) -> 'Story':
        with open(_story_path(stories_dir, name), 'r', encoding='utf-8') as f:
            data = json.load(f)
        # Saves from before the story bible had one summary, it becomes the first chapter
        if 'summary' in data:
            summary = data.pop('summary')
            data['chapters'] = [summary] if summary else []
        return cls(**data)


def is_valid_name(name: str) -> bool:
    return STORY_NAME.fullmatch(name) is not None


def story_exists(stories_dir: str, name: str) -> bool:
    return os.path.exists(_story_path(stories_dir, name))


def list_stories(stories_dir: str) -> List[str]:
    if not os.path.isdir(stories_dir):
        return []
    return sorted(file[:-5] for file in os.listdir(stories_dir) if file.endswith('.json'))


def _story_path(stories_dir: str, name: str) -> str:
    return os.path.join(stories_dir, f"{name}.json")
