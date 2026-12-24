import base64
import io
import json
import re
import struct
import zipfile
import zlib
from typing import Any, Dict, List, Tuple

from taleweaver.story import COMMAS, Story, lore_entry

PNG_SIGNATURE = b'\x89PNG\r\n\x1a\n'
# A card's text is a few hundred kilobytes at most, this keeps out a zip bomb
MAX_TEXT_BYTES = 8 * 1024 * 1024
# V3 cards keep the newer card in ccv3 and an older copy in chara
CARD_CHUNKS = ('ccv3', 'chara')
NOVELAI_CHUNK = 'naidata'
CHARX_CARD = 'card.json'
# Older cards wrote <USER> and <BOT> before {{user}} and {{char}}
PLAYER_MACRO = re.compile(r'\{\{user\}\}|<user>', re.IGNORECASE)
CARD_CHARACTER_MACRO = re.compile(r'\{\{char\}\}|<bot>', re.IGNORECASE)
COMMENT_MACRO = re.compile(r'\{\{//.*?\}\}', re.DOTALL)
# What a broken or wrong file can raise on the way, all of it means "can't read this"
READ_ERRORS = (ValueError, TypeError, KeyError, IndexError, RuntimeError, zlib.error, zipfile.BadZipFile, struct.error)


def read_story(data: bytes, file_name: str, player_name: str) -> Story:
    if data.startswith(PNG_SIGNATURE) or zipfile.is_zipfile(io.BytesIO(data)):
        return _card_story(read_card(data), player_name)
    text = data.decode('utf-8-sig')
    # Not splitlines(), it also breaks at rare characters a message can have inside
    lines = [line for line in text.split('\n') if line.strip()]
    # A SillyTavern chat is one JSON object a line, everything else is one JSON object
    if len(lines) > 1 and _is_chat_line(lines[-1]):
        return _chat_story(lines, file_name)
    value = json.loads(text)
    if not isinstance(value, dict):
        raise ValueError('Not a story')
    if 'setting' in value and 'language' in value:
        return Story.from_dict(value)
    if _is_card(value):
        return _card_story(_card_fields(value), player_name)
    if 'scenarioVersion' in value:
        return _novelai_story(value, file_name)
    if 'prompt' in value or 'savedsettings' in value:
        return _kobold_story(value, file_name)
    raise ValueError('Not a story')


def read_card(data: bytes) -> Dict[str, Any]:
    if data.startswith(PNG_SIGNATURE):
        texts = read_png_texts(data)
        chunk = next((texts[key] for key in CARD_CHUNKS if key in texts), None)
        if chunk is None:
            raise ValueError('No card in this picture')
        return _card_fields(json.loads(base64.b64decode(chunk).decode('utf-8')))
    if zipfile.is_zipfile(io.BytesIO(data)):
        return _card_fields(json.loads(_charx_card(data)))
    return _card_fields(json.loads(data.decode('utf-8-sig')))


def read_lore(data: bytes) -> List[Dict[str, Any]]:
    if data.startswith(PNG_SIGNATURE):
        texts = read_png_texts(data)
        if NOVELAI_CHUNK in texts:
            return _book_lore(json.loads(base64.b64decode(texts[NOVELAI_CHUNK]).decode('utf-8')))
        return read_card(data)['lore']
    if zipfile.is_zipfile(io.BytesIO(data)):
        return read_card(data)['lore']
    value = json.loads(data.decode('utf-8-sig'))
    if isinstance(value, dict) and _is_card(value):
        return _card_fields(value)['lore']
    return _book_lore(value)


def character_card(name: str, backstory: str) -> Dict[str, Any]:
    # Every V2 field, other apps expect them all even when empty
    return {
        'spec': 'chara_card_v2',
        'spec_version': '2.0',
        'data': {
            'name': name, 'description': backstory, 'personality': '', 'scenario': '', 'first_mes': '', 'mes_example': '',
            'creator_notes': 'Made in TaleWeaver', 'system_prompt': '', 'post_history_instructions': '',
            'alternate_greetings': [], 'tags': [], 'creator': '', 'character_version': '', 'extensions': {},
        },
    }


def write_card(png: bytes, card: Dict[str, Any]) -> bytes:
    if not png.startswith(PNG_SIGNATURE):
        raise ValueError('Not a PNG')
    kept = [chunk for kind, body, chunk in _png_chunks(png) if not (kind == b'tEXt' and _text_key(body) in CARD_CHUNKS)]
    v3 = {**card, 'spec': 'chara_card_v3', 'spec_version': '3.0', 'data': {**card['data'], 'group_only_greetings': []}}
    # SillyTavern writes both, older apps only read chara, newer ones prefer ccv3
    cards = [_png_chunk(b'tEXt', key + b'\0' + base64.b64encode(json.dumps(value, ensure_ascii=False).encode('utf-8')))
             for key, value in [(b'chara', card), (b'ccv3', v3)]]
    # IEND has to stay last
    return PNG_SIGNATURE + b''.join(kept[:-1]) + b''.join(cards) + kept[-1]


def read_png_texts(data: bytes) -> Dict[str, bytes]:
    texts = {}
    for kind, body, _ in _png_chunks(data):
        if kind not in (b'tEXt', b'zTXt', b'iTXt'):
            continue
        key = _text_key(body)
        # Only the chunks a card uses, a picture can hide gigabytes in the others
        if key in CARD_CHUNKS + (NOVELAI_CHUNK,) and key not in texts:
            texts[key] = _png_text(kind, body)
    return texts


def fill_names(text: str, character_name: str, player_name: str) -> str:
    # Only up to the last }}, each unclosed {{// would search to the end again
    head, close, tail = text.rpartition('}}')
    text = COMMENT_MACRO.sub('', head + close) + tail
    text = CARD_CHARACTER_MACRO.sub(lambda _: character_name, text)
    return PLAYER_MACRO.sub(lambda _: player_name, text).strip()


def _png_chunks(data: bytes) -> List[Tuple[bytes, bytes, bytes]]:
    chunks = []
    position = len(PNG_SIGNATURE)
    while position + 8 <= len(data):
        length, kind = struct.unpack('>I4s', data[position:position + 8])
        chunks.append((kind, data[position + 8:position + 8 + length], data[position:position + 12 + length]))
        position += 12 + length
        if kind == b'IEND':
            break
    return chunks


def _png_chunk(kind: bytes, body: bytes) -> bytes:
    return struct.pack('>I', len(body)) + kind + body + struct.pack('>I', zlib.crc32(kind + body))


def _png_text(kind: bytes, body: bytes) -> bytes:
    _, _, text = body.partition(b'\0')
    if kind == b'zTXt':
        text = _inflate(text[1:])
    elif kind == b'iTXt':
        compressed = text[0]
        # Then the compression method, the language and a translated key, none of them needed
        _, _, text = text[2:].partition(b'\0')
        _, _, text = text.partition(b'\0')
        if compressed:
            text = _inflate(text)
    return text


def _text_key(body: bytes) -> str:
    return body.partition(b'\0')[0].decode('latin-1').lower()


def _inflate(data: bytes) -> bytes:
    return zlib.decompressobj().decompress(data, MAX_TEXT_BYTES)


def _charx_card(data: bytes) -> bytes:
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        # Only card.json is read, never the pictures and sounds next to it
        info = archive.getinfo(CHARX_CARD)
        if info.file_size > MAX_TEXT_BYTES:
            raise ValueError('The card is too big')
        return archive.read(info)


def _is_card(value: Dict[str, Any]) -> bool:
    spec = value.get('spec')
    return (isinstance(spec, str) and spec.startswith('chara_card')) or 'char_name' in value or (
        'name' in value and 'first_mes' in value)


def _card_fields(card: Any) -> Dict[str, Any]:
    card = _dict(card)
    # Pygmalion's old export, from before the card specs
    if 'char_name' in card:
        card = {'name': card['char_name'], 'description': card.get('char_persona'), 'scenario': card.get('world_scenario'),
                'first_mes': card.get('char_greeting')}
    data = _dict(card.get('data')) if 'spec' in card else card
    name = _text(data.get('name')).strip()
    if not name:
        raise ValueError('A card needs a name')
    return {
        'name': name,
        'description': _text(data.get('description')),
        'personality': _text(data.get('personality')),
        'scenario': _text(data.get('scenario')),
        'first_mes': _text(data.get('first_mes')),
        'lore': _book_lore(data.get('character_book')),
    }


def _card_story(card: Dict[str, Any], player_name: str) -> Story:
    name = card['name']
    about = f"{name}: {card['description'].strip()}" if card['description'].strip() else ''
    # The card's character is someone in the world, the player keeps their own
    parts = [card['scenario'], about, card['personality']]
    setting = '\n\n'.join(fill_names(part, name, player_name) for part in parts if part.strip())
    opening = fill_names(card['first_mes'], name, player_name)
    lore = [lore_entry(entry['keys'], fill_names(entry['text'], name, player_name)) for entry in card['lore']]
    # A note that was only a comment is empty now
    return Story(name, setting, 'en', lore=[note for note in lore if note['text']], chat=_opening(opening))


def _is_chat_line(line: str) -> bool:
    try:
        message = json.loads(line)
    except ValueError:
        return False
    return isinstance(message, dict) and 'mes' in message and 'name' in message


def _chat_story(lines: List[str], file_name: str) -> Story:
    header = _dict(json.loads(lines[0]))
    name = _text(header.get('character_name'))
    chat = []
    for line in lines:
        message = _dict(json.loads(line))
        if not isinstance(message.get('mes'), str) or message.get('is_system'):
            continue
        chat.append({'role': 'user' if message.get('is_user') else 'assistant', 'content': _shown_swipe(message)})
    # New chats write "unused" in the header, the file name says more then
    return Story(name if name and name != 'unused' else file_name, '', 'en', chat=chat)


def _shown_swipe(message: Dict[str, Any]) -> str:
    swipes = message.get('swipes')
    swipe = message.get('swipe_id')
    if isinstance(swipes, list) and type(swipe) is int and 0 <= swipe < len(swipes) and isinstance(swipes[swipe], str):
        return swipes[swipe]
    return message['mes']


def _novelai_story(scenario: Dict[str, Any], file_name: str) -> Story:
    memory = '\n\n'.join(_text(_dict(part).get('text')) for part in _list(scenario.get('context'))).strip()
    title = _text(scenario.get('title')).strip()
    return Story(title or file_name, memory, 'en', lore=_book_lore(scenario.get('lorebook')),
                 chat=_opening(_text(scenario.get('prompt')).strip()))


def _kobold_story(save: Dict[str, Any], file_name: str) -> Story:
    actions = save.get('actions')
    # KoboldAI United keeps them as {"actions": {"0": ...}}, Lite as a plain list
    if isinstance(actions, dict):
        steps = _dict(actions.get('actions'))
        actions = [steps[key] for key in sorted(steps, key=lambda key: int(key) if key.isdigit() else 0)]
        # Newer ones keep the other tries of each next to it
        actions = [step.get('Selected Text') if isinstance(step, dict) else step for step in actions]
    # Kobold's story is one flowing text, the player's turns are part of it
    text = ''.join(_text(part) for part in [save.get('prompt')] + _list(actions)).strip()
    return Story(file_name, _text(save.get('memory')).strip(), 'en', note=_text(save.get('authorsnote')).strip(),
                 lore=_lore_entries(save.get('worldinfo')), chat=_opening(text))


def _book_lore(book: Any) -> List[Dict[str, Any]]:
    # AI Dungeon's story cards are a bare list
    if isinstance(book, list):
        return _lore_entries(book)
    book = _dict(book)
    # A V3 lorebook and a NovelAI scenario keep the book one level down
    for key in ('data', 'lorebook', 'character_book'):
        if isinstance(book.get(key), dict):
            return _book_lore(book[key])
    return _lore_entries(book.get('entries', book.get('worldinfo')))


def _lore_entries(entries: Any) -> List[Dict[str, Any]]:
    # SillyTavern keys its entries by id, the rest use a list
    if isinstance(entries, dict):
        entries = list(entries.values())
    lore = []
    for entry in _list(entries):
        entry = _dict(entry)
        text = _text(entry.get('content')) or _text(entry.get('text')) or _text(entry.get('value'))
        if not text.strip() or _is_disabled(entry):
            continue
        always = entry.get('constant') is True or entry.get('forceActivation') is True
        note = lore_entry([] if always else _keys(entry.get('keys', entry.get('key'))), text)
        # No words and not "always", other apps never send it either
        if always or note['keys']:
            lore.append(note)
    return lore


def _is_disabled(entry: Dict[str, Any]) -> bool:
    return entry.get('enabled') is False or entry.get('disable') is True or entry.get('widisabled') is True


def _keys(value: Any) -> List[str]:
    # AI Dungeon and Kobold write them as one string with commas, and so does the Memory tab
    keys = [value] if isinstance(value, str) else [key for key in _list(value) if isinstance(key, str)]
    return COMMAS.split(','.join(keys))


def _opening(text: str) -> List[Dict[str, str]]:
    return [{'role': 'assistant', 'content': text}] if text else []


def _text(value: Any) -> str:
    return value if isinstance(value, str) else ''


def _dict(value: Any) -> Dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _list(value: Any) -> List[Any]:
    return value if isinstance(value, list) else []
