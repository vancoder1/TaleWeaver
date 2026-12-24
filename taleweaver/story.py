import json
import ntpath
import os
import re
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List

from taleweaver.config import SAVE_LOCK, write_json

# The name becomes a file name, so no slashes, dots or other surprises
STORY_NAME = re.compile(r'[\w -]{1,50}')
# Between a note's words, Chinese and Japanese keyboards have their own
COMMAS = re.compile('[,，、]')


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
    # The book whose world it's in, empty or {"id": ..., "title": ...}
    book: Dict[str, str] = field(default_factory=dict)
    # The story bible, short sentences about the world as it is now
    facts: List[str] = field(default_factory=list)
    # What happened so far, oldest first, the oldest get merged to keep it short
    chapters: List[str] = field(default_factory=list)
    # What the game master sees, in English, only the recent part
    messages: List[Dict[str, str]] = field(default_factory=list)
    # What the player sees, in their language, translated lines keep their original
    chat: List[Dict[str, Any]] = field(default_factory=list)
    # Every try at the last reply: {"line": from chat, "message": its English}
    versions: List[Dict[str, Any]] = field(default_factory=list)
    # Which of them the story goes on from
    version: int = 0

    def save(self, stories_dir: str) -> None:
        os.makedirs(stories_dir, exist_ok=True)
        # Read inside the lock, so the last save always has the newest story
        with SAVE_LOCK:
            write_json(story_file(stories_dir, self.name), asdict(self))

    @classmethod
    def load(cls, stories_dir: str, name: str) -> 'Story':
        story = cls.read(story_file(stories_dir, name))
        # A copy made by hand still has the old name inside, and saves go by the name
        story.name = name
        return story

    @classmethod
    def read(cls, path: str) -> 'Story':
        # Notepad can add a BOM when a save is edited by hand
        with open(path, 'r', encoding='utf-8-sig') as f:
            return cls.from_dict(json.load(f))

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> 'Story':
        # Saves from before the story bible had one summary, it becomes the first chapter
        if 'summary' in data:
            summary = data.pop('summary')
            data['chapters'] = [summary] if summary else []
        return cls(**data)


def lore_entry(keys: List[str], text: str) -> Dict[str, Any]:
    return {'keys': [_clean(key) for key in keys if key.strip()], 'text': _clean(text)}


def is_valid_name(name: str) -> bool:
    return STORY_NAME.fullmatch(name) is not None


def is_reserved_name(name: str) -> bool:
    # CON and NUL are devices on Windows 10, asked everywhere so a story can move to another PC
    return ntpath.isreserved(name)


def story_exists(stories_dir: str, name: str) -> bool:
    return os.path.exists(story_file(stories_dir, name))


def list_stories(stories_dir: str) -> List[str]:
    if not os.path.isdir(stories_dir):
        return []
    names = [file[:-5] for file in os.listdir(stories_dir) if file.endswith('.json')]
    # The last played first, every turn saves the file
    return sorted(names, key=lambda name: last_played(stories_dir, name), reverse=True)


def last_played(stories_dir: str, name: str) -> float:
    return os.path.getmtime(story_file(stories_dir, name))


def free_name(stories_dir: str, name: str, in_use: str = '') -> str:
    # Cut first, so the number still fits in the 50 letters
    name = name[:44].strip()
    taken = name
    number = 2
    while is_reserved_name(taken) or story_exists(stories_dir, taken) or taken.lower() == in_use.lower():
        taken = f"{name} {number}"
        number += 1
    return taken


def trash_story(stories_dir: str, trash_dir: str, name: str) -> None:
    os.makedirs(trash_dir, exist_ok=True)
    os.replace(story_file(stories_dir, name), story_file(trash_dir, free_name(trash_dir, name)))


def story_file(stories_dir: str, name: str) -> str:
    return os.path.join(stories_dir, f"{name}.json")


def _clean(text: str) -> str:
    # A broken character from another app can't be sent to the AI, it becomes a ?
    return text.encode('utf-8', 'replace').decode('utf-8').strip()
