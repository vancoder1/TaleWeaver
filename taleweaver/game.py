import re
import threading
from typing import Any, Callable, Dict, Iterator, List, Optional, Tuple, Union

import openai
import requests
from deep_translator import GoogleTranslator
from deep_translator.exceptions import NotValidLength, RequestError, TooManyRequests, TranslationNotFound

from taleweaver.config import Config
from taleweaver.memory import fold, merge_chapters, prune_facts, story_memory
from taleweaver.story import Story, is_valid_name, list_stories, story_exists
from taleweaver.storyteller import OllamaStoryteller, Storyteller

from loguru import logger

START_PROMPT = 'Begin the story: tell the main character, as "you", where they are and what is going on around them.'
CONTINUE_PROMPT = 'Continue the story with what the world and the other characters do next.'
QUESTION_PREFIX = 'ai,'
OLLAMA = 'Ollama'
# deep-translator has no timeout of its own and can hang on a bad connection
TRANSLATION_TIMEOUT = 20
TRANSLATION_ERRORS = (NotValidLength, RequestError, TooManyRequests, TranslationNotFound, requests.RequestException, TimeoutError)
# Up to the last full sentence, with the quotes or bold that close it
FULL_SENTENCES = re.compile(r'.*[.!?…]["”’*_)\]]*(?=\s|$)', re.DOTALL)


class GameError(Exception):
    pass


class Game:
    def __init__(self, config: Config):
        self.config = config
        self.story: Optional[Story] = None
        self.storyteller = self._initialize_storyteller()

    def _initialize_storyteller(self) -> Union[Storyteller, OllamaStoryteller]:
        provider = self.config.get('ai_settings.provider')
        base_url, api_key, model = self.provider_settings(provider)
        if provider == OLLAMA:
            options = self._provider_setting(provider, 'options')
            return OllamaStoryteller(base_url, model, options, self._provider_setting(provider, 'reply_tokens'))
        # Each model family turns its thinking off its own way, a model typed in Settings gets nothing
        extra_body = self._provider_setting(provider, 'extra_body').get(model, {})
        return Storyteller(base_url, api_key, model, extra_body)

    def providers(self) -> List[str]:
        # From the defaults, settings.json only has the providers the player changed
        return list(self.config.defaults['ai_settings']['providers'])

    def models(self, provider: str) -> List[str]:
        return list(self._provider_setting(provider, 'models'))

    def model_description(self, provider: str, model: str) -> str:
        # A model typed in by the player has none
        return self._provider_setting(provider, 'models').get(model, '')

    def provider_settings(self, provider: str) -> Tuple[str, str, str]:
        return (self._provider_setting(provider, 'base_url'), self._provider_setting(provider, 'api_key'),
                self._provider_setting(provider, 'model'))

    def has_key(self, provider: str) -> bool:
        api_key = self._provider_setting(provider, 'api_key')
        return bool(api_key) and not api_key.startswith('YOUR_')

    def list_stories(self) -> List[str]:
        return list_stories(self._stories_dir())

    def start(self, name: str, setting: str, language: str) -> None:
        name = name.strip()
        if not is_valid_name(name):
            raise GameError(self._message('error_story_name'))
        if story_exists(self._stories_dir(), name):
            raise GameError(self._message('error_story_exists'))
        # Saved with its first reply, so a failed one leaves no empty story behind
        self.story = Story(name, setting, self._language_code(language))
        logger.info(f"Started story {name}")

    def story_language(self, name: str) -> Optional[str]:
        language_code = self._load_story(name).language
        return next((language for language, code in self.config.get('game_options.languages').items() if code == language_code), None)

    def load(self, name: str, language: str) -> None:
        story = self._load_story(name)
        language_code = self._language_code(language)
        if story.language != language_code:
            try:
                story.chat = [self._translate_message(message, story.language, language_code) for message in story.chat]
            except TRANSLATION_ERRORS as e:
                # Half a translation would leave the story mixed, so keep it as it was
                logger.error(f"Failed to translate story {name}: {e}")
                raise GameError(self._message('error_translation'))
            story.language = language_code
            story.save(self._stories_dir())
        self.story = story
        logger.info(f"Loaded story {name}")

    def act(self, text: str) -> Iterator[List[Dict[str, str]]]:
        story = self._current_story()
        chat = story.chat + [{'role': 'user', 'content': text}]
        # Shown before the fold, which is a whole extra request
        yield chat
        self._fold_old_messages()
        yield from self._reply(chat, story.messages, self._translate(text, story.language, 'en'))

    def continue_story(self) -> Iterator[List[Dict[str, str]]]:
        story = self._current_story()
        self._fold_old_messages()
        request = CONTINUE_PROMPT if story.chat else START_PROMPT
        yield from self._reply(story.chat, story.messages, request)

    def retry(self) -> Iterator[List[Dict[str, str]]]:
        story = self._current_story()
        if len(story.messages) < 2:
            raise GameError(self._message('error_too_far_back'))
        # The same request again, without the reply it got
        yield from self._reply(story.chat[:-1], story.messages[:-2], story.messages[-2]['content'])

    def undo(self) -> str:
        story = self._current_story()
        # Older turns are folded into the memory and can't be taken back out
        if len(story.messages) < 2:
            raise GameError(self._message('error_too_far_back'))
        acted = len(story.chat) > 1 and story.chat[-2]['role'] == 'user'
        action = story.chat[-2]['content'] if acted else ''
        story.chat = story.chat[:-2] if acted else story.chat[:-1]
        story.messages = story.messages[:-2]
        story.save(self._stories_dir())
        return action

    def edit(self, index: int, text: str) -> None:
        story = self._current_story()
        # Gradio sends every message of the edited group, most of them unchanged
        if not text.strip() or text == story.chat[index]['content']:
            return
        story.chat[index] = {'role': story.chat[index]['role'], 'content': text}
        # The game master only reads recent turns, older ones are in the memory
        message_index = self._message_index(index)
        if message_index is not None:
            story.messages[message_index] = {'role': story.chat[index]['role'], 'content': self._translate(text, story.language, 'en')}
        story.save(self._stories_dir())

    def edit_setting(self, setting: str) -> None:
        story = self._current_story()
        if not setting.strip():
            return
        story.setting = setting
        # A new story is only saved with its first reply
        if story.chat:
            story.save(self._stories_dir())

    def save_character(self, name: str, backstory: str) -> None:
        if not name.strip():
            raise GameError(self._message('error_character_name'))
        self.config.set('character.name', name.strip())
        self.config.set('character.backstory', backstory)

    def save_ai_settings(self, provider: str, base_url: str, api_key: str, model: str, system_prompt: str) -> None:
        # The openai client won't even start without a key
        if provider != OLLAMA and not api_key.strip() and not self.has_key(provider):
            raise GameError(self._message('error_api_key'))
        # Only what changed, so later defaults for the rest still reach the player
        changes = {
            'ai_settings.provider': provider,
            f'ai_settings.providers.{provider}.base_url': base_url.strip(),
            f'ai_settings.providers.{provider}.model': model.strip(),
            'ai_settings.system_prompt': system_prompt,
        }
        # The key box is never filled in, so an empty one keeps the saved key
        if api_key.strip():
            changes[f'ai_settings.providers.{provider}.api_key'] = api_key.strip()
        for key, value in changes.items():
            if value != self.config.get(key):
                self.config.set(key, value)
        self.storyteller = self._initialize_storyteller()

    def _reply(self, chat: List[Dict[str, str]], history: List[Dict[str, str]], request: str) -> Iterator[List[Dict[str, str]]]:
        story = self._current_story()
        yield chat
        messages = history + [{'role': 'user', 'content': request}]
        reply = ''
        for reply in self._tell(messages):
            # Other languages wait for the translation, but still yield so Stop can cut in
            yield chat + [{'role': 'assistant', 'content': reply}] if story.language == 'en' else chat
        if self.storyteller.cut_off:
            reply = _trim_unfinished(reply)
        # Only now, so a failed or stopped reply leaves the story as it was
        story.messages = messages + [{'role': 'assistant', 'content': reply}]
        story.chat = chat + [{'role': 'assistant', 'content': self._translate(reply, 'en', story.language)}]
        story.save(self._stories_dir())
        yield story.chat

    def _tell(self, messages: List[Dict[str, str]]) -> Iterator[str]:
        reply = ''
        try:
            for piece in self.storyteller.stream(self._system_prompt(), self._with_reminder(messages)):
                reply += piece
                yield reply
        except (openai.AuthenticationError, openai.PermissionDeniedError) as e:
            logger.error(f"Failed to get a reply, the key wasn't accepted: {e}")
            raise GameError(self._message('error_api_key'))
        except openai.RateLimitError as e:
            logger.error(f"Failed to get a reply, the free limit is used up: {e}")
            raise GameError(self._message('error_rate_limit'))
        except (openai.APIError, ValueError) as e:
            # ValueError when a line of the reply comes garbled and isn't JSON
            logger.error(f"Failed to get a reply from the AI: {e}")
            raise GameError(self._message('error_ai_generation'))
        except requests.RequestException as e:
            logger.error(f"Failed to get a reply from Ollama: {e}")
            raise GameError(self._message('error_ollama'))
        if not reply.strip():
            # Gemini answers with nothing when its safety filter blocks a scene
            logger.error('Failed to get a reply, the AI sent back nothing')
            raise GameError(self._message('error_ai_generation'))

    def _fold_old_messages(self) -> None:
        story = self._current_story()
        recent = self.config.get('ai_settings.recent_messages')
        # Fold in batches, not a sliver every turn
        if len(story.messages) < recent * 2:
            return
        try:
            folded = fold(self.storyteller, self.config.get('ai_settings.fold_prompt'), story, story.messages[:-recent])
        except (openai.APIError, requests.RequestException) as e:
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
        except (openai.APIError, requests.RequestException) as e:
            # Nothing is lost, it's tried again after the next fold
            logger.error(f"Failed to keep the story memory small: {e}")

    def _system_prompt(self) -> str:
        story = self._current_story()
        # The rules go last, small models follow what's closest to their reply
        return (f"Setting: {story.setting}\n"
                f"Main character: {self.config.get('character.name')}. {self.config.get('character.backstory')}\n"
                f"{story_memory(story.facts, story.chapters)}\n\n"
                f"{self.config.get('ai_settings.system_prompt')}")

    def _with_reminder(self, messages: List[Dict[str, str]]) -> List[Dict[str, str]]:
        request = messages[-1]['content']
        # A question to the game master gets a plain answer, not the story rules
        if request.lstrip().lower().startswith(QUESTION_PREFIX):
            return messages
        reminder = self.config.get('ai_settings.turn_reminder').format(name=self.config.get('character.name'))
        # Only sent, never saved, or the memory would fold it into the story
        return messages[:-1] + [{'role': 'user', 'content': f"{request}\n{reminder}"}]

    def _message_index(self, chat_index: int) -> Optional[int]:
        story = self._current_story()
        message_index = len(story.messages) - 1
        # From the end, the chat has no line for Continue's request
        for index in range(len(story.chat) - 1, chat_index, -1):
            continued = story.chat[index]['role'] == 'assistant' and (index == 0 or story.chat[index - 1]['role'] != 'user')
            message_index -= 2 if continued else 1
        return message_index if message_index >= 0 else None

    def _translate(self, text: str, source: str, target: str) -> str:
        try:
            return self._translate_or_raise(text, source, target)
        except TRANSLATION_ERRORS as e:
            logger.error(f"Failed to translate from {source} to {target}: {e}")
            return text

    def _translate_with_google(self, text: str, source: str, target: str) -> Optional[str]:
        return GoogleTranslator(source=source, target=target).translate(text)

    def _translate_or_raise(self, text: str, source: str, target: str) -> str:
        if source == target:
            return text
        # Text with no words in it comes back as None
        return _call_with_timeout(lambda: self._translate_with_google(text, source, target), TRANSLATION_TIMEOUT) or text

    def _translate_message(self, message: Dict[str, str], source: str, target: str) -> Dict[str, str]:
        return {'role': message['role'], 'content': self._translate_or_raise(message['content'], source, target)}

    def _load_story(self, name: str) -> Story:
        if not name or not is_valid_name(name):
            raise GameError(self._message('error_story_not_found'))
        try:
            return Story.load(self._stories_dir(), name)
        except FileNotFoundError:
            raise GameError(self._message('error_story_not_found'))
        except (ValueError, TypeError) as e:
            logger.error(f"Failed to read story {name}: {e}")
            raise GameError(self._message('error_story_broken'))

    def _current_story(self) -> Story:
        if self.story is None:
            raise GameError(self._message('error_no_story'))
        return self.story

    def _language_code(self, language: str) -> str:
        return self.config.get('game_options.languages')[language]

    def _stories_dir(self) -> str:
        return self.config.get('application_paths.stories_dir')

    def _provider_setting(self, provider: str, key: str) -> Any:
        return self.config.get(f'ai_settings.providers.{provider}.{key}')

    def _message(self, key: str) -> str:
        return self.config.get(f'user_messages.{key}')


def _trim_unfinished(reply: str) -> str:
    full = FULL_SENTENCES.match(reply.rstrip())
    return full.group(0) if full else reply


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
