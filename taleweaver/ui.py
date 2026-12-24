import functools
import html
import itertools
import os
import re
import threading
import time
import zlib
from typing import Any, Callable, Dict, Iterator, List, Optional, Tuple

import gradio as gr

from taleweaver.book_formats import BOOK_FILES
from taleweaver.game import OLLAMA, REPLY_OPTIONS, Game, GameError

from loguru import logger

# A second change can come before the first is saved, so it's compared with what was sent last
SEND_FACTS = r"""(text, shown) => {
    const before = window.sentFacts?.shown === shown ? window.sentFacts.facts : shown
    window.sentFacts = {shown, facts: [...shown.split('\n', 2), text].join('\n')}
    return [text, before]
}"""
# An edit box stays open when the story changes, so send what the line first said
NOTE_EDIT = """() => {
    document.addEventListener('focusin', ({target}) => {
        if (!target.matches('#story textarea') || target.noted) return
        target.noted = true
        // A box can go away and come back with what was typed in it
        if (target.value !== window.typedLine) window.openedLine = target.value
    })
    document.addEventListener('input', ({target}) => {
        if (target.matches('#story textarea')) window.typedLine = target.value
    })
}"""
SEND_OPENED = """() => {
    window.typedLine = undefined
    return window.openedLine ?? ''
}"""
CSS_PATH = os.path.join(os.path.dirname(__file__), 'ui.css')
THEME = gr.themes.Base(
    primary_hue=gr.themes.colors.stone,
    neutral_hue=gr.themes.colors.stone,
    radius_size=gr.themes.sizes.radius_sm,
    font=[gr.themes.Font(name) for name in ['Segoe UI', 'Helvetica Neue', 'Arial', 'sans-serif']],
).set(
    # The default greys are too faint to read on white
    body_text_color_subdued='*neutral_500',
    input_placeholder_color='*neutral_500',
    input_placeholder_color_dark='*neutral_400',
    body_background_fill_dark='*neutral_950',
    block_background_fill_dark='*neutral_900',
    input_background_fill_dark='*neutral_800',
    button_primary_background_fill='*neutral_800',
    button_primary_background_fill_hover='*neutral_700',
    button_primary_background_fill_dark='*neutral_200',
    button_primary_background_fill_hover_dark='*neutral_50',
    button_primary_text_color_dark='*neutral_900',
    button_secondary_background_fill_dark='*neutral_800',
)
# Gradio takes these at launch
LOOK = {'theme': THEME, 'css_paths': CSS_PATH, 'js': NOTE_EDIT}
SETTING_PREVIEW = 300
# Gradio draws the whole story again for each update, a long one needs time between them
SECONDS_PER_LINE = 0.001
# Saves, character cards, SillyTavern chats, KoboldAI saves and NovelAI scenarios
STORY_FILES = ['.json', '.png', '.charx', '.jsonl', '.scenario']
LORE_FILES = ['.json', '.png', '.charx', '.lorebook']
CARD_FILES = ['.png', '.json', '.charx']
# idea_1_name to idea_6_name and their settings in locales/
IDEAS = 6
# Story names can have underscores, which Markdown would turn into italics
MARKDOWN_SPECIAL = re.compile(r'([\\`*_{}\[\]<>()#+.!|~-])')
# The page hides a <sigh> and the words after it, the few left out only style them
UNKNOWN_TAG = re.compile(r'<(?=[a-z/!?])(?!/?(?:b|i|em|strong|br)\s*/?>)', re.IGNORECASE)
# Can't be seen, and < in front of it isn't a tag anymore
NO_TAG = '<\u2060'
# Straight, curly, German, French and Japanese quotes, only shown in bold, never saved like that
DIALOGUE = r'"[^"\n]+"|“[^”\n]+”|„[^“\n]+“|«[^»\n]+»|「[^」\n]+」|『[^』\n]+』'


class LoadStopped(Exception):
    pass
# Gradio turns an empty number box into 0 when it has no placeholder either
NO_DEFAULT = ' '


def _error_text(game: Game, e: Exception) -> str:
    if isinstance(e, GameError):
        return str(e)
    logger.error(f"Failed to open or save a file: {e}")
    return game.text('error_file', problem=str(e))


def _chat_mark(game: Game) -> str:
    if not game.story:
        return ''
    return f"{game.story.name} {zlib.crc32(f'{game.story.setting}{game.story.chat}'.encode())}"


def _story_title(game: Game) -> str:
    if not game.story:
        return ''
    name = _escape_markdown(game.story.character['name'])
    title = _escape_markdown(game.story.book.get('title', ''))
    playing = game.text('playing_in_book', name=name, title=title) if title else game.text('playing_as', name=name)
    if game.book_missing():
        playing = f"{game.text('playing_as', name=name)}\n\n{game.text('book_gone', title=title)}"
    return f"## {_escape_markdown(game.story.name)}\n{playing}"


def _book_choices(game: Game) -> List[Tuple[str, str]]:
    return [(game.text('no_book'), ''), *((title, book_id) for book_id, title in game.books().items())]


def _story_chat(game: Game) -> gr.Chatbot:
    if not game.story:
        return gr.Chatbot(value=[], placeholder=game.text('empty_story'), feedback_options=[game.text('branch')])
    return gr.Chatbot(value=_with_setting(game, game.story.chat), feedback_options=[game.text('branch')])


def _with_setting(game: Game, chat: List[Any]) -> List[Any]:
    # Gradio's Retry and Undo need a player line before the opening reply
    opening = {'role': 'user', 'content': _show_tags(game.story.setting.strip()) or game.story.name}
    # The last reply can still be coming in, it's new text every time
    return [opening] + [_bold_dialogue(message, _bold_cached) for message in chat[:-1]] + [_bold_dialogue(message, _bold) for message in chat[-1:]]


def _bold_dialogue(message: Dict[str, Any], bold: Callable[[str], str]) -> Dict[str, Any]:
    if message['role'] != 'assistant':
        return {**message, 'content': _show_tags(message['content'])}
    return {**message, 'content': bold(message['content'])}


def _bold(text: str) -> str:
    # A tag, as Markdown's ** isn't bold next to a letter, like in Chinese and Korean
    return re.sub(f'({DIALOGUE})', r'<strong>\1</strong>', _show_tags(text))


def _show_tags(text: str) -> str:
    return UNKNOWN_TAG.sub(NO_TAG, text)


# Every piece of a reply redraws the whole story, the old turns don't change
_bold_cached = functools.lru_cache(maxsize=4096)(_bold)


def _plain_line(text: str) -> str:
    return re.sub(f'<strong>({DIALOGUE})</strong>', r'\1', text).replace(NO_TAG, '<')


def _memory_texts(game: Game) -> Tuple[str, str, str]:
    note, facts, chapters, _ = game.memory()
    return note, '\n'.join(facts), '\n\n'.join(chapters)


def _number(value: int) -> str:
    # A comma would be a decimal point in half of the languages
    return f"{value:,}".replace(',', '\u202f')


def _context_text(game: Game) -> str:
    if not game.story:
        return ''
    sizes = game.context_sizes()
    size = sum(sizes.values())
    limit = game.context_limit()
    if limit:
        words = game.text('context_of_limit', size=_number(size), limit=_number(limit))
    else:
        words = game.text('context_size', size=_number(size))
    if limit and size > limit:
        words = f"{words} **{game.text('context_full')}**"
    parts = ' · '.join(f"{game.text(key)} {_number(part)}" for key, part in sizes.items() if part)
    return f"{words}\n\n{parts}"


def _check_memory(game: Game, shown: Optional[Tuple[str, str]]) -> None:
    # A turn or a story loaded in another browser tab would be overwritten with old memory
    if game.story and shown != _memory_version(game):
        raise GameError(game.text('error_memory_changed'))


def _memory_version(game: Game) -> Tuple[str, str]:
    # The setting too, another story can have the name of a deleted one
    return game.story.name, str((game.story.setting, game.memory()))


def _lore_rows(lore: List[Dict[str, Any]]) -> List[List[str]]:
    return [[', '.join(entry['keys']), entry['text']] for entry in lore]


def _lore_table(game: Game, rows: Optional[List[List[str]]] = None) -> Dict[str, Any]:
    if rows is None:
        rows = _lore_rows(game.memory()[3]) if game.story else []
    # An empty row to type the first one in
    return {'data': rows or [['', '']], 'headers': [game.text('lore_keys'), game.text('lore_text')]}


def _key_placeholder(game: Game, provider: str) -> str:
    if provider == OLLAMA:
        return game.text('key_not_needed')
    return game.text('key_saved') if game.has_key(provider) else game.text('key_missing')


def _story_info(game: Game, name: str) -> str:
    setting, replies, played = game.story_info(name)
    preview = setting.strip()[:SETTING_PREVIEW] + ('...' if len(setting.strip()) > SETTING_PREVIEW else '')
    played = time.strftime('%Y-%m-%d %H:%M', time.localtime(played))
    return f"{game.text('story_info', date=played, replies=replies)}\n\n{_escape_markdown(preview)}"


def _ideas(game: Game) -> List[Tuple[str, int]]:
    return [(game.text(f'idea_{number}_name'), number) for number in range(1, IDEAS + 1)]


def _escape_markdown(text: str) -> str:
    return MARKDOWN_SPECIAL.sub(r'\\\1', text)


def _always_then(event: Any, *step: Any, **options: Any) -> Any:
    # Gradio skips .then after an error, and the page would stay locked
    event.failure(*step, **options)
    return event.then(*step, **options)


def _warn(text: str) -> None:
    # Gradio closes all the warnings together, when the first one's time is up
    gr.Warning(text, duration=None)


def _show_errors(callback: Callable) -> Callable:
    # Only gr.Error shows its text to the player, anything else is a bare "Error"
    @functools.wraps(callback)
    def wrapper(self: 'Page', *args: Any) -> Any:
        try:
            return callback(self, *args)
        except (GameError, OSError) as e:
            raise gr.Error(_error_text(self.game, e), print_exception=not isinstance(e, GameError))
    return wrapper


class Page:
    def __init__(self, game: Game) -> None:
        self.game = game
        self.languages = game.config.get('game_options.languages')
        # Every component with words on it and the text keys of those words
        self.translated = []
        # The pages where Stop was clicked during a Load
        self.stopped = set()
        # And the ones where it was clicked while an imported story was read
        self.stopped_reading = set()
        # What Stop sets while a new story is made from an old line, each click gets its own
        self.branches: Dict[str, threading.Event] = {}
        # The chat each page was last sent, an old page must not change the story
        self.marks: Dict[str, str] = {}
        # A number for each time the facts are sent, the same ones can come back after a change
        self.facts_sent = itertools.count(1)
        # No usage reports to Gradio
        with gr.Blocks(title='TaleWeaver', analytics_enabled=False) as self.ui:
            gr.Markdown('# TaleWeaver', elem_id='logo')
            with gr.Tabs() as self.tabs:
                self._add_story_tab()
                self._add_memory_tab()
                self._add_library_tab()
                self._add_characters_tab()
                self._add_settings_tab()
            self._connect_story()
            self._connect_library()
            self._connect_memory()
            self._connect_characters()
            self._connect_settings()

    def _say(self, component: Any, **keys: str) -> Any:
        # Kept, so switching the language can put the same words in another one
        self.translated.append((component, keys))
        for prop, key in keys.items():
            setattr(component, prop, self.game.text(key))
        return component

    def _add_story_tab(self) -> None:
        with self._say(gr.Tab('', id='play'), label='tab_story') as self.story_tab:
            self.story_title = gr.Markdown(lambda: _story_title(self.game), elem_id='story-title')
            self.chat = gr.Chatbot(
                layout='panel', height='calc(100dvh - 387px)', min_height=240, show_label=False,
                container=False, editable='all', group_consecutive_messages=False, elem_id='story',
                buttons=[], allow_tags=False,
            )
            with gr.Row(visible=False, elem_id='versions') as self.versions:
                self.earlier_button = self._say(gr.Button(size='sm', scale=0, min_width=150), value='earlier_version')
                self.version_count = gr.Markdown(elem_id='version-count')
                self.later_button = self._say(gr.Button(size='sm', scale=0, min_width=150), value='later_version')
            with gr.Row(equal_height=True, elem_id='actions'):
                # Enter sends, Shift+Enter starts a new line, the box grows up to max_lines
                self.action = self._say(gr.Textbox(
                    show_label=False, lines=1, max_lines=6, scale=1, min_width=200, container=False, elem_id='action',
                ), placeholder='action_placeholder')
                self.act_button = self._say(gr.Button(variant='primary', scale=0, min_width=130), value='act')
                # In Act's place, so a click that comes as the reply ends doesn't hit Continue
                self.stop_button = self._say(gr.Button(scale=0, min_width=130, visible=False, elem_id='stop'), value='stop')
                self.continue_button = self._say(gr.Button(scale=0, min_width=130), value='continue')
            self._say(gr.Markdown(elem_id='hint'), value='action_hint')
            with self._say(gr.Accordion(open=False, visible=False, elem_id='story-facts'), label='facts_label') as self.facts_panel:
                self._say(gr.Markdown(elem_id='facts-hint'), value='story_facts_hint')
                self.story_facts = self._say(gr.Textbox(show_label=False, container=False, lines=4, max_lines=12), label='facts_label')

    def _check_page(self, request: gr.Request) -> None:
        # Another browser tab can have moved the story on or opened a different one
        if not self.game.story or self.marks.get(request.session_hash) != _chat_mark(self.game):
            raise GameError(self.game.text('error_old_page' if self.game.story else 'error_no_story'))

    def _show_chat(self, request: gr.Request) -> gr.Chatbot:
        # Before the chat, a change in between then only makes the page look old
        self.marks[request.session_hash] = _chat_mark(self.game)
        return _story_chat(self.game)

    def _newer_chat(self, request: gr.Request) -> Any:
        return gr.skip() if self.marks.get(request.session_hash) == _chat_mark(self.game) else self._show_chat(request)

    def _play(self, turn: Iterator[List[Any]], request: gr.Request, acted: bool = False) -> Iterator[Any]:
        messages = gr.skip()
        shown_at = 0
        try:
            self._check_page(request)
            for chat in turn:
                messages = _with_setting(self.game, chat)
                if time.monotonic() - shown_at > len(chat) * SECONDS_PER_LINE:
                    yield messages, gr.skip()
                    shown_at = time.monotonic()
                else:
                    # Stop can only cut in at a yield
                    yield gr.skip(), gr.skip()
        except (GameError, OSError) as e:
            yield self._show_chat(request), gr.skip()
            raise gr.Error(_error_text(self.game, e), print_exception=not isinstance(e, GameError))
        self.marks[request.session_hash] = _chat_mark(self.game)
        # Only now, so after Stop or an error the action is still there to send again
        yield messages, '' if acted else gr.skip()

    def act(self, text: str, request: gr.Request) -> Any:
        if not text.strip():
            yield gr.skip(), gr.skip()
            return
        yield from self._play(self.game.act(text), request, True)

    def act_or_continue(self, text: str, request: gr.Request) -> Any:
        # Enter on an empty line continues, like in AI Dungeon
        if not text.strip():
            yield from self.continue_story(request)
            return
        yield from self.act(text, request)

    def continue_story(self, request: gr.Request) -> Any:
        yield from self._play(self.game.continue_story(), request)

    def retry(self, request: gr.Request) -> Any:
        yield from self._play(self.game.retry(), request)

    def busy(self) -> Any:
        # The box too, or Enter would queue a turn that Stop can't reach
        return (gr.Button(visible=False), gr.Button(interactive=False), gr.Button(visible=True), gr.Textbox(interactive=False),
                gr.skip(), gr.Button(interactive=False), gr.skip(), gr.Button(interactive=False), gr.skip(), gr.Textbox(interactive=False),
                gr.skip(), gr.skip())

    def idle(self, facts_ready: bool = True) -> Any:
        return (gr.Button(visible=True), gr.Button(interactive=True), gr.Button(visible=False), gr.Textbox(interactive=True),
                *self.show_versions(), *self.show_facts(interactive=facts_ready))

    def played(self, request: gr.Request) -> Any:
        return self._newer_chat(request), *self.idle()

    def stop(self, request: gr.Request) -> Any:
        reading_again = self.branches.pop(request.session_hash, None)
        if reading_again:
            reading_again.set()
            return self._show_chat(request), *self.idle(), gr.Tab(interactive=True), gr.Button(interactive=True), gr.Button(interactive=True)
        # The half-written reply was never saved, so the screen goes back to the save
        # The memory can still be on its way, the facts wait for it
        return self._show_chat(request), *self.idle(facts_ready=False), gr.skip(), gr.skip(), gr.skip()

    def stopped_turn(self, request: gr.Request) -> Any:
        return self._show_chat(request), *self.show_versions(), *self.show_facts(interactive=True)

    @_show_errors
    def undo(self, draft: str, request: gr.Request) -> Any:
        self._check_page(request)
        undone = self.game.undo()
        # Back in the box to fix and send again, unless a new action is typed there
        return self._show_chat(request), undone if undone and not draft.strip() else gr.skip()

    def edit(self, opened: str, data: gr.EditData, request: gr.Request) -> Any:
        if data.value == data.previous_value:
            return gr.skip()
        text = _plain_line(data.value)
        try:
            self._check_page(request)
            messages = _with_setting(self.game, self.game.story.chat)[data.index:data.index + 1]
            # Only the words, Gradio changes the spaces around the lines
            if [message['content'].split() for message in messages] != [opened.split()]:
                raise GameError(self.game.text('error_old_line'))
            if data.index == 0:
                self.game.edit_setting(text)
            else:
                self.game.edit(data.index - 1, text)
        except (GameError, OSError) as e:
            # The chat goes back to the save, the new text stays here to copy until the next edit
            _warn(f"{_error_text(self.game, e)}<br><br>{html.escape(text)}")
            return _story_chat(self.game)
        return self._show_chat(request)

    def show_versions(self) -> Any:
        count = len(self.game.story.versions) if self.game.story else 0
        shown = self.game.story.version if self.game.story else 0
        return (gr.Row(visible=count > 1), gr.Button(interactive=shown > 0), f"{shown + 1} / {count}",
                gr.Button(interactive=shown < count - 1))

    @_show_errors
    def earlier_version(self, request: gr.Request) -> Any:
        self._check_page(request)
        self.game.switch_version(-1)
        return self._show_chat(request), *self.show_versions()

    @_show_errors
    def later_version(self, request: gr.Request) -> Any:
        self._check_page(request)
        self.game.switch_version(1)
        return self._show_chat(request), *self.show_versions()

    def _shown_facts(self, text: str) -> str:
        return f"{self.game.story.name}\n{next(self.facts_sent)}\n{text}" if self.game.story else ''

    def show_facts(self, **props: Any) -> Any:
        text = '\n'.join(self.game.facts_hero_first()) if self.game.story else ''
        return gr.Accordion(visible=bool(self.game.story)), gr.Textbox(value=text, **props), self._shown_facts(text), _story_title(self.game)

    def catch_up(self, request: gr.Request) -> Any:
        # Renamed, or changed in another browser tab
        if self.marks.get(request.session_hash) == _chat_mark(self.game):
            return [gr.skip()] * 9
        return self.show_below_story(request)

    def show_below_story(self, request: gr.Request) -> Any:
        return self._newer_chat(request), *self.show_versions(), *self.show_facts()

    @_show_errors
    def save_facts(self, text: str, shown: str) -> Any:
        if not shown or not self.game.story:
            return gr.skip()
        name, _, facts_before = shown.split('\n', 2)
        # Leaving the box without a change isn't an edit
        if text == facts_before:
            return gr.skip()
        if name != self.game.story.name:
            raise GameError(self.game.text('error_memory_changed'))
        try:
            self.game.change_facts(facts_before.splitlines(), text.splitlines())
        except OSError as e:
            # As before the edit, so leaving the box again tries again
            _warn(_error_text(self.game, e))
            return self._shown_facts(facts_before)
        return gr.skip()

    def pick_line(self, data: gr.LikeData, request: gr.Request) -> Any:
        # Gradio sends the click twice
        self.branches.setdefault(request.session_hash, threading.Event())
        # The page has the setting as its first line
        return data.index - 1, *self.busy(), gr.Tab(interactive=False), gr.Button(interactive=False), gr.Button(interactive=False)

    @_show_errors
    def branch(self, index: int, request: gr.Request, progress: gr.Progress = gr.Progress()) -> Any:
        stop_reading_again = self.branches.get(request.session_hash)
        if not stop_reading_again:
            return gr.skip(), gr.skip()
        old_name = self.game.story.name if self.game.story else ''
        track = functools.partial(progress.tqdm, desc=self.game.text('reading'), unit='')
        try:
            self._check_page(request)
            whole = self.game.branch(index, track, stop_reading_again.is_set)
        finally:
            if self.branches.get(request.session_hash) is stop_reading_again:
                del self.branches[request.session_hash]
        if whole:
            gr.Info(self.game.text('branched', name=self.game.story.name, old=old_name))
        elif whole is False:
            _warn(self.game.text('branched_partly', name=self.game.story.name))
        return self._show_chat(request), _story_title(self.game)

    def branched(self, request: gr.Request) -> Any:
        return *self.played(request), gr.Tab(interactive=True), gr.Button(interactive=True), gr.Button(interactive=True)

    def _connect_story(self) -> None:
        version_controls = [self.versions, self.earlier_button, self.version_count, self.later_button]
        # The story's name, then its facts, a State would be read too late
        shown_facts = gr.Textbox(value='', visible=False)
        below_story = [*version_controls, self.facts_panel, self.story_facts, shown_facts, self.story_title]
        controls = [self.act_button, self.continue_button, self.stop_button, self.action, *below_story]
        quietly = {'queue': False, 'show_progress': 'hidden'}
        catch_up = {'fn': self.catch_up, 'outputs': [self.chat, *below_story], **quietly}

        def play(trigger: Callable, callback: Callable, inputs: Any) -> Any:
            # One story is played at a time, so these never run side by side
            event = trigger(self.busy, None, controls, queue=False).then(
                callback, inputs, [self.chat, self.action], concurrency_id='story')
            _always_then(event, self.played, None, [self.chat, *controls], **quietly)
            return event

        # Like Load, what is sent while Start waits still goes to the old story
        picked = [gr.State() for _ in range(5)]
        start_controls = [self.start_button, self.load_button, self.memory_tab]
        start_event = self.start_button.click(
            self.starting, [self.story_name, self.setting, self.language, self.play_as, self.book], [*picked, *start_controls], queue=False
        ).success(
            self.close_story, None, [self.tabs, self.story_tab], concurrency_id='story', show_progress_on=self.setting
        ).then(
            self.start, picked, [self.chat, self.story_title, self.tabs], concurrency_id='story', show_progress_on=self.setting)
        _always_then(start_event, self.started, None, [*start_controls, self.story_tab], queue=False)
        playing = [
            play(start_event.success, self.continue_story, None),
            play(self.act_button.click, self.act, self.action),
            play(self.action.submit, self.act_or_continue, self.action),
            play(self.continue_button.click, self.continue_story, None),
            play(self.chat.retry, self.retry, None),
        ]
        picked_line = gr.State()
        # The memory on the screen is the old story's, saving it now would land in the new one
        branch_controls = [*controls, self.memory_tab, self.start_button, self.load_button]
        # Gradio calls it a like, the button says what it does
        branch_event = self.chat.like(self.pick_line, None, [picked_line, *branch_controls], queue=False).then(
            self.branch, picked_line, [self.chat, self.story_title], concurrency_id='story')
        _always_then(branch_event, self.branched, None, [self.chat, *branch_controls], **quietly)
        # Once more behind the reply, its last words can still arrive after Stop
        self.stop_button.click(self.stop, None, [self.chat, *branch_controls], cancels=[*playing, branch_event], queue=False).then(
            self.stopped_turn,
            None, [self.chat, *below_story], concurrency_id='story', show_progress='hidden')
        # A turn does it in idle()
        update_versions = {'fn': self.show_versions, 'outputs': version_controls, 'queue': False}
        self.update_below_story = {
            'fn': self.show_below_story, 'outputs': [self.chat, *below_story], **quietly}
        undo_event = self.chat.undo(self.undo, self.action, [self.chat, self.action], concurrency_id='story')
        _always_then(undo_event, **update_versions)
        _always_then(undo_event, **catch_up)
        start_event.then(**self.update_below_story)
        opened_line = gr.Textbox(value='', visible=False)
        _always_then(self.chat.edit(self.edit, opened_line, self.chat, js=SEND_OPENED, concurrency_id='story'), **catch_up)
        # Saved on leaving the box, so a click on Act can't lose it
        self.story_tab.select(**catch_up)
        self.story_facts.blur(
            self.save_facts, [self.story_facts, shown_facts], shown_facts, js=SEND_FACTS,
            concurrency_id='story', trigger_mode='multiple', show_progress='hidden')
        for click, switch in ((self.earlier_button.click, self.earlier_version), (self.later_button.click, self.later_version)):
            _always_then(click(switch, None, [self.chat, *version_controls], concurrency_id='story'), **catch_up)

    def _add_memory_tab(self) -> None:
        with self._say(gr.Tab('', id='memory'), label='tab_memory') as self.memory_tab:
            self._say(gr.Markdown(elem_id='memory-hint'), value='memory_hint')
            self.note = self._say(gr.Textbox(lines=2), label='note_label', info='note_info', placeholder='note_placeholder')
            self.facts = self._say(gr.Textbox(lines=8), label='facts_label', info='facts_info')
            self.chapters = self._say(gr.Textbox(lines=8), label='chapters_label', info='chapters_info')
            self.lore = self._say(gr.Dataframe(
                datatype=['str', 'str'], column_count=(2, 'fixed'), row_count=1, type='array', interactive=True,
                wrap=True, column_widths=['30%', '70%'], elem_id='lore', buttons=[],
            ), label='lore_label')
            self._say(gr.Markdown(elem_id='lore-hint'), value='lore_hint')
            self.context = gr.Markdown(elem_id='context')
            with gr.Row():
                self.save_memory_button = self._say(gr.Button(variant='primary'), value='save_memory')
                self.import_lore_button = self._say(gr.UploadButton(file_types=LORE_FILES), label='import_lore')

    def show_memory(self) -> Any:
        # Nothing to edit until a story is loaded
        texts = _memory_texts(self.game) if self.game.story else ('', '', '')
        boxes = [gr.Textbox(value=text, interactive=bool(self.game.story)) for text in texts]
        return (*boxes, gr.Dataframe(value=_lore_table(self.game), interactive=bool(self.game.story)), _context_text(self.game),
                _memory_version(self.game) if self.game.story else None)

    @_show_errors
    def save_memory(self, story_note: str, story_facts: str, story_chapters: str, story_lore: Any, shown: Any) -> Any:
        _check_memory(self.game, shown)
        # A row added in the browser can come with empty cells
        rows = [(keys or '', text or '') for keys, text in story_lore]
        self.game.save_memory(story_note, story_facts.splitlines(), re.split(r'\n\s*\n', story_chapters), rows)
        gr.Info(self.game.text('memory_saved'))
        return self.show_memory()

    @_show_errors
    def import_lore(self, path: str, story_lore: Any, shown: Any) -> Any:
        _check_memory(self.game, shown)
        count = self.game.import_lore(path)
        gr.Info(self.game.text('lore_added', count=count))
        # What was typed and not saved yet stays
        typed = [row for row in story_lore if any(row)]
        added = _lore_rows(self.game.story.lore[len(self.game.story.lore) - count:])
        rows = typed + [row for row in added if row not in typed]
        return gr.Dataframe(value=_lore_table(self.game, rows)), _context_text(self.game), _memory_version(self.game)

    def _connect_memory(self) -> None:
        # The memory changes as the story is played, so it's read each time the tab opens
        memory_boxes = [self.note, self.facts, self.chapters, self.lore]
        shown_memory = gr.State()
        # Behind a reply, it can fold old turns into the memory first
        self.memory_tab.select(self.show_memory, None, [*memory_boxes, self.context, shown_memory], concurrency_id='story')
        self.save_memory_button.click(
            self.save_memory, [*memory_boxes, shown_memory], [*memory_boxes, self.context, shown_memory], concurrency_id='story'
        ).then(**self.update_below_story)
        # Save has to wait for the new rows, or it would drop them
        import_event = self.import_lore_button.upload(
            lambda: gr.Button(interactive=False), None, self.save_memory_button, queue=False
        ).then(
            self.import_lore, [self.import_lore_button, self.lore, shown_memory], [self.lore, self.context, shown_memory], concurrency_id='story')
        _always_then(import_event, lambda: gr.Button(interactive=True), None, self.save_memory_button, queue=False)

    def _add_library_tab(self) -> None:
        with self._say(gr.Tab('', id='library'), label='tab_library') as self.library_tab:
            self.language = self._say(gr.Dropdown(choices=list(self.languages), value=self.game.language_name(self.game.interface_language())),
                           label='story_language', info='story_language_info')
            with gr.Row():
                with gr.Column(min_width=260):
                    self.saved_stories = self._say(gr.Dropdown(choices=self.game.list_stories(), value=None), label='saved_story')
                    self.story_info = gr.Markdown(elem_id='story-info')
                    self.load_button = self._say(gr.Button(variant='primary'), value='load')
                    self.stop_load_button = self._say(gr.Button(visible=False), value='stop')
                    with gr.Row():
                        self.duplicate_button = self._say(gr.Button(size='sm', min_width=80), value='duplicate')
                        self.delete_button = self._say(gr.Button(size='sm', min_width=80), value='delete')
                    # Deleting takes a second click, the story goes to the trash
                    self.confirm_delete_button = self._say(gr.Button(variant='stop', size='sm', visible=False), value='confirm_delete_story')
                    with self._say(gr.Accordion(open=False), label='rename_and_download'):
                        self.new_name = self._say(gr.Textbox(max_lines=1), label='new_name')
                        self.rename_button = self._say(gr.Button(size='sm'), value='rename')
                        with gr.Row():
                            self.download_save = self._say(gr.DownloadButton(size='sm', min_width=80), label='download_save')
                            self.download_text = self._say(gr.DownloadButton(size='sm', min_width=80), label='download_text')
                with gr.Column(min_width=260):
                    self.idea = self._say(gr.Dropdown(choices=_ideas(self.game), value=None), label='start_from_idea', info='start_from_idea_info')
                    self.story_name = self._say(gr.Textbox(max_lines=1), label='story_name', placeholder='story_name_placeholder')
                    self.setting = self._say(gr.Textbox(lines=4), label='setting', placeholder='setting_placeholder')
                    self.play_as = self._say(gr.Dropdown(choices=self.game.characters(), value=None), label='play_as')
                    self.book = self._say(gr.Dropdown(choices=_book_choices(self.game), value=''), label='book', info='book_info')
                    with self._say(gr.Accordion(open=False), label='books'):
                        self.add_book_button = self._say(gr.UploadButton(file_types=BOOK_FILES, size='sm'), label='add_book')
                        self._say(gr.Markdown(elem_id='books-hint'), value='books_hint')
                        self.book_size = gr.Markdown(elem_id='book-size')
                        self.delete_book_button = self._say(gr.Button(size='sm', visible=False), value='delete')
                        self.confirm_delete_book_button = self._say(gr.Button(variant='stop', size='sm', visible=False), value='confirm_delete_story')
                    self.start_button = self._say(gr.Button(variant='primary'), value='start')
                    self.import_button = self._say(gr.UploadButton(file_types=STORY_FILES, size='sm'), label='import_story')
                    self.stop_import_button = self._say(gr.Button(size='sm', visible=False), value='stop')

    def use_idea(self, number: int) -> Any:
        if not number:
            return gr.skip(), gr.skip()
        return self.game.text(f'idea_{number}_name'), self.game.text(f'idea_{number}_setting')

    def starting(self, name: str, story_setting: str, story_language: str, character_name: str, book_id: str, request: gr.Request) -> Any:
        # Left from a Load that was stopped, close_story would do nothing
        self.stopped.discard(request.session_hash)
        return (name, story_setting, story_language, character_name, book_id,
                gr.Button(interactive=False), gr.Button(interactive=False), gr.Tab(interactive=False))

    def started(self) -> Any:
        return gr.Button(interactive=True), gr.Button(interactive=True), gr.Tab(interactive=True), gr.Tab(interactive=True)

    @_show_errors
    def start(self, name: str, story_setting: str, story_language: str, character_name: str, book_id: str, request: gr.Request) -> Any:
        self.game.start(name, story_setting, story_language, character_name, book_id)
        return self._show_chat(request), _story_title(self.game), gr.Tabs(selected='play')

    def show_stories(self) -> Any:
        return gr.Dropdown(choices=self.game.list_stories())

    def pick_story(self, name: str) -> Any:
        return gr.Dropdown(choices=self.game.list_stories(), value=name)

    def loading(self, name: str, story_language: str, request: gr.Request) -> Any:
        self.stopped.discard(request.session_hash)
        return (name, story_language, gr.Button(visible=False), gr.Button(visible=True, interactive=True),
                gr.Button(interactive=False), gr.Tab(interactive=False))

    def close_story(self, request: gr.Request) -> Any:
        if request.session_hash in self.stopped:
            return gr.skip(), gr.skip()
        # A turn sent while the story loads would land in the loaded one
        return gr.Tabs(selected='library'), gr.Tab(interactive=False)

    def loaded(self) -> Any:
        return gr.Button(visible=True), gr.Button(visible=False), gr.Button(interactive=True), gr.Tab(interactive=True), gr.Tab(interactive=True)

    def stop_load(self, request: gr.Request) -> Any:
        self.stopped.add(request.session_hash)
        # The line being translated still has to come back
        return gr.Button(interactive=False)

    @_show_errors
    def load(self, name: str, story_language: str, request: gr.Request, progress: gr.Progress = gr.Progress()) -> Any:
        def track(lines: List[Any]) -> Iterator[Any]:
            for line in progress.tqdm(lines, desc=self.game.text('translating'), unit=''):
                yield line
                # After each line, so the last one can be stopped too
                if request.session_hash in self.stopped:
                    raise LoadStopped

        try:
            if request.session_hash in self.stopped:
                raise LoadStopped
            self.game.load(name, story_language, track)
        except LoadStopped:
            gr.Info(self.game.text('loading_stopped'))
            return gr.skip(), gr.skip(), gr.skip()
        return self._show_chat(request), _story_title(self.game), gr.Tabs(selected='play')

    def show_story(self, name: str) -> Any:
        delete_buttons = gr.Button(visible=True), gr.Button(visible=False)
        if not name:
            return gr.skip(), '', '', None, None, *delete_buttons
        try:
            # Picking a story only shows its language, translating waits for Load
            return (self.game.story_language(name) or gr.skip(), _story_info(self.game, name), name,
                    self.game.export_story(name), self.game.export_text(name), *delete_buttons)
        except (GameError, OSError) as e:
            # Emptied, or Download would still give the story picked before
            _warn(_error_text(self.game, e))
            return gr.skip(), '', '', None, None, *delete_buttons

    def ask_to_delete(self) -> Any:
        return gr.Button(visible=False), gr.Button(visible=True)

    @_show_errors
    def delete_story(self, name: str, request: gr.Request) -> Any:
        self.game.delete_story(name)
        gr.Info(self.game.text('story_trashed', name=name, folder=self.game.config.get('application_paths.trash_dir')))
        return gr.Dropdown(choices=self.game.list_stories(), value=None), self._show_chat(request), _story_title(self.game)

    @_show_errors
    def rename_story(self, name: str, renamed: str, request: gr.Request) -> Any:
        self.game.rename_story(name, renamed)
        return self.pick_story(renamed.strip()), self._show_chat(request), _story_title(self.game)

    @_show_errors
    def duplicate_story(self, name: str) -> Any:
        return self.pick_story(self.game.duplicate_story(name))

    def reading(self, request: gr.Request) -> Any:
        self.stopped_reading.discard(request.session_hash)
        return gr.UploadButton(visible=False), gr.Button(visible=True, interactive=True)

    def read(self) -> Any:
        return gr.UploadButton(visible=True), gr.Button(visible=False)

    def stop_reading(self, request: gr.Request) -> Any:
        self.stopped_reading.add(request.session_hash)
        # The piece being read still has to come back
        return gr.Button(interactive=False)

    @_show_errors
    def import_story(self, path: str, request: gr.Request, progress: gr.Progress = gr.Progress()) -> Any:
        track = functools.partial(progress.tqdm, desc=self.game.text('reading'), unit='')
        name, whole = self.game.import_story(path, track, lambda: request.session_hash in self.stopped_reading)
        if whole:
            gr.Info(self.game.text('imported', name=name))
        else:
            _warn(self.game.text('imported_partly', name=name))
        return self.pick_story(name)

    def show_books(self, picked: Optional[str]) -> Any:
        # Another tab can have deleted the one picked here
        return gr.Dropdown(choices=_book_choices(self.game), value=picked if picked in self.game.books() else '')

    @_show_errors
    def show_book(self, book_id: Optional[str]) -> Any:
        title = self.game.books().get(book_id)
        if title is None:
            return '', gr.Button(visible=False), gr.Button(visible=False)
        size = self.game.text('book_size', title=_escape_markdown(title), size=_number(self.game.book_size(book_id)))
        return size, gr.Button(visible=True), gr.Button(visible=False)

    @_show_errors
    def add_book(self, path: str) -> Any:
        book_id = self.game.import_book(path)
        gr.Info(self.game.text('book_added', title=self.game.books()[book_id]))
        # A story can have been missing this one
        return gr.Dropdown(choices=_book_choices(self.game), value=book_id), _story_title(self.game)

    @_show_errors
    def delete_book(self, book_id: str) -> Any:
        title = self.game.books().get(book_id)
        self.game.delete_book(book_id)
        gr.Info(self.game.text('story_trashed', name=title, folder=self.game.config.get('application_paths.trash_dir')))
        return gr.Dropdown(choices=_book_choices(self.game), value=''), _story_title(self.game)

    def _connect_books(self) -> None:
        self.update_books = {'fn': self.show_books, 'inputs': self.book, 'outputs': self.book}
        self.library_tab.select(**self.update_books)
        book_buttons = [self.delete_book_button, self.confirm_delete_book_button]
        self.book.change(self.show_book, self.book, [self.book_size, *book_buttons])
        self.add_book_button.upload(self.add_book, self.add_book_button, [self.book, self.story_title], show_progress_on=self.book)
        self.delete_book_button.click(self.ask_to_delete, None, book_buttons, queue=False)
        self.confirm_delete_book_button.click(self.delete_book, self.book, [self.book, self.story_title], concurrency_id='story')

    def _connect_library(self) -> None:
        self._connect_books()
        # A new story is only saved with its first reply, which can come from Continue or Act
        # One method object each, so Gradio runs them one after another
        self.update_stories = {'fn': self.show_stories, 'outputs': self.saved_stories}
        self.library_tab.select(**self.update_stories)
        story_outputs = [self.language, self.story_info, self.new_name, self.download_save, self.download_text,
                         self.delete_button, self.confirm_delete_button]
        self.update_story_info = {'fn': self.show_story, 'inputs': self.saved_stories, 'outputs': story_outputs}
        self.saved_stories.change(**self.update_story_info)
        # The downloads are copies made when the story was picked, so make them again after playing
        self.library_tab.select(lambda name: self.show_story(name)[1:], self.saved_stories, story_outputs[1:])
        self.delete_button.click(self.ask_to_delete, None, [self.delete_button, self.confirm_delete_button], queue=False)
        self.confirm_delete_button.click(
            self.delete_story, self.saved_stories, [self.saved_stories, self.chat, self.story_title], concurrency_id='story'
        ).then(**self.update_below_story)
        for renaming in (self.rename_button.click, self.new_name.submit):
            renaming(
                self.rename_story, [self.saved_stories, self.new_name], [self.saved_stories, self.chat, self.story_title],
                concurrency_id='story'
            ).then(**self.update_below_story)
        self.duplicate_button.click(self.duplicate_story, self.saved_stories, self.saved_stories)
        # The AI reads a long chat first, in the same queue as the replies
        import_buttons = [self.import_button, self.stop_import_button]
        import_event = self.import_button.upload(self.reading, None, import_buttons, queue=False).then(
            self.import_story, self.import_button, self.saved_stories, concurrency_id='story')
        _always_then(import_event, self.read, None, import_buttons, queue=False)
        self.stop_import_button.click(self.stop_reading, None, self.stop_import_button, queue=False)
        # A long story takes a while to translate, the progress shows over the saved story
        load_controls = [self.load_button, self.stop_load_button, self.start_button, self.memory_tab]
        # Kept at the click, the player can pick another story while this one waits for a reply
        picked = [gr.State(), gr.State()]
        load_event = self.load_button.click(self.loading, [self.saved_stories, self.language], [*picked, *load_controls], queue=False).then(
            # In the queue ahead of the load, so the Story tab stays open until a running reply is done
            self.close_story, None, [self.tabs, self.story_tab], concurrency_id='story'
        ).then(
            self.load, picked, [self.chat, self.story_title, self.tabs], concurrency_id='story', show_progress_on=self.saved_stories)
        _always_then(load_event, self.loaded, None, [*load_controls, self.story_tab], queue=False).then(**self.update_below_story)
        self.stop_load_button.click(self.stop_load, None, self.stop_load_button, queue=False)

    def _add_characters_tab(self) -> None:
        with self._say(gr.Tab('', id='characters'), label='tab_characters') as self.characters_tab:
            self.characters = self._say(gr.Dropdown(choices=self.game.characters(), value=None), label='character')
            with gr.Row():
                self.picture = self._say(gr.Image(type='filepath', height=240, width=180, scale=0, min_width=180, sources=['upload', 'clipboard']),
                              label='picture')
                with gr.Column():
                    self.character_name = self._say(gr.Textbox(max_lines=1), label='character_name', placeholder='character_name_placeholder')
                    self.backstory = self._say(gr.Textbox(lines=6), label='backstory', placeholder='backstory_placeholder')
            with gr.Row():
                self.save_character_button = self._say(gr.Button(variant='primary'), value='save_character')
                self.new_character_button = self._say(gr.Button(), value='new_character')
                self.delete_character_button = self._say(gr.Button(), value='delete')
                self.confirm_delete_character_button = self._say(gr.Button(variant='stop', visible=False), value='confirm_delete_character')
            with gr.Row():
                self.import_character_button = self._say(gr.UploadButton(file_types=CARD_FILES, size='sm'), label='import_card')
                self.download_card = self._say(gr.DownloadButton(size='sm', visible=False), label='download_card')
            self._say(gr.Markdown(elem_id='character-hint'), value='character_hint')

    @_show_errors
    def show_characters(self, shown: Optional[str], playing: Optional[str], name: Optional[str], character_backstory: Optional[str],
                        character_picture: Optional[str]) -> Any:
        names = self.game.characters()
        selected = self.game.selected_character()
        # Keep what the player picked, unless that character is gone
        # The boxes are None until the page has filled them in
        new = shown is None and ((name or '').strip() or (character_backstory or '').strip() or character_picture)
        shown = shown if shown in names or new else selected
        playing = playing if playing in names else selected
        return gr.Dropdown(choices=names, value=shown), gr.Dropdown(choices=names, value=playing)

    @_show_errors
    def show_character(self, name: str) -> Any:
        delete_buttons = gr.Button(visible=True), gr.Button(visible=False)
        if not name:
            return None, '', '', *delete_buttons, gr.DownloadButton(visible=False)
        character_backstory, character_picture = self.game.character(name)
        return (character_picture, name, character_backstory, *delete_buttons,
                gr.DownloadButton(value=self.game.export_character(name), visible=True))

    @_show_errors
    def import_character(self, path: str) -> Any:
        name = self.game.import_character(path)
        gr.Info(self.game.text('imported', name=name))
        return gr.Dropdown(choices=self.game.characters(), value=name), gr.Dropdown(choices=self.game.characters(), value=name)

    def new_character(self) -> Any:
        return gr.Dropdown(value=None), None, '', ''

    @_show_errors
    def save_character(self, name: str, character_backstory: str, character_picture: str, picked: Optional[str]) -> Any:
        others = [other.lower() for other in self.game.characters() if other != picked]
        # Linux can have a Bob and a bob, the one picked can always be changed
        if name.strip() != picked and name.strip().lower() in others:
            raise GameError(self.game.text('error_character_exists'))
        self.game.save_character(name, character_backstory, character_picture)
        gr.Info(self.game.text('character_saved', name=name.strip()))
        return (gr.Dropdown(choices=self.game.characters(), value=name.strip()), gr.Dropdown(choices=self.game.characters(), value=name.strip()),
                _story_title(self.game), gr.DownloadButton(value=self.game.export_character(name.strip()), visible=True))

    @_show_errors
    def delete_character(self, name: str) -> Any:
        self.game.delete_character(name)
        return (gr.Dropdown(choices=self.game.characters(), value=None),
                gr.Dropdown(choices=self.game.characters(), value=self.game.selected_character()))

    def _connect_characters(self) -> None:
        self.update_characters = {'fn': self.show_characters, 'inputs': [self.characters, self.play_as, self.character_name, self.backstory, self.picture],
                                  'outputs': [self.characters, self.play_as]}
        self.characters_tab.select(**self.update_characters)
        self.library_tab.select(**self.update_characters)
        self.characters.change(self.show_character, self.characters,
                               [self.picture, self.character_name, self.backstory, self.delete_character_button,
                                self.confirm_delete_character_button, self.download_card])
        self.import_character_button.upload(self.import_character, self.import_character_button, [self.characters, self.play_as])
        self.new_character_button.click(self.new_character, None, [self.characters, self.picture, self.character_name, self.backstory], queue=False)
        self.save_character_button.click(
            self.save_character, [self.character_name, self.backstory, self.picture, self.characters],
            [self.characters, self.play_as, self.story_title, self.download_card])
        self.delete_character_button.click(
            self.ask_to_delete, None, [self.delete_character_button, self.confirm_delete_character_button], queue=False)
        self.confirm_delete_character_button.click(self.delete_character, self.characters, [self.characters, self.play_as])

    def _add_settings_tab(self) -> None:
        with self._say(gr.Tab('', id='settings'), label='tab_settings') as self.settings_tab:
            self.interface_language = self._say(gr.Dropdown(
                choices=list(self.languages), value=self.game.language_name(self.game.interface_language()),
            ), label='interface_language')
            self.roll_dice = self._say(gr.Checkbox(
                value=lambda: self.game.config.get('game_options.roll_dice'),
            ), label='roll_dice', info='roll_dice_info')
            self.provider = self._say(gr.Dropdown(choices=self.game.providers(), value=None), label='provider')
            self.base_url = self._say(gr.Textbox(), label='server_address')
            self.api_key = self._say(gr.Textbox(type='password'), label='api_key')
            # Any other model can be typed in too, so the choices are the names themselves
            self.model = self._say(gr.Dropdown(choices=[], allow_custom_value=True), label='model')
            with gr.Row():
                self.temperature = self._say(gr.Number(step=0.1, placeholder=NO_DEFAULT), label='temperature', info='temperature_info')
                self.presence_penalty = self._say(gr.Number(step=0.1, placeholder=NO_DEFAULT), label='repetition', info='repetition_info')
            self.system_prompt = self._say(gr.Textbox(lines=8, value=lambda: self.game.config.get('ai_settings.system_prompt')), label='system_prompt')
            self.save_ai_button = self._say(gr.Button(variant='primary'), value='save_ai')

    def relabel(self, request: gr.Request) -> List[Any]:
        words = [gr.update(**{prop: self.game.text(key) for prop, key in keys.items()}) for _, keys in self.translated]
        language_name = self.game.language_name(self.game.interface_language())
        # The story language follows, most play in the language they read the page in
        return [*words, language_name, language_name, _story_title(self.game), self._show_chat(request),
                gr.Dataframe(value=_lore_table(self.game)), gr.Dropdown(choices=_ideas(self.game), value=None),
                gr.Dropdown(choices=_book_choices(self.game))]

    def show_language(self, request: gr.Request) -> List[Any]:
        try:
            self.game.use_browser_language(request.headers.get('accept-language', ''))
        except OSError as e:
            # Only a warning, the page still needs its words
            _warn(_error_text(self.game, e))
        if self.game.config.broken_path:
            _warn(self.game.text('settings_broken', path=self.game.config.broken_path))
        if self.game.bad_address:
            key = 'address_broken_ollama' if self.game.bad_address == OLLAMA else 'address_broken'
            _warn(self.game.text(key, provider=self.game.bad_address, address=self.game.storyteller.base_url))
        return self.relabel(request)

    @_show_errors
    def switch_language(self, name: str, request: gr.Request) -> List[Any]:
        self.game.set_interface_language(self.languages[name])
        return self.relabel(request)

    def show_provider(self, name: Optional[str]) -> Any:
        # Still empty while the page loads, it comes back here once it's filled in
        if not name:
            return [gr.skip()] * 5
        # The key itself never goes to the browser, only whether there is one
        address, _, model_name = self.game.provider_settings(name)
        return (address, gr.Textbox(value='', placeholder=_key_placeholder(self.game, name)),
                gr.Dropdown(choices=self.game.models(name), value=model_name, info=self.game.model_description(name, model_name)),
                *[gr.Number(value=self.game.reply_options(name).get(key), placeholder=str(self.game.reply_defaults(name).get(key, NO_DEFAULT)))
                  for key in REPLY_OPTIONS])

    def list_models(self, name: str) -> Any:
        return gr.Dropdown(choices=self.game.all_models(name)) if name else gr.skip()

    def describe_model(self, name: str, model_name: str) -> Any:
        return gr.Dropdown(info=self.game.model_description(name, model_name))

    @_show_errors
    def save_ai_settings(self, name: str, address: str, key: str, model_name: str, prompt: str, *numbers: Optional[float]) -> None:
        self.game.save_ai_settings(name, address, key, model_name, prompt, *numbers)
        gr.Info(self.game.text('ai_saved'))

    @_show_errors
    def set_roll_dice(self, roll: bool) -> None:
        self.game.set_roll_dice(roll)

    def _connect_settings(self) -> None:
        # Switching provider shows its saved address, key and model, saving picks it
        provider_boxes = [self.base_url, self.api_key, self.model, self.temperature, self.presence_penalty]
        # In turn too, or a slower one could show another provider's address
        update_provider = {'fn': self.show_provider, 'inputs': self.provider, 'outputs': provider_boxes}
        self.provider.change(**update_provider)
        # Only while the settings are open, so loading the page doesn't ask any provider
        list_quietly = {'fn': self.list_models, 'inputs': self.provider, 'outputs': self.model, 'show_progress': 'hidden',
                        'trigger_mode': 'always_last'}
        self.provider.input(**update_provider, trigger_mode='always_last').then(**list_quietly)
        self.settings_tab.select(**list_quietly)
        self.model.change(self.describe_model, [self.provider, self.model], self.model)
        self.save_ai_button.click(
            self.save_ai_settings,
            [self.provider, self.base_url, self.api_key, self.model, self.system_prompt, self.temperature, self.presence_penalty]
        ).success(**list_quietly)
        self.ui.load(lambda: self.game.config.get('ai_settings.provider'), None, self.provider)
        self.ui.load(**self.update_stories)
        self.ui.load(**self.update_books)
        self.ui.load(**self.update_characters)
        relabeled = [component for component, _ in self.translated] + [
            self.language, self.interface_language, self.story_title, self.chat, self.lore, self.idea, self.book]
        self.idea.input(self.use_idea, self.idea, [self.story_name, self.setting])
        self.ui.load(self.show_language, None, relabeled).then(**update_provider)
        self.ui.load(**self.update_below_story)
        self.roll_dice.input(self.set_roll_dice, self.roll_dice, None)
        # Only the player's own pick, a change from code would switch it back and forth
        self.interface_language.input(self.switch_language, self.interface_language, relabeled).then(
            **update_provider).then(**self.update_story_info).then(**list_quietly)


def build_ui(game: Game) -> gr.Blocks:
    return Page(game).ui
