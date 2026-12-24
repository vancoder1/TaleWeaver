import glob
import inspect
import json
import os
import random
import re
import shutil
import sqlite3
import tempfile
import threading
import time
from dataclasses import asdict, replace
from typing import Any, Callable, Dict, Iterator, List, Optional, Tuple, Union

import openai
import requests
from deep_translator import GoogleTranslator
from deep_translator.exceptions import InvalidSourceOrTargetLanguage, LanguageNotSupportedException, NotValidLength, RequestError, TooManyRequests, TranslationNotFound

from taleweaver.book_formats import BookError, read_book
from taleweaver.books import add_book, book_exists, book_size, find_passages, list_books, opening, trash_book
from taleweaver.character import PICTURE_ERRORS, Character, character_exists, delete_character, list_characters, picture_path, remove_picture, save_picture
from taleweaver.config import SAVE_LOCK, Config
from taleweaver.formats import PNG_SIGNATURE, READ_ERRORS, character_card, fill_names, read_card, read_lore, read_story, write_card
from taleweaver.memory import LORE_MESSAGES, fold, merge_chapters, prune_facts, story_memory, world_notes
from taleweaver.story import COMMAS, Story, free_name, is_reserved_name, is_valid_name, last_played, list_stories, lore_entry, story_exists, story_file, trash_story
from taleweaver.storyteller import OllamaStoryteller, Storyteller, list_ollama_models, list_online_models
from taleweaver.texts import FALLBACK, Texts, pick_language

from loguru import logger

START_PROMPT = 'Begin the story: tell the main character, as "you", where they are and what is going on around them.'
CONTINUE_PROMPT = 'Continue the story with what the world and the other characters do next.'
QUESTION_PREFIX = 'ai,'
# What a d20 means for the action, by the highest roll that still gets it
ROLLS = {1: 'fails badly and makes things worse', 7: 'fails', 12: 'only works in part or at a cost', 19: 'works', 20: 'works better than hoped'}
OLLAMA = 'Ollama'
# deep-translator has no timeout of its own and can hang on a bad connection
TRANSLATION_TIMEOUT = 20
GOOGLE_ERRORS = (RequestError, TooManyRequests, TranslationNotFound, requests.RequestException, TimeoutError)
TRANSLATION_ERRORS = (*GOOGLE_ERRORS, NotValidLength, UnicodeError, LanguageNotSupportedException, InvalidSourceOrTargetLanguage,
                      openai.APIError)
# Or a long story would wait for a silent Google on every line
GOOGLE_PAUSE = 10 * 60
# A slow PC can take minutes to load the model and translate
MODEL_TIMEOUT = 5 * 60
# Sent along with every line, and an imported card can be pages long
MAX_HERO_CHARS = 500
# Google's address takes about 9 KB, a byte is at most 3 characters in it
TRANSLATION_PIECE_BYTES = 2700
# 65 to 135 KB, more is a whole book that would take minutes of requests
MAX_TRANSLATION_PIECES = 50
# A paragraph, else a sentence with the quotes that close it, else a word
PIECE_ENDS = [re.compile(r'\n'), re.compile(r'[.!?…]["”’*_)\]]*\s|[。！？][」』”）]*'), re.compile(r'\s')]
# Chinese and Japanese sentences have no space between them, the rest do
NO_SPACE_LANGUAGES = ('zh-CN', 'ja')
# A real save is well under a megabyte, this only keeps out the wrong file
MAX_IMPORT_BYTES = 20 * 1024 * 1024
# With pictures inside, the text alone is a few megabytes
MAX_BOOK_BYTES = 100 * 1024 * 1024
# About 750 tokens of the book a turn, less when the story itself needs the space
BOOK_CHARS = (3000, 2000, 1000)
# A whole imported book in one message would go to the game master every turn
MAX_IMPORTED_MESSAGE = 4000
# The two in Settings, both go from 0 to 2 everywhere
REPLY_OPTIONS = ('temperature', 'presence_penalty')
MAX_REPLY_OPTION = 2
# What the AI reads of an imported chat at once, up to 6000 tokens in Russian
MAX_PIECE_CHARS = 12000
# A few minutes of reading, only the later part of a longer chat
MAX_IMPORT_PIECES = 20
# A piece of a chat is much more than the few turns a fold gets while playing
IMPORT_FACT_CHANGES = 10
# Seconds, a free key's limit is often per minute
LIMIT_WAIT = 20
LIMIT_TRIES = 4
EXPORT_PREFIX = 'taleweaver_exports_'
# Old enough that no open TaleWeaver still uses it
OLD_EXPORT_SECONDS = 7 * 24 * 3600
ROLES = ('user', 'assistant')
# Words of a name that are in facts about others too
NOT_NAMES = {'the', 'of', 'a', 'an', 'and', 'sir', 'lady', 'lord', 'old', 'young'}
# Up to the last full sentence, with the quotes or bold that close it
FULL_SENTENCES = re.compile(r'.*[.!?…]["”’*_)\]]*(?=\s|$)', re.DOTALL)


class GameError(Exception):
    pass


class Game:
    def __init__(self, config: Config):
        self.config = config
        self.story: Optional[Story] = None
        # Lines of each story whose Load was cut off, the next one goes on from there
        self.translated: Dict[str, Dict[Tuple[str, str, str], str]] = {}
        self.google_retry_at = 0
        self.texts = Texts()
        # The provider whose saved address can't be used, the page tells the player
        self.bad_address: Optional[str] = None
        self.export_dir = self._initialize_export_dir()
        self.storyteller = self._initialize_storyteller()
        self._add_first_character()

    def _initialize_export_dir(self) -> tempfile.TemporaryDirectory:
        _remove_old_exports()
        # Only this user can read it
        return tempfile.TemporaryDirectory(prefix=EXPORT_PREFIX, ignore_cleanup_errors=True)

    def _add_first_character(self) -> None:
        # Before the character list there was one character in the settings
        if list_characters(self._characters_dir()):
            return
        # The name is a file name now, so D'Artagnan becomes DArtagnan
        name = re.sub(r'[^\w -]', '', self.config.get('character.name')).strip()[:50]
        if is_valid_name(name):
            name = free_name(self._characters_dir(), name)
            Character(name, self.config.get('character.backstory')).save(self._characters_dir())
            self.config.set('character.name', name)

    def _initialize_storyteller(self) -> Union[Storyteller, OllamaStoryteller]:
        # An update can drop the provider the player picked, then it's the default again
        if self.config.get('ai_settings.provider') not in self.providers():
            logger.error(f"Failed to find provider {self.config.get('ai_settings.provider')}, using the default")
            self.config.settings['ai_settings'].pop('provider')
        provider = self.config.get('ai_settings.provider')
        self.bad_address = None if self._has_address(provider) else provider
        if self.bad_address:
            # Not the provider's own server instead, the key can be for another one
            logger.error(f"Failed to use the server address of {provider}, using Ollama")
            provider = OLLAMA
        base_url, api_key, model = self.provider_settings(provider)
        if provider == OLLAMA:
            if not self._has_address(OLLAMA):
                base_url = self._default_address(OLLAMA)
            options = self._provider_setting(provider, 'options')
            reply_tokens = self._provider_setting(provider, 'reply_tokens')
            return OllamaStoryteller(base_url, model, options, {'num_predict': reply_tokens, **self.reply_options(provider)})
        # Each model family turns its thinking off its own way, a model typed in Settings gets nothing
        extra_body = self._provider_setting(provider, 'extra_body').get(model, {})
        return Storyteller(base_url, api_key, model, extra_body, self.reply_options(provider))

    def _has_address(self, provider: str) -> bool:
        base_url = self._provider_setting(provider, 'base_url')
        # Cloudflare's default still has a part to fill in, that's no typo
        return _is_address(base_url) or base_url == self._default_address(provider)

    def _default_address(self, provider: str) -> str:
        return self.config.defaults['ai_settings']['providers'][provider]['base_url']

    def text(self, key: str, **values: object) -> str:
        return self.texts.get(self.interface_language(), key, **values)

    def interface_language(self) -> str:
        # Empty until the player picks one, the browser's language is used then
        return self.config.get('game_options.interface_language') or FALLBACK

    def set_interface_language(self, code: str) -> None:
        if code in self.config.get('game_options.languages').values() and code != self.config.get('game_options.interface_language'):
            self.config.set('game_options.interface_language', code)

    def set_roll_dice(self, roll: bool) -> None:
        self.config.set('game_options.roll_dice', roll)

    def use_browser_language(self, accept_language: str) -> None:
        # Only on the first visit, after that it's the player's pick
        if not self.config.get('game_options.interface_language'):
            codes = list(self.config.get('game_options.languages').values())
            self.set_interface_language(pick_language(accept_language, codes) or FALLBACK)

    def language_name(self, code: str) -> str:
        return next((name for name, language in self.config.get('game_options.languages').items() if language == code), code)

    def providers(self) -> List[str]:
        # From the defaults, settings.json only has the providers the player changed
        return list(self.config.defaults['ai_settings']['providers'])

    def models(self, provider: str) -> List[str]:
        return list(self._provider_setting(provider, 'models'))

    def all_models(self, provider: str) -> List[str]:
        known = self.models(provider)
        base_url, api_key, _ = self.provider_settings(provider)
        if provider != OLLAMA and not self.has_key(provider):
            return known
        if provider == OLLAMA and not self._has_address(OLLAMA):
            base_url = self._default_address(OLLAMA)
        try:
            listed = list_ollama_models(base_url) if provider == OLLAMA else list_online_models(base_url, api_key)
        except (requests.RequestException, UnicodeError) as e:
            # Only its type, the message can have the key in it
            logger.error(f"Failed to list the models of {provider}: {type(e).__name__}")
            return known
        return known + sorted(set(listed) - set(known))

    def model_description(self, provider: str, model: str) -> str:
        # A model typed in by the player has none
        return self._provider_setting(provider, 'models').get(model, '')

    def provider_settings(self, provider: str) -> Tuple[str, str, str]:
        return (self._provider_setting(provider, 'base_url'), self._provider_setting(provider, 'api_key'),
                self._provider_setting(provider, 'model'))

    def reply_options(self, provider: str) -> Dict[str, float]:
        options = {key: self._provider_setting(provider, key) for key in REPLY_OPTIONS}
        # Some models refuse a penalty, so nothing goes along unless the player set it
        return {key: value for key, value in options.items() if value is not None}

    def reply_defaults(self, provider: str) -> Dict[str, float]:
        # Online the model picks its own
        if provider != OLLAMA:
            return {}
        options = self._provider_setting(provider, 'options')
        return {key: options[key] for key in REPLY_OPTIONS if key in options}

    def has_key(self, provider: str) -> bool:
        api_key = self._provider_setting(provider, 'api_key')
        return bool(api_key) and not api_key.startswith('YOUR_')

    def list_stories(self) -> List[str]:
        return list_stories(self._stories_dir())

    def start(self, name: str, setting: str, language: str, character_name: str, book_id: str = '') -> None:
        name = name.strip()
        if not is_valid_name(name):
            raise GameError(self.text('error_story_name'))
        if is_reserved_name(name):
            raise GameError(self.text('error_name_reserved'))
        if story_exists(self._stories_dir(), name):
            raise GameError(self.text('error_story_exists'))
        character = self._load_character(character_name)
        book = {'id': book_id, 'title': self._book_title(book_id)} if book_id else {}
        # The next new story starts with the same one
        self.config.set('character.name', character.name)
        # Saved with its first reply, so a failed one leaves no empty story behind
        self.story = Story(name, setting, self._language_code(language), asdict(character), book=book)
        logger.info(f"Started story {name}")

    def story_info(self, name: str) -> Tuple[str, int, float]:
        story = self._load_story(name)
        replies = sum(1 for message in story.chat if message['role'] == 'assistant')
        return story.setting, replies, last_played(self._stories_dir(), name)

    def delete_story(self, name: str) -> None:
        # Not loaded, so a broken one can be deleted too
        if not name or not is_valid_name(name) or not story_exists(self._stories_dir(), name):
            raise GameError(self.text('error_story_not_found'))
        trash_story(self._stories_dir(), self.config.get('application_paths.trash_dir'), name)
        if self.story and self.story.name == name:
            self.story = None
        logger.info(f"Moved story {name} to the trash")

    def rename_story(self, name: str, new_name: str) -> None:
        story = self._load_story(name)
        new_name = new_name.strip()
        if not is_valid_name(new_name):
            raise GameError(self.text('error_story_name'))
        if is_reserved_name(new_name):
            raise GameError(self.text('error_name_reserved'))
        path = story_file(self._stories_dir(), name)
        new_path = story_file(self._stories_dir(), new_name)
        same = new_name.lower() == name.lower()
        # Windows sees "cave" and "Cave" as the same file, Linux as two stories
        if os.path.exists(new_path) and not (same and os.path.samefile(path, new_path)):
            raise GameError(self.text('error_story_exists'))
        if not same and new_name.lower() == self._open_name().lower():
            raise GameError(self.text('error_story_exists'))
        os.replace(path, new_path)
        if self.story and self.story.name == name:
            self.story.name = new_name
        story.name = new_name
        story.save(self._stories_dir())
        logger.info(f"Renamed story {name} to {new_name}")

    def duplicate_story(self, name: str) -> str:
        story = self._load_story(name)
        story.name = free_name(self._stories_dir(), name, self._open_name())
        story.save(self._stories_dir())
        logger.info(f"Copied story {name} to {story.name}")
        return story.name

    def branch(self, index: int, track: Callable = iter, stopped: Callable[[], bool] = lambda: False) -> Optional[bool]:
        story = self._current_story()
        # The story already goes on from its last line
        if index >= len(story.chat) - 1:
            return None
        new_story = replace(story, chat=story.chat[:index + 1], versions=[], version=0)
        message_index = self._message_index(index)
        whole = True
        if message_index is not None:
            # The memory is from before this line, so it still fits
            new_story.messages = story.messages[:message_index + 1]
        else:
            whole = self._read_again(new_story, track, stopped)
        # Another tab can have moved on to another story while this one was read
        if stopped() or self.story is not story:
            return None
        # The backstory can be saved meanwhile, and Duplicate can take a name
        new_story.character = story.character
        new_story.name = free_name(self._stories_dir(), story.name, self._open_name())
        new_story.save(self._stories_dir())
        self.story = new_story
        logger.info(f"Started {new_story.name} from line {index} of {story.name}")
        return whole

    def _read_again(self, story: Story, track: Callable, stopped: Callable[[], bool]) -> bool:
        # The memory knows what comes later, so it's made again from the chat
        story.facts = []
        story.chapters = []
        recent = self.config.get('ai_settings.recent_messages')
        # Each can take minutes when the model translates
        lines = [line if stopped() else self._with_english(line, story) for line in story.chat[-recent:]]
        messages = self._messages_from_chat(story.chat[:-recent] + lines)
        story.messages = self._recent_messages(messages)
        return self._remember(story, _older_part(messages, len(story.messages)), track, stopped)

    def _with_english(self, line: Dict[str, Any], story: Story) -> Dict[str, Any]:
        # The player's own lines only have a translation while the game master still sees them
        original = line.get('original') or {'language': story.language, 'content': line['content']}
        if story.language == 'en' or original['language'] == 'en':
            return line
        return {**line, 'content': self._translate(original['content'], original['language'], 'en')}

    def import_story(self, path: str, track: Callable = iter, stopped: Callable[[], bool] = lambda: False) -> Tuple[str, bool]:
        player = self.selected_character() or self.config.get('character.name')
        try:
            story = read_story(self._read_upload(path, 'error_import'), _file_name(path), player)
        except READ_ERRORS as e:
            logger.error(f"Failed to import {path}: {e}")
            raise GameError(self.text('error_import'))
        if not _is_story(story) or story.language not in self.config.get('game_options.languages').values():
            logger.error(f"Failed to import {path}, it isn't a story")
            raise GameError(self.text('error_import'))
        whole = True
        # Other apps' files only have the chat, the game master needs its own side of it
        if not story.messages:
            # Retry and Undo expect a reply last, an unanswered line can be typed again
            while story.chat and story.chat[-1]['role'] == 'user':
                story.chat.pop()
            messages = self._messages_from_chat(story.chat)
            story.messages = self._recent_messages(messages)
            # An undone save has no messages left, but still its memory
            if not story.facts and not story.chapters:
                whole = self._remember(story, _older_part(messages, len(story.messages)), track, stopped)
        # Never over a saved story, an import only ever adds one
        story.name = self._free_name(self._stories_dir(), story.name, path, self._open_name())
        story.save(self._stories_dir())
        logger.info(f"Imported story {story.name}")
        return story.name, whole

    def _remember(self, story: Story, messages: List[Dict[str, str]], track: Callable, stopped: Callable[[], bool]) -> bool:
        pieces = _story_pieces(messages)
        logger.info(f"Reading {story.name} into its memory, {len(pieces)} pieces")
        read = 0
        for piece in track(pieces[-MAX_IMPORT_PIECES:]):
            if stopped():
                break
            try:
                if self._ask_patiently(stopped, fold, 'fold_prompt', story, piece, IMPORT_FACT_CHANGES):
                    read += 1
                else:
                    logger.error("Failed to read a piece, the AI answer wasn't usable")
                self._ask_patiently(stopped, prune_facts, 'least_facts_prompt', story)
                self._ask_patiently(stopped, merge_chapters, 'merge_chapters_prompt', story)
            except (openai.APIError, requests.RequestException, ValueError) as e:
                # The story is still worth having, the next turn needs its end
                logger.error(f"Failed to read all of {story.name}: {e}")
                break
        return read == len(pieces)

    def _ask_patiently(self, stopped: Callable[[], bool], ask: Callable, prompt: str, *args: Any) -> Any:
        for tries_left in range(LIMIT_TRIES - 1, -1, -1):
            try:
                return ask(self.storyteller, self.config.get(f'ai_settings.{prompt}'), *args)
            except openai.RateLimitError as e:
                if not tries_left:
                    raise
                logger.error(f"Failed to read a piece, trying again in {LIMIT_WAIT} seconds: {e}")
                for _ in range(LIMIT_WAIT):
                    if stopped():
                        raise
                    time.sleep(1)

    def import_lore(self, path: str) -> int:
        story = self._current_story()
        try:
            lore = read_lore(self._read_upload(path, 'error_import_lore'))
        except READ_ERRORS as e:
            logger.error(f"Failed to import world notes from {path}: {e}")
            raise GameError(self.text('error_import_lore'))
        if not lore:
            logger.error(f"Failed to import world notes from {path}, it has none")
            raise GameError(self.text('error_import_lore'))
        added = []
        for entry in lore:
            if entry not in story.lore and entry not in added:
                added.append(entry)
        # Added to the story's own notes, never in their place
        self._change(story, lore=story.lore + added)
        logger.info(f"Imported {len(added)} world notes into {story.name}")
        return len(added)

    def import_book(self, path: str) -> str:
        try:
            data = self._read_upload(path, 'error_book_big', MAX_BOOK_BYTES)
            title, text = read_book(data, path)
        except BookError as e:
            raise GameError(self.text(e.key))
        try:
            book_id = add_book(self._books_dir(), data, title, text)
        except sqlite3.Error as e:
            logger.error(f"Failed to save the book {title}: {e}")
            raise GameError(self.text('error_file', problem=str(e)))
        logger.info(f"Added the book {title}")
        return book_id

    def books(self) -> Dict[str, str]:
        return list_books(self._books_dir())

    def book_size(self, book_id: str) -> int:
        try:
            return book_size(self._books_dir(), book_id)
        except sqlite3.Error as e:
            logger.error(f"Failed to open the book {book_id}: {e}")
            raise GameError(self.text('error_book_not_found'))

    def delete_book(self, book_id: str) -> None:
        if not book_exists(self._books_dir(), book_id):
            raise GameError(self.text('error_book_not_found'))
        trash_book(self._books_dir(), self.config.get('application_paths.trash_dir'), book_id)
        logger.info(f"Moved book {book_id} to the trash")

    def book_missing(self) -> bool:
        book = self._current_story().book
        return bool(book) and not book_exists(self._books_dir(), book['id'])

    def _book_title(self, book_id: str) -> str:
        books = self.books()
        if book_id not in books:
            raise GameError(self.text('error_book_not_found'))
        return books[book_id]

    def import_character(self, path: str) -> str:
        data = self._read_upload(path, 'error_import_character')
        try:
            card = read_card(data)
        except READ_ERRORS as e:
            logger.error(f"Failed to import a character from {path}: {e}")
            raise GameError(self.text('error_import_character'))
        name = self._free_name(self._characters_dir(), card['name'], path)
        backstory = '\n\n'.join(fill_names(part, name, 'you') for part in (card['description'], card['personality']) if part.strip())
        Character(name, backstory).save(self._characters_dir())
        if data.startswith(PNG_SIGNATURE):
            try:
                save_picture(self._characters_dir(), name, path)
            except PICTURE_ERRORS as e:
                # The character itself is fine without its picture
                logger.error(f"Failed to save the picture of {name}: {e}")
        self.config.set('character.name', name)
        logger.info(f"Imported character {name}")
        return name

    def export_character(self, name: str) -> str:
        backstory, picture = self.character(name)
        card = character_card(name, backstory)
        if not picture:
            path = self._export_path(f"{name}.json")
            with open(path, 'w', encoding='utf-8') as f:
                json.dump(card, f, indent=4, ensure_ascii=False)
            return path
        with open(picture, 'rb') as f:
            png = f.read()
        path = self._export_path(f"{name}.png")
        with open(path, 'wb') as f:
            f.write(write_card(png, card))
        return path

    def export_story(self, name: str) -> str:
        self._load_story(name)
        path = self._export_path(f"{name}.json")
        shutil.copyfile(story_file(self._stories_dir(), name), path)
        return path

    def export_text(self, name: str) -> str:
        story = self._load_story(name)
        lines = [story.name, '', story.setting.strip(), '']
        for message in story.chat:
            # The player's lines stand out like in the game, the rest reads like a book
            lines += [f"> {message['content'].strip()}" if message['role'] == 'user' else message['content'].strip(), '']
        path = self._export_path(f"{name}.txt")
        with open(path, 'w', encoding='utf-8') as f:
            f.write('\n'.join(lines))
        return path

    def _export_path(self, file_name: str) -> str:
        # Made again when a temp cleaner took it while the game is open
        os.makedirs(self.export_dir.name, mode=0o700, exist_ok=True)
        # Still in use, so another TaleWeaver doesn't remove it as an old one
        os.utime(self.export_dir.name)
        return os.path.join(self.export_dir.name, file_name)

    def story_language(self, name: str) -> Optional[str]:
        language_code = self._load_story(name).language
        return next((language for language, code in self.config.get('game_options.languages').items() if code == language_code), None)

    def load(self, name: str, language: str, track: Callable = iter) -> None:
        story = self._load_story(name)
        language_code = self._language_code(language)
        # A save changed by hand can end on something else than the reply they belong to
        if not all(lines and lines[-1]['role'] == 'assistant' for lines in (story.chat, story.messages)):
            story.versions = []
            story.version = 0
        story.character = story.character or self._old_story_character()
        if story.language != language_code:
            done = self.translated.setdefault(name, {})
            try:
                chat = [self._translate_message(message, story, language_code, done) for message in track(story.chat)]
            except TRANSLATION_ERRORS as e:
                # Half a translation would leave the story mixed, so keep it as it was
                logger.error(f"Failed to translate story {name}: {e}")
                raise GameError(self.text('error_translation'))
            self._translate_versions(story, language_code, track, done)
            story.chat = chat
            story.language = language_code
            # The backstory can be saved while a long story is translated
            story.character = self._load_story(name).character or story.character
            story.save(self._stories_dir())
            del self.translated[name]
        self.story = story
        logger.info(f"Loaded story {name}")

    def _translate_versions(self, story: Story, target: str, track: Callable, done: Dict[Tuple[str, str, str], str]) -> None:
        try:
            story.versions = [{**version, 'line': self._translate_message(version['line'], story, target, done)}
                              for version in track(story.versions)]
        except TRANSLATION_ERRORS as e:
            # The story itself is translated, these are only the replies nobody picked
            logger.error(f"Failed to translate the other versions of a reply in {story.name}: {e}")
            story.versions = []
            story.version = 0

    def act(self, text: str) -> Iterator[List[Dict[str, str]]]:
        story = self._current_story()
        chat = story.chat + [{'role': 'user', 'content': text}]
        # Shown before the fold, which is a whole extra request
        yield chat
        self._fold_old_messages()
        yield from self._reply(chat, story.messages, self._translate(text, story.language, 'en'), [])

    def continue_story(self) -> Iterator[List[Dict[str, str]]]:
        story = self._current_story()
        self._fold_old_messages()
        if self._is_unanswered():
            yield from self._reply(story.chat, story.messages[:-1], story.messages[-1]['content'], [])
            return
        request = CONTINUE_PROMPT if story.chat else START_PROMPT
        yield from self._reply(story.chat, story.messages, request, [])

    def retry(self) -> Iterator[List[Dict[str, str]]]:
        story = self._current_story()
        if len(story.messages) < 2:
            raise GameError(self.text('error_too_far_back'))
        # The same request again, without the reply it got
        yield from self._reply(story.chat[:-1], story.messages[:-2], story.messages[-2]['content'], self._versions())

    def switch_version(self, step: int) -> None:
        story = self._current_story()
        position = story.version + step
        # A click can come after the next turn already let go of them
        if not 0 <= position < len(story.versions):
            return
        versions = self._versions()
        picked = versions[position]
        message = {'role': 'assistant', 'content': picked['message']}
        self._change(story, chat=story.chat[:-1] + [picked['line']], messages=story.messages[:-1] + [message], versions=versions, version=position)

    def _versions(self) -> List[Dict[str, Any]]:
        story = self._current_story()
        # The one on screen as it is now, it could have been edited
        current = {'line': story.chat[-1], 'message': story.messages[-1]['content']}
        return story.versions[:story.version] + [current] + story.versions[story.version + 1:]

    def undo(self) -> str:
        story = self._current_story()
        if self._is_unanswered():
            action = story.chat[-1]['content']
            self._change(story, chat=story.chat[:-1], messages=story.messages[:-1])
            return action
        # Older turns are folded into the memory and can't be taken back out
        if len(story.messages) < 2:
            raise GameError(self.text('error_too_far_back'))
        # v1.0.0 asked to go on even after a line nobody answered, that line stays
        asked = story.messages[-2]['content'] in (START_PROMPT, CONTINUE_PROMPT)
        acted = len(story.chat) > 1 and story.chat[-2]['role'] == 'user' and not asked
        action = story.chat[-2]['content'] if acted else ''
        self._change(story, chat=story.chat[:-2] if acted else story.chat[:-1], messages=story.messages[:-2], versions=[], version=0)
        return action

    def _is_unanswered(self) -> bool:
        # An imported chat can end on the player's line
        messages = self._current_story().messages
        return bool(messages) and messages[-1]['role'] == 'user'

    def edit(self, index: int, text: str) -> None:
        story = self._current_story()
        # Saving an edit without changing anything shouldn't translate it again
        # Gradio shows it through cleandoc, so the line breaks around it are gone
        if not text.strip() or inspect.cleandoc(text) == inspect.cleandoc(story.chat[index]['content']):
            return
        role = story.chat[index]['role']
        chat = story.chat[:index] + [{'role': role, 'content': text}] + story.chat[index + 1:]
        messages = list(story.messages)
        # The game master only reads recent turns, older ones are in the memory
        message_index = self._message_index(index)
        if message_index is not None:
            messages[message_index] = {'role': role, 'content': self._translate(text, story.language, 'en')}
        self._change(story, chat=chat, messages=messages)

    def edit_setting(self, setting: str) -> None:
        story = self._current_story()
        if not setting.strip():
            return
        self._change(story, setting=setting)

    def _change(self, story: Story, **changes: Any) -> None:
        with SAVE_LOCK:
            # Saved first, so after a failed save the same thing can be tried again
            # Saved with its first reply, but one undone to the start already has a file
            if story.chat or 'chat' in changes or story_exists(self._stories_dir(), story.name):
                replace(story, **changes).save(self._stories_dir())
            for key, value in changes.items():
                setattr(story, key, value)

    def characters(self) -> List[str]:
        return list_characters(self._characters_dir())

    def selected_character(self) -> Optional[str]:
        name = self.config.get('character.name')
        return name if character_exists(self._characters_dir(), name) else None

    def character(self, name: str) -> Tuple[str, Optional[str]]:
        return self._load_character(name).backstory, picture_path(self._characters_dir(), name)

    def memory(self) -> Tuple[str, List[str], List[str], List[Dict[str, Any]]]:
        story = self._current_story()
        return story.note, story.facts, story.chapters, story.lore

    def save_memory(self, note: str, facts: List[str], chapters: List[str], lore: List[Tuple[str, str]]) -> None:
        story = self._current_story()
        self._change(
            story,
            note=note.strip(),
            facts=[fact.strip() for fact in facts if fact.strip()],
            chapters=[chapter.strip() for chapter in chapters if chapter.strip()],
            lore=[lore_entry(COMMAS.split(keys), text) for keys, text in lore if text.strip()],
        )
        logger.info(f"Saved the memory of {story.name}")

    def facts_hero_first(self) -> List[str]:
        # Sorted, not filtered, a hero named in another alphabet may not be in any of them
        return sorted(_clean_facts(self._current_story().facts), key=self._is_about_hero, reverse=True)

    def change_facts(self, before: List[str], after: List[str]) -> None:
        story = self._current_story()
        before = _clean_facts(before)
        after = _clean_facts(after)
        # Only the lines the player touched, the game master can add its own meanwhile
        kept = [fact for fact in _clean_facts(story.facts) if fact not in before or fact in after]
        added = [fact for fact in after if fact not in before and fact not in kept]
        # The oldest are dropped first when there are too many, so the hero's go last
        self._change(story, facts=sorted(kept + added, key=self._is_about_hero))

    def _is_about_hero(self, fact: str) -> bool:
        name = set(_words(self._current_story().character['name'])) - NOT_NAMES
        return not name.union(['hero']).isdisjoint(_words(fact))

    def save_character(self, name: str, backstory: str, picture: Optional[str]) -> None:
        name = name.strip()
        if not is_valid_name(name):
            raise GameError(self.text('error_character_name'))
        # One from before can still be changed
        if is_reserved_name(name) and name not in self.characters():
            raise GameError(self.text('error_name_reserved'))
        # The picture first, so a broken one doesn't leave a half-saved character
        os.makedirs(self._characters_dir(), exist_ok=True)
        if picture:
            try:
                save_picture(self._characters_dir(), name, picture)
            except PICTURE_ERRORS as e:
                logger.error(f"Failed to save the picture of {name}: {e}")
                raise GameError(self.text('error_picture'))
        else:
            remove_picture(self._characters_dir(), name)
        Character(name, backstory).save(self._characters_dir())
        self.config.set('character.name', name)
        # Fixing the backstory of the one being played shows in this story right away
        if self.story and self.story.character.get('name') == name:
            self._change(self.story, character={'name': name, 'backstory': backstory})
        logger.info(f"Saved character {name}")

    def delete_character(self, name: str) -> None:
        if not name or not character_exists(self._characters_dir(), name):
            raise GameError(self.text('error_character_not_found'))
        delete_character(self._characters_dir(), name)
        logger.info(f"Deleted character {name}")

    def save_ai_settings(self, provider: str, base_url: str, api_key: str, model: str, system_prompt: str,
                         temperature: Optional[float], presence_penalty: Optional[float]) -> None:
        # Empty until the page has loaded, or when the player cleared a box
        if provider not in self.providers() or not (base_url or '').strip() or not (model or '').strip():
            raise GameError(self.text('error_ai_settings'))
        if not _is_address(base_url.strip()):
            raise GameError(self.text('error_address'))
        # The openai client won't even start without a key
        if provider != OLLAMA and not api_key.strip() and not self.has_key(provider):
            raise GameError(self.text('error_api_key'))
        if any(value is not None and not 0 <= value <= MAX_REPLY_OPTION for value in (temperature, presence_penalty)):
            raise GameError(self.text('error_options'))
        # Only what changed, so later defaults for the rest still reach the player
        changes = {
            'ai_settings.provider': provider,
            f'ai_settings.providers.{provider}.base_url': base_url.strip(),
            f'ai_settings.providers.{provider}.model': model.strip(),
            f'ai_settings.providers.{provider}.temperature': temperature,
            f'ai_settings.providers.{provider}.presence_penalty': presence_penalty,
            'ai_settings.system_prompt': system_prompt,
        }
        # The key box is never filled in, so an empty one keeps the saved key
        if api_key.strip():
            changes[f'ai_settings.providers.{provider}.api_key'] = api_key.strip()
        for key, value in changes.items():
            if value != self.config.get(key):
                self.config.set(key, value)
        self.storyteller = self._initialize_storyteller()

    def _reply(self, chat: List[Dict[str, str]], history: List[Dict[str, str]], request: str,
               earlier: List[Dict[str, Any]]) -> Iterator[List[Dict[str, str]]]:
        story = self._current_story()
        yield chat
        messages = history + [{'role': 'user', 'content': request}]
        reply = ''
        # Saving the AI settings meanwhile changes self.storyteller, this reply ends on its own
        storyteller = self.storyteller
        for reply in self._tell(storyteller, messages, chat):
            # Other languages wait for the translation, but still yield so Stop can cut in
            yield chat + [{'role': 'assistant', 'content': reply}] if reply and story.language == 'en' else chat
        if storyteller.cut_off:
            reply = _trim_unfinished(reply)
        line = self._reply_line(reply, story)
        if story.language != 'en':
            # Stop can cut in here too, translating takes a while
            yield chat
        # Only now, so a failed or stopped reply leaves the story as it was
        versions = earlier + [{'line': line, 'message': reply}] if earlier else []
        self._change(story, chat=chat + [line], messages=messages + [{'role': 'assistant', 'content': reply}],
                     versions=versions, version=len(earlier))
        yield story.chat

    def _reply_line(self, reply: str, story: Story) -> Dict[str, Any]:
        line = {'role': 'assistant', 'content': reply}
        if story.language == 'en':
            return line
        original = {'language': 'en', 'content': reply}
        try:
            translated = self._translate_or_raise(reply, 'en', story.language, story.character)
        except TRANSLATION_ERRORS as e:
            # In English for now, a Load into another language and back translates it
            logger.error(f"Failed to translate a reply to {story.language}: {e}")
            return {**line, 'original': original}
        # The same text back is a reply already written in the player's language
        return line if translated == reply else {**line, 'content': translated, 'original': original}

    def _tell(self, storyteller: Union[Storyteller, OllamaStoryteller], messages: List[Dict[str, str]],
              chat: List[Dict[str, str]]) -> Iterator[str]:
        reply = ''
        system_prompt = self._system_prompt(messages, chat)
        messages = self._with_reminder(messages, random.randint(1, 20))
        try:
            for piece in storyteller.stream(system_prompt, messages):
                reply += piece
                yield reply
        except (openai.AuthenticationError, openai.PermissionDeniedError) as e:
            logger.error(f"Failed to get a reply, the key wasn't accepted: {e}")
            raise GameError(self.text('error_api_key'))
        except openai.RateLimitError as e:
            logger.error(f"Failed to get a reply, the free limit is used up: {e}")
            raise GameError(self.text('error_rate_limit'))
        except openai.InternalServerError as e:
            logger.error(f"Failed to get a reply, the provider is busy or down: {e}")
            raise GameError(self.text('error_busy'))
        except openai.APIConnectionError as e:
            logger.error(f"Failed to get a reply, the connection didn't work: {e}")
            raise GameError(self.text('error_connection'))
        except (openai.APIError, ValueError) as e:
            # ValueError when a line of the reply comes garbled and isn't JSON
            logger.error(f"Failed to get a reply from the AI: {e}")
            raise GameError(self.text(_error_key(str(e).lower())))
        except requests.RequestException as e:
            logger.error(f"Failed to get a reply from Ollama: {e}")
            raise GameError(self.text('error_ollama'))
        if not reply.strip():
            # Gemini answers with nothing when its safety filter blocks a scene
            logger.error('Failed to get a reply, the AI sent back nothing')
            raise GameError(self.text('error_ai_generation'))

    def _fold_old_messages(self) -> None:
        story = self._current_story()
        recent = self.config.get('ai_settings.recent_messages')
        # Fold in batches, not a sliver every turn
        if len(story.messages) < recent * 2:
            return
        try:
            folded = fold(self.storyteller, self.config.get('ai_settings.fold_prompt'), story, story.messages[:-recent])
        except (openai.APIError, requests.RequestException, ValueError) as e:
            # Keep the messages and try again after the next turn
            logger.error(f"Failed to fold the story: {e}")
            return
        if not folded:
            logger.error("Failed to fold the story, the AI answer wasn't usable")
            return
        story.messages = story.messages[-recent:]
        self._keep_memory_small()

    def _keep_memory_small(self) -> None:
        story = self._current_story()
        try:
            prune_facts(self.storyteller, self.config.get('ai_settings.least_facts_prompt'), story)
            merge_chapters(self.storyteller, self.config.get('ai_settings.merge_chapters_prompt'), story)
        except (openai.APIError, requests.RequestException, ValueError) as e:
            # Nothing is lost, it's tried again after the next fold
            logger.error(f"Failed to keep the story memory small: {e}")

    def context_sizes(self) -> Dict[str, int]:
        story = self._current_story()
        recent = self.config.get('ai_settings.recent_messages')
        # The next turn folds the older ones into the memory first
        turns = story.messages[-recent:] if len(story.messages) >= recent * 2 else story.messages
        messages = turns if self._is_unanswered() else turns + [{'role': 'user', 'content': CONTINUE_PROMPT}]
        sent = [self._system_prompt(messages, story.chat)] + [message['content'] for message in self._with_reminder(messages)]
        sizes = {
            'setting': _rough_tokens(story.setting),
            'backstory': _rough_tokens(story.character['backstory']),
            'lore_label': _rough_tokens(self._world_notes(messages, story.chat)),
            'book_label': _rough_tokens(self._prompt_parts(messages, story.chat)[1]),
            'facts_label': _rough_tokens('\n'.join(story.facts)),
            'chapters_label': _rough_tokens('\n'.join(story.chapters)),
            'recent_turns': sum(_rough_tokens(message['content']) for message in turns),
            'note_label': _rough_tokens(story.note),
        }
        return {**sizes, 'system_prompt': sum(_rough_tokens(text) for text in sent) - sum(sizes.values())}

    def context_limit(self) -> Optional[int]:
        # Online providers don't say, and theirs are much bigger
        if not isinstance(self.storyteller, OllamaStoryteller) or 'num_ctx' not in self.storyteller.options:
            return None
        # The reply has to fit in there too
        return self.storyteller.options['num_ctx'] - self.storyteller.reply_options['num_predict']

    def _world_notes(self, messages: List[Dict[str, str]], chat: List[Dict[str, str]]) -> str:
        # The chat has the player's words as they typed them, Begin and Continue aren't the story
        recent = chat[-LORE_MESSAGES:] + [message for message in messages[-LORE_MESSAGES:]
                                          if message['content'] not in (START_PROMPT, CONTINUE_PROMPT)]
        return world_notes(self._current_story().lore, recent)

    def _system_prompt(self, messages: List[Dict[str, str]], chat: List[Dict[str, str]]) -> str:
        return ''.join(self._prompt_parts(messages, chat))

    def _prompt_parts(self, messages: List[Dict[str, str]], chat: List[Dict[str, str]]) -> Tuple[str, str, str]:
        story = self._current_story()
        world = (f"Setting: {story.setting}\n"
                 f"Main character: {story.character['name']}. {story.character['backstory']}\n"
                 f"{self._world_notes(messages, chat)}")
        # The rules go last, small models follow what's closest to their reply
        rules = f"{story_memory(story.facts, story.chapters)}\n\n{self.config.get('ai_settings.system_prompt')}"
        if not story.book:
            return world, '', rules
        sent = [world, rules] + [message['content'] for message in self._with_reminder(messages)]
        return world, self._book_notes(messages, chat, sum(_rough_tokens(text) for text in sent)), rules

    def _book_notes(self, messages: List[Dict[str, str]], chat: List[Dict[str, str]], used: int) -> str:
        title = self._current_story().book['title']
        prompt = self.config.get('ai_settings.book_prompt').replace('{title}', title)
        limit = self.context_limit()
        for room in BOOK_CHARS:
            passages = self._passages(messages, chat, room)
            if not passages:
                break
            notes = f"{prompt}\n\n{'\n\n'.join(passages)}\n\n"
            # The story's own memory goes first, the book gets what is left
            if limit is None or used + _rough_tokens(notes) <= limit:
                return notes
        return ''

    def _passages(self, messages: List[Dict[str, str]], chat: List[Dict[str, str]], room: int) -> List[str]:
        story = self._current_story()
        place = self._books_dir(), story.book['id']
        try:
            action, reply = _action_and_reply(messages, chat)
            if reply:
                return find_passages(*place, action, reply, room)
            # Nothing is told yet, so the setting and the hero say what the story is about
            action = f"{action} {story.setting}"
            hero = f"{story.character['name']} {story.character['backstory']}"
            return action.strip() and find_passages(*place, action, hero, room) or opening(*place, room)
        except (sqlite3.Error, OSError) as e:
            # The story can go on without its book
            logger.error(f"Failed to search the book {story.book['title']}: {e}")
            return []

    def _with_reminder(self, messages: List[Dict[str, str]], roll: int = 1) -> List[Dict[str, str]]:
        request = messages[-1]['content']
        # A question to the game master gets a plain answer, not the story rules
        if request.lstrip().lower().startswith(QUESTION_PREFIX):
            return messages
        story = self._current_story()
        # Not format(), a brace of the player's own would stop every turn
        reminder = self.config.get('ai_settings.turn_reminder').replace('{name}', story.character['name'])
        if story.note:
            reminder = f"[{story.note}]\n{reminder}"
        if self.config.get('game_options.roll_dice') and request not in (START_PROMPT, CONTINUE_PROMPT):
            result = next(result for highest, result in ROLLS.items() if roll <= highest)
            dice = self.config.get('ai_settings.dice_prompt').replace('{result}', result).replace('{name}', story.character['name'])
            reminder = f"{dice}\n{reminder}"
        # Only sent, never saved, or the memory would fold it into the story
        return messages[:-1] + [{'role': 'user', 'content': f"{request}\n{reminder}"}]

    def _message_index(self, chat_index: int) -> Optional[int]:
        story = self._current_story()
        message_index = len(story.messages) - 1
        # From the end, the chat has no line for Continue's request
        for index in range(len(story.chat) - 1, chat_index, -1):
            continued = story.chat[index]['role'] == 'assistant' and (index == 0 or story.chat[index - 1]['role'] != 'user')
            # v1.0.0 asked to go on after an unanswered line too
            asked = message_index > 0 and story.messages[message_index - 1]['content'] == CONTINUE_PROMPT
            message_index -= 2 if continued or asked else 1
        return message_index if message_index >= 0 else None

    def _translate(self, text: str, source: str, target: str) -> str:
        try:
            return self._translate_or_raise(text, source, target, self._current_story().character)
        except TRANSLATION_ERRORS as e:
            logger.error(f"Failed to translate from {source} to {target}: {e}")
            return text

    def _translate_with_google(self, text: str, source: str, target: str) -> Optional[str]:
        return GoogleTranslator(source=source, target=target).translate(text)

    def _translate_or_raise(self, text: str, source: str, target: str, hero: Dict[str, str]) -> str:
        if source == target:
            return text
        translated = ''
        for piece in _pieces(text):
            # A cut after 。 leaves no space, but an English translation needs one
            if translated and not translated[-1].isspace() and target not in NO_SPACE_LANGUAGES:
                translated += ' '
            translated += self._translate_piece(piece, source, target, hero)
        return translated

    def _translate_piece(self, piece: str, source: str, target: str, hero: Dict[str, str]) -> str:
        words = piece.strip()
        if not words:
            return piece
        translated = self._translate_words(words, source, target, hero)
        # Google drops the line breaks around it, they keep the paragraphs apart
        return piece[:len(piece) - len(piece.lstrip())] + translated + piece[len(piece.rstrip()):]

    def _translate_words(self, words: str, source: str, target: str, hero: Dict[str, str]) -> str:
        ways = [lambda: self._ask_google(words, source, target), lambda: self._translate_with_model(words, target, hero)]
        if time.monotonic() < self.google_retry_at:
            ways.reverse()
        try:
            return ways[0]()
        except (*GOOGLE_ERRORS, openai.APIError) as e:
            logger.error(f"Failed to translate a line, trying the other way: {e}")
        return ways[1]()

    def _ask_google(self, words: str, source: str, target: str) -> str:
        try:
            # Text with no words in it comes back as None
            translated = _call_with_timeout(lambda: self._translate_with_google(words, source, target), TRANSLATION_TIMEOUT) or words
        except GOOGLE_ERRORS:
            self.google_retry_at = time.monotonic() + GOOGLE_PAUSE
            raise
        self.google_retry_at = 0
        return translated

    def _translate_with_model(self, words: str, target: str, hero: Dict[str, str]) -> str:
        language = next((name for name, code in self.config.get('game_options.languages').items() if code == target), target)
        prompt = self.config.get('ai_settings.translate_prompt').replace('{language}', language)
        prompt = f"Main character: {hero['name']}. {hero['backstory'][:MAX_HERO_CHARS]}\n\n{prompt}"
        storyteller = self.storyteller
        try:
            translated = _call_with_timeout(lambda: storyteller.tell(prompt, [{'role': 'user', 'content': words}]), MODEL_TIMEOUT)
        except ValueError as e:
            # An answer that comes garbled and isn't JSON
            raise TranslationNotFound(f"The model's answer can't be read: {e}")
        if not translated or not translated.strip() or storyteller.cut_off:
            raise TranslationNotFound('The model sent back nothing or only a part')
        return translated.strip()

    def _translate_message(self, message: Dict[str, Any], story: Story, target: str, done: Dict[Tuple[str, str, str], str]) -> Dict[str, Any]:
        # Each machine translation loses a little, so it's always made from the original
        original = message.get('original') or {'language': story.language, 'content': message['content']}
        if original['language'] == target:
            return {'role': message['role'], 'content': original['content']}
        line = (original['content'], original['language'], target)
        if line not in done:
            done[line] = self._translate_or_raise(*line, story.character)
        return {'role': message['role'], 'content': done[line], 'original': original}

    def _load_story(self, name: str) -> Story:
        if not name or not is_valid_name(name):
            raise GameError(self.text('error_story_not_found'))
        try:
            story = Story.load(self._stories_dir(), name)
            if not _is_story(story):
                raise TypeError('a value in it has the wrong type')
            return story
        except FileNotFoundError:
            raise GameError(self.text('error_story_not_found'))
        except (ValueError, TypeError) as e:
            logger.error(f"Failed to read story {name}: {e}")
            raise GameError(self.text('error_story_broken'))

    def _read_upload(self, path: str, message: str, most: int = MAX_IMPORT_BYTES) -> bytes:
        if os.path.getsize(path) > most:
            raise GameError(self.text(message))
        with open(path, 'rb') as f:
            return f.read()

    def _free_name(self, folder: str, name: str, path: str, in_use: str = '') -> str:
        # Other apps take any name, here it becomes a file name
        return free_name(folder, _clean_name(name) or _clean_name(_file_name(path)) or 'Imported', in_use)

    def _open_name(self) -> str:
        # A new story has no file until its first reply, but another one can't have its name
        return self.story.name if self.story else ''

    def _messages_from_chat(self, chat: List[Dict[str, str]]) -> List[Dict[str, str]]:
        messages = []
        for index, message in enumerate(chat):
            # The chat has no line where the game master was asked to go on, the messages do
            if message['role'] == 'assistant' and (index == 0 or chat[index - 1]['role'] != 'user'):
                messages.append({'role': 'user', 'content': START_PROMPT if index == 0 else CONTINUE_PROMPT})
            messages.append({'role': message['role'], 'content': _english(message)})
        return messages

    def _recent_messages(self, messages: List[Dict[str, str]]) -> List[Dict[str, str]]:
        # The end of a long one, it's what leads to the next turn
        messages = [{**message, 'content': message['content'][-MAX_IMPORTED_MESSAGE:]}
                    for message in messages[-self.config.get('ai_settings.recent_messages'):]]
        # Starting on a reply would leave it without the request it answers
        return messages[1:] if messages and messages[0]['role'] == 'assistant' else messages

    def _load_character(self, name: Optional[str]) -> Character:
        if not name or not character_exists(self._characters_dir(), name):
            raise GameError(self.text('error_character_not_found'))
        try:
            character = Character.load(self._characters_dir(), name)
            if not isinstance(character.backstory, str):
                raise TypeError('the backstory is not a text')
            return character
        except (ValueError, TypeError) as e:
            logger.error(f"Failed to read character {name}: {e}")
            raise GameError(self.text('error_character_not_found'))

    def _old_story_character(self) -> Dict[str, str]:
        # A save from before characters were kept with the story gets the one picked now
        name = self.selected_character()
        if name:
            return asdict(self._load_character(name))
        return {'name': self.config.get('character.name'), 'backstory': self.config.get('character.backstory')}

    def _current_story(self) -> Story:
        if self.story is None:
            raise GameError(self.text('error_no_story'))
        return self.story

    def _language_code(self, language: str) -> str:
        return self.config.get('game_options.languages')[language]

    def _characters_dir(self) -> str:
        return self.config.get('application_paths.characters_dir')

    def _books_dir(self) -> str:
        return self.config.get('application_paths.books_dir')

    def _stories_dir(self) -> str:
        return self.config.get('application_paths.stories_dir')

    def _provider_setting(self, provider: str, key: str) -> Any:
        return self.config.get(f'ai_settings.providers.{provider}.{key}')


def _error_key(problem: str) -> str:
    # Google answers a wrong or old key like any other bad request
    if 'valid api key' in problem or 'api key expired' in problem:
        return 'error_api_key'
    if 'penalty' in problem or 'temperature' in problem:
        return 'error_options_refused'
    return 'error_ai_generation'


def _remove_old_exports() -> None:
    # Closing the window leaves the folder behind, only Ctrl+C removes it
    for folder in glob.glob(os.path.join(glob.escape(tempfile.gettempdir()), f"{EXPORT_PREFIX}*")):
        try:
            old = time.time() - os.path.getmtime(folder) > OLD_EXPORT_SECONDS
        except FileNotFoundError:
            # Another TaleWeaver just closed and took its own away
            continue
        if old:
            shutil.rmtree(folder, ignore_errors=True)


def _action_and_reply(messages: List[Dict[str, str]], chat: List[Dict[str, str]]) -> Tuple[str, str]:
    # The book can be in English or in the player's language, so both are searched
    lines = messages[-2:] + chat[-2:]
    action = ' '.join(line['content'] for line in lines
                      if line['role'] == 'user' and line['content'] not in (START_PROMPT, CONTINUE_PROMPT))
    return action, ' '.join(line['content'] for line in lines if line['role'] == 'assistant')


def _english(message: Dict[str, Any]) -> str:
    original = message.get('original')
    return original['content'] if original and original['language'] == 'en' else message['content']


def _older_part(messages: List[Dict[str, str]], recent: int) -> List[Dict[str, str]]:
    # With the start of a recent one that was too long to keep
    cut = [{**message, 'content': message['content'][:-MAX_IMPORTED_MESSAGE]} for message in messages[len(messages) - recent:]]
    return messages[:len(messages) - recent] + [message for message in cut if message['content']]


def _story_pieces(messages: List[Dict[str, str]]) -> List[List[Dict[str, str]]]:
    pieces = [[]]
    size = 0
    for message in messages:
        # A broken character from another app can't be sent, it becomes a ?
        text = message['content'].encode('utf-8', 'replace').decode('utf-8')
        # KoboldAI and NovelAI keep a whole story in one
        for start in range(0, len(text), MAX_PIECE_CHARS):
            part = text[start:start + MAX_PIECE_CHARS]
            if size + len(part) > MAX_PIECE_CHARS:
                pieces.append([])
                size = 0
            pieces[-1].append({'role': message['role'], 'content': part})
            size += len(part)
    return [piece for piece in pieces if piece]


def _is_address(address: str) -> bool:
    try:
        # Nothing is sent, this only takes the address apart
        requests.Request('GET', address).prepare()
    except requests.RequestException:
        return False
    # Cloudflare's address comes with a YOUR_ACCOUNT_ID to fill in
    return address.lower().startswith(('http://', 'https://')) and 'YOUR_' not in address


def _is_story(story: Story) -> bool:
    character = story.character
    # Empty in saves from before characters, the one picked now fills it in on load
    if not isinstance(character, dict) or (character and not all(isinstance(character.get(key), str) for key in ('name', 'backstory'))):
        return False
    if story.book != {} and not (isinstance(story.book, dict) and all(isinstance(story.book.get(key), str) for key in ('id', 'title'))):
        return False
    texts = [story.name, story.setting, story.language, story.note]
    lists = [story.facts, story.chapters, story.messages, story.chat]
    if not all(isinstance(text, str) for text in texts) or not all(isinstance(items, list) for items in lists):
        return False
    versions_ok = isinstance(story.versions, list) and all(
        isinstance(version, dict) and isinstance(version.get('message'), str) for version in story.versions)
    if not versions_ok or not isinstance(story.version, int) or not 0 <= story.version <= max(len(story.versions) - 1, 0):
        return False
    messages = story.messages + story.chat + [version.get('line') for version in story.versions]
    lore_ok = isinstance(story.lore, list) and all(
        isinstance(entry, dict) and isinstance(entry.get('text'), str) and isinstance(entry.get('keys'), list)
        and all(isinstance(key, str) for key in entry['keys']) for entry in story.lore)
    return (lore_ok and all(isinstance(text, str) for text in story.facts + story.chapters)
            and all(isinstance(m, dict) and m.get('role') in ROLES and isinstance(m.get('content'), str) for m in messages)
            and all(_is_original(m['original']) for m in messages if 'original' in m))


def _is_original(original: Any) -> bool:
    return isinstance(original, dict) and all(isinstance(original.get(key), str) for key in ('language', 'content'))


def _clean_facts(facts: List[str]) -> List[str]:
    # Each is a line in a text box, so no line breaks inside and none twice
    lines = [' '.join(fact.split()) for fact in facts]
    return list(dict.fromkeys(line for line in lines if line))


def _words(text: str) -> List[str]:
    return re.findall(r'\w+', text.lower())


def _rough_tokens(text: str) -> int:
    # Other alphabets take about twice as many, Chinese and the like one per letter
    plain = len(text.encode('ascii', 'ignore'))
    wide = sum(letter > '\u2e80' for letter in text)
    return plain // 4 + (len(text) - plain - wide) // 2 + wide


def _clean_name(name: str) -> str:
    return re.sub(r'[^\w -]', '', name).strip()


def _file_name(path: str) -> str:
    return os.path.splitext(os.path.basename(path))[0]


def _trim_unfinished(reply: str) -> str:
    full = FULL_SENTENCES.match(reply.rstrip())
    return full.group(0) if full else reply


def _pieces(text: str) -> List[str]:
    pieces = []
    start = 0
    while start < len(text):
        # A character is a byte or more, so this many always fill the bytes
        window = text[start:start + TRANSLATION_PIECE_BYTES]
        piece = window.encode('utf-8')[:TRANSLATION_PIECE_BYTES].decode('utf-8', 'ignore')
        if start + len(piece) < len(text):
            piece = piece[:_cut(piece)]
        pieces.append(piece)
        start += len(piece)
        if len(pieces) > MAX_TRANSLATION_PIECES:
            raise NotValidLength(f"{len(text)} characters", 0, MAX_TRANSLATION_PIECES * TRANSLATION_PIECE_BYTES // 2)
    return pieces


def _cut(piece: str) -> int:
    # Only in the second half, so the pieces stay big
    half = len(piece) // 2
    for end in PIECE_ENDS:
        found = [match.end() for match in end.finditer(piece, half)]
        if found:
            return found[-1]
    # Chinese and Japanese without a sentence end in sight
    return len(piece)


def _call_with_timeout(function: Callable[[], Any], timeout: float) -> Any:
    result = {}

    def run() -> None:
        try:
            result['value'] = function()
        # Any error goes back to the caller, as if there were no thread
        except Exception as e:
            result['error'] = e

    # Daemon, so a hung request doesn't keep the app from closing
    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    thread.join(timeout)
    if thread.is_alive():
        raise TimeoutError(f"No answer in {timeout} seconds")
    if 'error' in result:
        raise result['error']
    return result.get('value')
