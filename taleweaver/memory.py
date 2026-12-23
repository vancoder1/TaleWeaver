import json
from typing import Any, Dict, List, Optional, Union

from taleweaver.story import Story
from taleweaver.storyteller import OllamaStoryteller, Storyteller

from loguru import logger

# A confused model can't rewrite the whole story bible in one go
MAX_FACT_CHANGES = 3
MAX_FACTS = 60
# About 1500 tokens, so facts, chapters and recent turns fit Ollama's 16k
MAX_CHAPTERS_CHARS = 6000
# About 750 tokens of world notes a turn, the rest of the story needs the room
MAX_LORE_CHARS = 3000
# Recent enough to still be on the player's mind
LORE_MESSAGES = 4
# Prune well under the cap, so it doesn't happen again on the very next fold
FACTS_AFTER_PRUNE = int(MAX_FACTS * 0.8)
FIRST_FACTS_NOTE = 'There are no facts yet, so also take them from the last chapter.'
FOLD_SCHEMA = {
    'type': 'object',
    'properties': {
        'chapter': {'type': 'string'},
        'add': {'type': 'array', 'items': {'type': 'string'}},
        'change': {'type': 'array', 'items': {
            'type': 'object',
            'properties': {'number': {'type': 'integer'}, 'fact': {'type': 'string'}},
            'required': ['number', 'fact'],
        }},
        'remove': {'type': 'array', 'items': {'type': 'integer'}},
    },
    'required': ['chapter', 'add', 'change', 'remove'],
}
LEAST_SCHEMA = {
    'type': 'object',
    'properties': {'least': {'type': 'array', 'items': {'type': 'integer'}}},
    'required': ['least'],
}
ROLES = {'user': 'Player', 'assistant': 'Game master'}


def fold(storyteller: Union[Storyteller, OllamaStoryteller], prompt: str, story: Story,
         old_messages: List[Dict[str, str]], max_changes: int = MAX_FACT_CHANGES) -> bool:
    answer = _ask_json(storyteller, prompt, fold_request(story, old_messages), FOLD_SCHEMA)
    if not answer or not _is_text(answer.get('chapter')):
        return False
    story.facts = apply_changes(story.facts, answer, max_changes)
    story.chapters.append(answer['chapter'].strip())
    return True


def prune_facts(storyteller: Union[Storyteller, OllamaStoryteller], prompt: str, story: Story) -> None:
    if len(story.facts) <= MAX_FACTS:
        return
    answer = _ask_json(storyteller, prompt, f"Facts:\n{numbered(story.facts)}", LEAST_SCHEMA)
    least = [number for number in _list(answer, 'least') if _is_number(number, story.facts)]
    dropped = set(list(dict.fromkeys(least))[:len(story.facts) - FACTS_AFTER_PRUNE])
    story.facts = [fact for number, fact in enumerate(story.facts, 1) if number not in dropped]
    if len(story.facts) > FACTS_AFTER_PRUNE:
        # Better to lose the oldest facts than to let them outgrow the model's context
        logger.error(f"Failed to pick the facts to drop, dropping the oldest {len(story.facts) - FACTS_AFTER_PRUNE}")
        story.facts = story.facts[-FACTS_AFTER_PRUNE:]


def merge_chapters(storyteller: Union[Storyteller, OllamaStoryteller], prompt: str, story: Story) -> None:
    total = sum(len(chapter) for chapter in story.chapters)
    if total <= MAX_CHAPTERS_CHARS:
        return
    oldest = 0
    taken = 0
    # The oldest half at once, so merging doesn't come back on every fold
    while taken * 2 < total:
        taken += len(story.chapters[oldest])
        oldest += 1
    chapters = '\n\n'.join(story.chapters[:oldest])
    merged = storyteller.tell(prompt, [{'role': 'user', 'content': f"Chapters:\n{chapters}"}])
    # A longer answer would only come back for another merge on the next fold
    if _is_text(merged) and len(merged.strip()) < taken and not storyteller.cut_off:
        story.chapters = [merged.strip()] + story.chapters[oldest:]


def fold_request(story: Story, old_messages: List[Dict[str, str]]) -> str:
    last_chapter = story.chapters[-1] if story.chapters else 'None yet.'
    request = f"Facts:\n{numbered(story.facts)}\n\nLast chapter:\n{last_chapter}\n\nNew events:\n{transcript(old_messages)}"
    # An old save has its whole summary in one chapter and nothing in the facts yet
    if not story.facts and story.chapters:
        request += f"\n\n{FIRST_FACTS_NOTE}"
    return request


def apply_changes(facts: List[str], changes: Dict[str, Any], max_changes: int = MAX_FACT_CHANGES) -> List[str]:
    facts = list(facts)
    changed = set()
    valid_changes = [change for change in _list(changes, 'change')
                     if isinstance(change, dict) and _is_number(change.get('number'), facts) and _is_text(change.get('fact'))]
    for change in valid_changes[:max_changes]:
        facts[change['number'] - 1] = change['fact'].strip()
        changed.add(change['number'])
    # A fact that was just changed stays, even if the model also asked to remove it
    removed = [number for number in _list(changes, 'remove') if _is_number(number, facts) and number not in changed]
    removed = set(list(dict.fromkeys(removed))[:max_changes])
    facts = [fact for number, fact in enumerate(facts, 1) if number not in removed]
    added = list(dict.fromkeys(fact.strip() for fact in _list(changes, 'add') if _is_text(fact) and fact.strip() not in facts))
    # Adding to an empty bible can't break it, and an old save's summary has many facts at once
    return facts + added[:max_changes if facts else MAX_FACTS]


def story_memory(facts: List[str], chapters: List[str]) -> str:
    so_far = f"Story so far: {'\n\n'.join(chapters) or 'It is just starting.'}"
    if not facts:
        return so_far
    facts_list = '\n'.join(f"- {fact}" for fact in facts)
    return f"Story facts:\n{facts_list}\n{so_far}"


def world_notes(lore: List[Dict[str, Any]], messages: List[Dict[str, str]]) -> str:
    # The player's own words come in their language, what the game master reads in English
    recent = ' '.join(message['content'] for message in messages).lower()
    notes = []
    size = 0
    for entry in lore:
        # A note with no words is always sent, like the world's basic rules
        if entry['keys'] and not any(key.lower() in recent for key in entry['keys']):
            continue
        # A long note that doesn't fit still lets the shorter ones after it in
        if size + len(entry['text']) > MAX_LORE_CHARS:
            continue
        size += len(entry['text'])
        notes.append(f"- {entry['text']}")
    return f"World notes:\n{'\n'.join(notes)}\n" if notes else ''


def numbered(facts: List[str]) -> str:
    return '\n'.join(f"{number}. {fact}" for number, fact in enumerate(facts, 1)) or 'None yet.'


def transcript(messages: List[Dict[str, str]]) -> str:
    return '\n'.join(f"{ROLES.get(message['role'], message['role'])}: {message['content']}" for message in messages)


def read_json(text: Optional[str]) -> Optional[Dict[str, Any]]:
    # Models wrap it in ```json, a sentence or a <think> block, so try from every brace
    text = text or ''
    # Not strict, small models leave real line breaks inside the strings
    decoder = json.JSONDecoder(strict=False)
    start = text.find('{')
    while start != -1:
        try:
            return decoder.raw_decode(text, start)[0]
        except json.JSONDecodeError:
            start = text.find('{', start + 1)
    return None


def _ask_json(storyteller: Union[Storyteller, OllamaStoryteller], prompt: str, request: str,
              schema: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    return read_json(storyteller.tell(prompt, [{'role': 'user', 'content': request}], schema))


def _list(answer: Optional[Dict[str, Any]], key: str) -> List[Any]:
    value = (answer or {}).get(key)
    return value if isinstance(value, list) else []


def _is_number(number: Any, facts: List[str]) -> bool:
    # type() and not isinstance(), True and False count as ints otherwise
    return type(number) is int and 1 <= number <= len(facts)


def _is_text(text: Any) -> bool:
    return isinstance(text, str) and bool(text.strip())
