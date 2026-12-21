import json
import os
import re
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List

# The name becomes a file name, so no slashes, dots or other surprises
STORY_NAME = re.compile(r'[\w -]{1,50}')


@dataclass
class Story:
    name: str
    setting: str
    language: str
    # Who the player plays, kept with the story so other characters don't mix in
    character: Dict[str, str] = field(default_factory=dict)
    # The player's own note for the game master, sent with every turn
    note: str = ''
    # World notes, each with the words that bring it up: {"keys": [...], "text": "..."}
    lore: List[Dict[str, Any]] = field(default_factory=list)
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
        path = _story_path(stories_dir, self.name)
        # Write next to it and swap, so the Library never reads a half-written save
        with open(f"{path}.tmp", 'w', encoding='utf-8') as f:
            json.dump(asdict(self), f, indent=4, ensure_ascii=False)
        os.replace(f"{path}.tmp", path)

    @classmethod
    def load(cls, stories_dir: str, name: str) -> 'Story':
        story = cls.read(_story_path(stories_dir, name))
        # A copy made by hand still has the old name inside, and saves go by the name
        story.name = name
        return story

    @classmethod
    def read(cls, path: str) -> 'Story':
        with open(path, 'r', encoding='utf-8') as f:
            return cls.from_dict(json.load(f))

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> 'Story':
        # Saves from before the story bible had one summary, it becomes the first chapter
        if 'summary' in data:
            summary = data.pop('summary')
            data['chapters'] = [summary] if summary else []
        return cls(**data)


def lore_entry(keys: List[str], text: str) -> Dict[str, Any]:
    return {'keys': [key.strip() for key in keys if key.strip()], 'text': text.strip()}


def is_valid_name(name: str) -> bool:
    return STORY_NAME.fullmatch(name) is not None


def story_exists(stories_dir: str, name: str) -> bool:
    return os.path.exists(_story_path(stories_dir, name))


def list_stories(stories_dir: str) -> List[str]:
    if not os.path.isdir(stories_dir):
        return []
    names = [file[:-5] for file in os.listdir(stories_dir) if file.endswith('.json')]
    # The last played first, every turn saves the file
    return sorted(names, key=lambda name: last_played(stories_dir, name), reverse=True)


def last_played(stories_dir: str, name: str) -> float:
    return os.path.getmtime(_story_path(stories_dir, name))


def story_file(stories_dir: str, name: str) -> str:
    return _story_path(stories_dir, name)


def free_name(stories_dir: str, name: str) -> str:
    # Cut first, so the number still fits in the 50 letters
    name = name[:44].strip()
    taken = name
    number = 2
    while story_exists(stories_dir, taken):
        taken = f"{name} {number}"
        number += 1
    return taken


def trash_story(stories_dir: str, trash_dir: str, name: str) -> None:
    os.makedirs(trash_dir, exist_ok=True)
    os.replace(_story_path(stories_dir, name), _story_path(trash_dir, free_name(trash_dir, name)))


def _story_path(stories_dir: str, name: str) -> str:
    return os.path.join(stories_dir, f"{name}.json")
