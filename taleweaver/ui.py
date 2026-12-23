import functools
import os
import re
import threading
import time
from typing import Any, Callable, Dict, Iterator, List, Optional, Tuple

import gradio as gr

from taleweaver.game import OLLAMA, REPLY_OPTIONS, Game, GameError

from loguru import logger

NOTE_FACTS = r"(text, shown) => shown.split('\n')[0] + '\n' + text"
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
SETTING_PREVIEW = 300
# Saves, character cards, SillyTavern chats, KoboldAI saves and NovelAI scenarios
STORY_FILES = ['.json', '.png', '.charx', '.jsonl', '.scenario']
LORE_FILES = ['.json', '.png', '.charx', '.lorebook']
CARD_FILES = ['.png', '.json', '.charx']
# idea_1_name to idea_6_name and their settings in locales/
IDEAS = 6
# Story names can have underscores, which Markdown would turn into italics
MARKDOWN_SPECIAL = re.compile(r'([\\`*_{}\[\]<>()#+.!|~-])')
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


def _play(game: Game, turn: Iterator[List[Any]], acted: bool = False) -> Iterator[Any]:
    shown = gr.skip()
    try:
        for chat in turn:
            shown = _with_setting(game, chat)
            yield shown, gr.skip()
    except (GameError, OSError) as e:
        yield _story_chat(game), gr.skip()
        raise gr.Error(_error_text(game, e))
    # Only now, so after Stop or an error the action is still there to send again
    if acted:
        yield shown, ''


def _story_title(game: Game) -> str:
    if not game.story:
        return ''
    return f"## {_escape_markdown(game.story.name)}\n{game.text('playing_as', name=_escape_markdown(game.story.character['name']))}"


def _story_chat(game: Game) -> gr.Chatbot:
    if not game.story:
        return gr.Chatbot(value=[], type='messages', placeholder=game.text('empty_story'), feedback_options=[game.text('branch')])
    return gr.Chatbot(value=_with_setting(game, game.story.chat), type='messages', feedback_options=[game.text('branch')])


def _with_setting(game: Game, chat: List[Any]) -> List[Any]:
    # Gradio's Retry and Undo need a player line before the opening reply
    opening = {'role': 'user', 'content': game.story.setting.strip() or game.story.name}
    # The last reply can still be coming in, it's new text every time
    return [opening] + [_bold_dialogue(message, _bold_cached) for message in chat[:-1]] + [_bold_dialogue(message, _bold) for message in chat[-1:]]


def _bold_dialogue(message: Dict[str, Any], bold: Callable[[str], str]) -> Dict[str, Any]:
    if message['role'] != 'assistant':
        return message
    return {**message, 'content': bold(message['content'])}


def _bold(text: str) -> str:
    # A tag, as Markdown's ** isn't bold next to a letter, like in Chinese and Korean
    return re.sub(f'({DIALOGUE})', r'<strong>\1</strong>', text)


# Every piece of a reply redraws the whole story, the old turns don't change
_bold_cached = functools.lru_cache(maxsize=4096)(_bold)


def _unbold_dialogue(text: str) -> str:
    return re.sub(f'<strong>({DIALOGUE})</strong>', r'\1', text)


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


def _check_memory(game: Game, shown: Optional[Tuple[str, str, str]]) -> None:
    # A turn or a story loaded in another browser tab would be overwritten with old memory
    if game.story and shown != _memory_version(game):
        raise GameError(game.text('error_memory_changed'))


def _memory_version(game: Game) -> Tuple[str, str, str]:
    _, facts, chapters = _memory_texts(game)
    return game.story.name, facts, chapters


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


def build_ui(game: Game) -> gr.Blocks:
    languages = game.config.get('game_options.languages')
    # Every component with words on it and the text keys of those words
    translated = []
    # The pages where Stop was clicked during a Load
    stopped = set()
    # And the ones where it was clicked while an imported story was read
    stopped_reading = set()
    # What Stop sets while a new story is made from an old line, each click gets its own
    branches: Dict[str, threading.Event] = {}

    def say(component: Any, **keys: str) -> Any:
        # Kept, so switching the language can put the same words in another one
        translated.append((component, keys))
        for prop, key in keys.items():
            setattr(component, prop, game.text(key))
        return component

    def show_errors(callback: Callable) -> Callable:
        # Only gr.Error shows its text to the player, anything else is a bare "Error"
        @functools.wraps(callback)
        def wrapper(*args: Any) -> Any:
            try:
                return callback(*args)
            except (GameError, OSError) as e:
                raise gr.Error(_error_text(game, e))
        return wrapper

    # No usage reports to Gradio
    with gr.Blocks(theme=THEME, css_paths=CSS_PATH, title='TaleWeaver', analytics_enabled=False) as ui:
        gr.Markdown('# TaleWeaver', elem_id='logo')
        with gr.Tabs() as tabs:
            with say(gr.Tab('', id='play'), label='tab_story') as story_tab:
                story_title = gr.Markdown(lambda: _story_title(game), elem_id='story-title')
                chat = gr.Chatbot(
                    type='messages', layout='panel', height='calc(100dvh - 386px)', min_height=240, show_label=False,
                    container=False, editable='all', group_consecutive_messages=False, elem_id='story',
                )
                with gr.Row(visible=False, elem_id='versions') as versions:
                    earlier_button = say(gr.Button(size='sm', scale=0, min_width=150), value='earlier_version')
                    version_count = gr.Markdown(elem_id='version-count')
                    later_button = say(gr.Button(size='sm', scale=0, min_width=150), value='later_version')
                with gr.Row(equal_height=True, elem_id='actions'):
                    # Enter sends, Shift+Enter starts a new line, the box grows up to max_lines
                    action = say(gr.Textbox(
                        show_label=False, lines=1, max_lines=6, scale=1, min_width=200, container=False, elem_id='action',
                    ), placeholder='action_placeholder')
                    act_button = say(gr.Button(variant='primary', scale=0, min_width=130), value='act')
                    # In Act's place, so a click that comes as the reply ends doesn't hit Continue
                    stop_button = say(gr.Button(scale=0, min_width=130, visible=False, elem_id='stop'), value='stop')
                    continue_button = say(gr.Button(scale=0, min_width=130), value='continue')
                say(gr.Markdown(elem_id='hint'), value='action_hint')
                with say(gr.Accordion(open=False, visible=False, elem_id='story-facts'), label='facts_label') as facts_panel:
                    say(gr.Markdown(elem_id='facts-hint'), value='story_facts_hint')
                    story_facts = say(gr.Textbox(show_label=False, container=False, lines=4, max_lines=12), label='facts_label')

            with say(gr.Tab('', id='memory'), label='tab_memory') as memory_tab:
                say(gr.Markdown(elem_id='memory-hint'), value='memory_hint')
                note = say(gr.Textbox(lines=2), label='note_label', info='note_info', placeholder='note_placeholder')
                facts = say(gr.Textbox(lines=8), label='facts_label', info='facts_info')
                chapters = say(gr.Textbox(lines=8), label='chapters_label', info='chapters_info')
                lore = say(gr.Dataframe(
                    datatype=['str', 'str'], col_count=(2, 'fixed'), row_count=(1, 'dynamic'), type='array', interactive=True,
                    wrap=True, column_widths=['30%', '70%'], elem_id='lore',
                ), label='lore_label')
                say(gr.Markdown(elem_id='lore-hint'), value='lore_hint')
                context = gr.Markdown(elem_id='context')
                with gr.Row():
                    save_memory_button = say(gr.Button(variant='primary'), value='save_memory')
                    import_lore_button = say(gr.UploadButton(file_types=LORE_FILES), label='import_lore')

            with say(gr.Tab('', id='library'), label='tab_library') as library_tab:
                language = say(gr.Dropdown(choices=list(languages), value=game.language_name(game.interface_language())),
                               label='story_language', info='story_language_info')
                with gr.Row():
                    with gr.Column(min_width=260):
                        saved_stories = say(gr.Dropdown(choices=game.list_stories(), value=None), label='saved_story')
                        story_info = gr.Markdown(elem_id='story-info')
                        load_button = say(gr.Button(variant='primary'), value='load')
                        stop_load_button = say(gr.Button(visible=False), value='stop')
                        with gr.Row():
                            duplicate_button = say(gr.Button(size='sm', min_width=80), value='duplicate')
                            delete_button = say(gr.Button(size='sm', min_width=80), value='delete')
                        # Deleting takes a second click, the story goes to the trash
                        confirm_delete_button = say(gr.Button(variant='stop', size='sm', visible=False), value='confirm_delete_story')
                        with say(gr.Accordion(open=False), label='rename_and_download'):
                            new_name = say(gr.Textbox(max_lines=1), label='new_name')
                            rename_button = say(gr.Button(size='sm'), value='rename')
                            with gr.Row():
                                download_save = say(gr.DownloadButton(size='sm', min_width=80), label='download_save')
                                download_text = say(gr.DownloadButton(size='sm', min_width=80), label='download_text')
                    with gr.Column(min_width=260):
                        idea = say(gr.Dropdown(choices=_ideas(game), value=None), label='start_from_idea', info='start_from_idea_info')
                        story_name = say(gr.Textbox(max_lines=1), label='story_name', placeholder='story_name_placeholder')
                        setting = say(gr.Textbox(lines=4), label='setting', placeholder='setting_placeholder')
                        play_as = say(gr.Dropdown(choices=game.characters(), value=None), label='play_as')
                        start_button = say(gr.Button(variant='primary'), value='start')
                        import_button = say(gr.UploadButton(file_types=STORY_FILES, size='sm'), label='import_story')
                        stop_import_button = say(gr.Button(size='sm', visible=False), value='stop')

            with say(gr.Tab('', id='characters'), label='tab_characters') as characters_tab:
                characters = say(gr.Dropdown(choices=game.characters(), value=None), label='character')
                with gr.Row():
                    picture = say(gr.Image(type='filepath', height=240, width=180, scale=0, min_width=180, sources=['upload', 'clipboard']),
                                  label='picture')
                    with gr.Column():
                        character_name = say(gr.Textbox(max_lines=1), label='character_name', placeholder='character_name_placeholder')
                        backstory = say(gr.Textbox(lines=6), label='backstory', placeholder='backstory_placeholder')
                with gr.Row():
                    save_character_button = say(gr.Button(variant='primary'), value='save_character')
                    new_character_button = say(gr.Button(), value='new_character')
                    delete_character_button = say(gr.Button(), value='delete')
                    confirm_delete_character_button = say(gr.Button(variant='stop', visible=False), value='confirm_delete_character')
                with gr.Row():
                    import_character_button = say(gr.UploadButton(file_types=CARD_FILES, size='sm'), label='import_card')
                    download_card = say(gr.DownloadButton(size='sm', visible=False), label='download_card')
                say(gr.Markdown(elem_id='character-hint'), value='character_hint')

            with say(gr.Tab('', id='settings'), label='tab_settings') as settings_tab:
                interface_language = say(gr.Dropdown(choices=list(languages), value=game.language_name(game.interface_language())),
                                         label='interface_language')
                roll_dice = say(gr.Checkbox(value=lambda: game.config.get('game_options.roll_dice')), label='roll_dice', info='roll_dice_info')
                provider = say(gr.Dropdown(choices=game.providers(), value=None), label='provider')
                base_url = say(gr.Textbox(), label='server_address')
                api_key = say(gr.Textbox(type='password'), label='api_key')
                # Any other model can be typed in too, so the choices are the names themselves
                model = say(gr.Dropdown(choices=[], allow_custom_value=True), label='model')
                with gr.Row():
                    temperature = say(gr.Number(step=0.1, placeholder=NO_DEFAULT), label='temperature', info='temperature_info')
                    presence_penalty = say(gr.Number(step=0.1, placeholder=NO_DEFAULT), label='repetition', info='repetition_info')
                system_prompt = say(gr.Textbox(lines=8, value=lambda: game.config.get('ai_settings.system_prompt')), label='system_prompt')
                save_ai_button = say(gr.Button(variant='primary'), value='save_ai')

        def use_idea(number: int) -> Any:
            if not number:
                return gr.skip(), gr.skip()
            return game.text(f'idea_{number}_name'), game.text(f'idea_{number}_setting')

        def relabel() -> List[Any]:
            words = [gr.update(**{prop: game.text(key) for prop, key in keys.items()}) for _, keys in translated]
            language_name = game.language_name(game.interface_language())
            # The story language follows, most play in the language they read the page in
            return [*words, language_name, language_name, _story_title(game), _story_chat(game), gr.Dataframe(value=_lore_table(game)),
                    gr.Dropdown(choices=_ideas(game), value=None)]

        def show_language(request: gr.Request) -> List[Any]:
            try:
                game.use_browser_language(request.headers.get('accept-language', ''))
            except OSError as e:
                # Only a warning, the page still needs its words
                gr.Warning(_error_text(game, e))
            if game.config.broken_path:
                gr.Warning(game.text('settings_broken', path=game.config.broken_path))
            if game.bad_address:
                key = 'address_broken_ollama' if game.bad_address == OLLAMA else 'address_broken'
                gr.Warning(game.text(key, provider=game.bad_address, address=game.storyteller.base_url))
            return relabel()

        @show_errors
        def switch_language(name: str) -> List[Any]:
            game.set_interface_language(languages[name])
            return relabel()

        @show_errors
        def start(name: str, story_setting: str, story_language: str, character_name: str) -> Any:
            game.start(name, story_setting, story_language, character_name)
            return _story_chat(game), _story_title(game), gr.Tabs(selected='play')

        def show_stories() -> Any:
            return gr.Dropdown(choices=game.list_stories())

        def pick_story(name: str) -> Any:
            return gr.Dropdown(choices=game.list_stories(), value=name)

        def loading(name: str, story_language: str, request: gr.Request) -> Any:
            stopped.discard(request.session_hash)
            return (name, story_language, gr.Button(visible=False), gr.Button(visible=True, interactive=True),
                    gr.Button(interactive=False), gr.Tab(interactive=False))

        def close_story(request: gr.Request) -> Any:
            if request.session_hash in stopped:
                return gr.skip(), gr.skip()
            # A turn sent while the story loads would land in the loaded one
            return gr.Tabs(selected='library'), gr.Tab(interactive=False)

        def loaded() -> Any:
            return gr.Button(visible=True), gr.Button(visible=False), gr.Button(interactive=True), gr.Tab(interactive=True), gr.Tab(interactive=True)

        def stop_load(request: gr.Request) -> Any:
            stopped.add(request.session_hash)
            # The line being translated still has to come back
            return gr.Button(interactive=False)

        @show_errors
        def load(name: str, story_language: str, request: gr.Request, progress: gr.Progress = gr.Progress()) -> Any:
            def track(lines: List[Any]) -> Iterator[Any]:
                for line in progress.tqdm(lines, desc=game.text('translating'), unit=''):
                    yield line
                    # After each line, so the last one can be stopped too
                    if request.session_hash in stopped:
                        raise LoadStopped

            try:
                if request.session_hash in stopped:
                    raise LoadStopped
                game.load(name, story_language, track)
            except LoadStopped:
                gr.Info(game.text('loading_stopped'))
                return gr.skip(), gr.skip(), gr.skip()
            return _story_chat(game), _story_title(game), gr.Tabs(selected='play')

        def show_story(name: str) -> Any:
            delete_buttons = gr.Button(visible=True), gr.Button(visible=False)
            if not name:
                return gr.skip(), '', '', None, None, *delete_buttons
            try:
                # Picking a story only shows its language, translating waits for Load
                return (game.story_language(name) or gr.skip(), _story_info(game, name), name,
                        game.export_story(name), game.export_text(name), *delete_buttons)
            except (GameError, OSError) as e:
                # Emptied, or Download would still give the story picked before
                gr.Warning(_error_text(game, e))
                return gr.skip(), '', '', None, None, *delete_buttons

        def show_memory() -> Any:
            # Nothing to edit until a story is loaded
            texts = _memory_texts(game) if game.story else ('', '', '')
            boxes = [gr.Textbox(value=text, interactive=bool(game.story)) for text in texts]
            return *boxes, gr.Dataframe(value=_lore_table(game), interactive=bool(game.story)), _context_text(game), _memory_version(game) if game.story else None

        @show_errors
        def save_memory(story_note: str, story_facts: str, story_chapters: str, story_lore: Any, shown: Any) -> Any:
            _check_memory(game, shown)
            # A row added in the browser can come with empty cells
            rows = [(keys or '', text or '') for keys, text in story_lore]
            game.save_memory(story_note, story_facts.splitlines(), re.split(r'\n\s*\n', story_chapters), rows)
            gr.Info(game.text('memory_saved'))
            return show_memory()

        def ask_to_delete() -> Any:
            return gr.Button(visible=False), gr.Button(visible=True)

        @show_errors
        def delete_story(name: str) -> Any:
            game.delete_story(name)
            gr.Info(game.text('story_trashed', name=name, folder=game.config.get('application_paths.trash_dir')))
            return gr.Dropdown(choices=game.list_stories(), value=None), _story_chat(game), _story_title(game)

        @show_errors
        def rename_story(name: str, renamed: str) -> Any:
            game.rename_story(name, renamed)
            return pick_story(renamed.strip()), _story_title(game)

        @show_errors
        def duplicate_story(name: str) -> Any:
            return pick_story(game.duplicate_story(name))

        def reading(request: gr.Request) -> Any:
            stopped_reading.discard(request.session_hash)
            return gr.UploadButton(visible=False), gr.Button(visible=True, interactive=True)

        def read() -> Any:
            return gr.UploadButton(visible=True), gr.Button(visible=False)

        def stop_reading(request: gr.Request) -> Any:
            stopped_reading.add(request.session_hash)
            # The piece being read still has to come back
            return gr.Button(interactive=False)

        @show_errors
        def import_story(path: str, request: gr.Request, progress: gr.Progress = gr.Progress()) -> Any:
            track = functools.partial(progress.tqdm, desc=game.text('reading'), unit='')
            name, whole = game.import_story(path, track, lambda: request.session_hash in stopped_reading)
            if whole:
                gr.Info(game.text('imported', name=name))
            else:
                gr.Warning(game.text('imported_partly', name=name))
            return pick_story(name)

        def act(text: str) -> Any:
            if not text.strip():
                yield gr.skip(), gr.skip()
                return
            yield from _play(game, game.act(text), True)

        def act_or_continue(text: str) -> Any:
            # Enter on an empty line continues, like in AI Dungeon
            if not text.strip():
                yield from continue_story()
                return
            yield from act(text)

        def continue_story() -> Any:
            yield from _play(game, game.continue_story())

        def retry() -> Any:
            yield from _play(game, game.retry())

        def show_versions() -> Any:
            count = len(game.story.versions) if game.story else 0
            shown = game.story.version if game.story else 0
            return (gr.Row(visible=count > 1), gr.Button(interactive=shown > 0), f"{shown + 1} / {count}",
                    gr.Button(interactive=shown < count - 1))

        def show_facts(**props: Any) -> Any:
            text = '\n'.join(game.facts_hero_first()) if game.story else ''
            shown = f"{game.story.name}\n{text}" if game.story else ''
            return gr.Accordion(visible=bool(game.story)), gr.Textbox(value=text, **props), shown

        def show_other_facts(shown: str) -> Any:
            # Renamed, or another story was loaded in another browser tab
            if shown.partition('\n')[0] == (game.story.name if game.story else ''):
                return gr.skip(), gr.skip(), gr.skip()
            return show_facts()

        def show_below_story() -> Any:
            return *show_versions(), *show_facts()

        @show_errors
        def save_facts(text: str, shown: str) -> Any:
            name, _, facts_before = shown.partition('\n')
            # Leaving the box without a change isn't an edit
            if text == facts_before or not game.story:
                return gr.skip()
            if name != game.story.name:
                raise GameError(game.text('error_memory_changed'))
            try:
                game.change_facts(facts_before.splitlines(), text.splitlines())
            except OSError as e:
                # As before the edit, so leaving the box again tries again
                gr.Warning(_error_text(game, e))
                return shown
            return gr.skip()

        @show_errors
        def earlier_version() -> Any:
            game.switch_version(-1)
            return _story_chat(game), *show_versions()

        @show_errors
        def later_version() -> Any:
            game.switch_version(1)
            return _story_chat(game), *show_versions()

        @show_errors
        def undo(draft: str) -> Any:
            undone = game.undo()
            # Back in the box to fix and send again, unless a new action is typed there
            return _with_setting(game, game.story.chat), undone if undone and not draft.strip() else gr.skip()

        @show_errors
        def branch(index: int, request: gr.Request, progress: gr.Progress = gr.Progress()) -> Any:
            stop_reading_again = branches.get(request.session_hash)
            if not stop_reading_again:
                return gr.skip(), gr.skip()
            old_name = game.story.name if game.story else ''
            track = functools.partial(progress.tqdm, desc=game.text('reading'), unit='')
            try:
                whole = game.branch(index, track, stop_reading_again.is_set)
            finally:
                if branches.get(request.session_hash) is stop_reading_again:
                    del branches[request.session_hash]
            if whole:
                gr.Info(game.text('branched', name=game.story.name, old=old_name))
            elif whole is False:
                gr.Warning(game.text('branched_partly', name=game.story.name))
            return _story_chat(game), _story_title(game)

        @show_errors
        def edit(data: gr.EditData) -> Any:
            if data.index == 0:
                game.edit_setting(data.value)
            elif game.story.chat[data.index - 1]['role'] == 'assistant':
                game.edit(data.index - 1, _unbold_dialogue(data.value))
            else:
                game.edit(data.index - 1, data.value)
            return _with_setting(game, game.story.chat)

        def busy() -> Any:
            # The box too, or Enter would queue a turn that Stop can't reach
            return (gr.Button(visible=False), gr.Button(interactive=False), gr.Button(visible=True), gr.Textbox(interactive=False),
                    gr.skip(), gr.Button(interactive=False), gr.skip(), gr.Button(interactive=False), gr.skip(), gr.Textbox(interactive=False), gr.skip())

        def idle(facts_ready: bool = True) -> Any:
            return (gr.Button(visible=True), gr.Button(interactive=True), gr.Button(visible=False), gr.Textbox(interactive=True),
                    *show_versions(), *show_facts(interactive=facts_ready))

        def pick_line(data: gr.LikeData, request: gr.Request) -> Any:
            # Gradio sends the click twice
            branches.setdefault(request.session_hash, threading.Event())
            # The page has the setting as its first line
            return data.index - 1, *busy(), gr.Tab(interactive=False), gr.Button(interactive=False), gr.Button(interactive=False)

        def branched() -> Any:
            return *idle(), gr.Tab(interactive=True), gr.Button(interactive=True), gr.Button(interactive=True)

        def stop(request: gr.Request) -> Any:
            reading_again = branches.pop(request.session_hash, None)
            if reading_again:
                reading_again.set()
                return _story_chat(game), *branched()
            # The half-written reply was never saved, so the screen goes back to the save
            # The memory can still be on its way, the facts wait for it
            return _story_chat(game), *idle(facts_ready=False), gr.skip(), gr.skip(), gr.skip()

        @show_errors
        def show_characters(shown: Optional[str], playing: Optional[str]) -> Any:
            names = game.characters()
            selected = game.selected_character()
            # Keep what the player picked, unless that character is gone
            shown = shown if shown in names else selected
            playing = playing if playing in names else selected
            return gr.Dropdown(choices=names, value=shown), gr.Dropdown(choices=names, value=playing)

        @show_errors
        def show_character(name: str) -> Any:
            delete_buttons = gr.Button(visible=True), gr.Button(visible=False)
            if not name:
                return None, '', '', *delete_buttons, gr.DownloadButton(visible=False)
            character_backstory, character_picture = game.character(name)
            return (character_picture, name, character_backstory, *delete_buttons,
                    gr.DownloadButton(value=game.export_character(name), visible=True))

        @show_errors
        def import_character(path: str) -> Any:
            name = game.import_character(path)
            gr.Info(game.text('imported', name=name))
            return gr.Dropdown(choices=game.characters(), value=name), gr.Dropdown(choices=game.characters(), value=name)

        @show_errors
        def import_lore(path: str, story_lore: Any, shown: Any) -> Any:
            _check_memory(game, shown)
            count = game.import_lore(path)
            gr.Info(game.text('lore_added', count=count))
            # What was typed and not saved yet stays
            typed = [row for row in story_lore if any(row)]
            added = _lore_rows(game.story.lore[len(game.story.lore) - count:])
            rows = typed + [row for row in added if row not in typed]
            return gr.Dataframe(value=_lore_table(game, rows)), _context_text(game)

        def new_character() -> Any:
            return gr.Dropdown(value=None), None, '', ''

        @show_errors
        def save_character(name: str, character_backstory: str, character_picture: str) -> Any:
            game.save_character(name, character_backstory, character_picture)
            gr.Info(game.text('character_saved', name=name.strip()))
            return (gr.Dropdown(choices=game.characters(), value=name.strip()), gr.Dropdown(choices=game.characters(), value=name.strip()),
                    _story_title(game), gr.DownloadButton(value=game.export_character(name.strip()), visible=True))

        @show_errors
        def delete_character(name: str) -> Any:
            game.delete_character(name)
            return gr.Dropdown(choices=game.characters(), value=None), gr.Dropdown(choices=game.characters(), value=game.selected_character())

        def show_provider(name: str) -> Any:
            # The key itself never goes to the browser, only whether there is one
            address, _, model_name = game.provider_settings(name)
            return (address, gr.Textbox(value='', placeholder=_key_placeholder(game, name)),
                    gr.Dropdown(choices=game.models(name), value=model_name, info=game.model_description(name, model_name)),
                    *[gr.Number(value=game.reply_options(name).get(key), placeholder=str(game.reply_defaults(name).get(key, NO_DEFAULT)))
                      for key in REPLY_OPTIONS])

        def list_models(name: str) -> Any:
            return gr.Dropdown(choices=game.all_models(name)) if name else gr.skip()

        def describe_model(name: str, model_name: str) -> Any:
            return gr.Dropdown(info=game.model_description(name, model_name))

        @show_errors
        def save_ai_settings(name: str, address: str, key: str, model_name: str, prompt: str, *numbers: Optional[float]) -> None:
            game.save_ai_settings(name, address, key, model_name, prompt, *numbers)
            gr.Info(game.text('ai_saved'))

        version_controls = [versions, earlier_button, version_count, later_button]
        # The story's name, then its facts, a State would be read too late
        shown_facts = gr.Textbox(visible=False)
        facts_controls = [facts_panel, story_facts, shown_facts]
        below_story = [*version_controls, *facts_controls]
        controls = [act_button, continue_button, stop_button, action, *below_story]

        def play(trigger: Callable, callback: Callable, inputs: Any) -> Any:
            # One story is played at a time, so these never run side by side
            event = trigger(busy, None, controls, queue=False).then(callback, inputs, [chat, action], concurrency_id='story')
            event.then(idle, None, controls, queue=False)
            return event

        start_event = start_button.click(start, [story_name, setting, language, play_as], [chat, story_title, tabs], concurrency_id='story')
        playing = [
            play(start_event.success, continue_story, None),
            play(act_button.click, act, action),
            play(action.submit, act_or_continue, action),
            play(continue_button.click, continue_story, None),
            play(chat.retry, retry, None),
        ]
        picked_line = gr.State()
        # The memory on the screen is the old story's, saving it now would land in the new one
        branch_controls = [*controls, memory_tab, start_button, load_button]
        # Gradio calls it a like, the button says what it does
        branch_event = chat.like(pick_line, None, [picked_line, *branch_controls], queue=False).then(
            branch, picked_line, [chat, story_title], concurrency_id='story')
        branch_event.then(branched, None, branch_controls, queue=False)
        # Once more behind the reply, its last words can still arrive after Stop
        stop_button.click(stop, None, [chat, *branch_controls], cancels=[*playing, branch_event], queue=False).then(
            lambda: (_story_chat(game), *show_versions(), *show_facts(interactive=True), _story_title(game)), None, [chat, *below_story, story_title],
            concurrency_id='story', show_progress='hidden')
        # A turn does it in idle()
        update_versions = {'fn': show_versions, 'outputs': version_controls, 'queue': False}
        update_below_story = {'fn': show_below_story, 'outputs': below_story, 'queue': False}
        chat.undo(undo, action, [chat, action], concurrency_id='story').then(**update_versions)
        start_event.then(**update_below_story)
        chat.edit(edit, None, chat, concurrency_id='story')
        # Saved on leaving the box, so a click on Act can't lose it
        story_tab.select(show_other_facts, shown_facts, facts_controls, queue=False)
        story_facts.blur(save_facts, [story_facts, shown_facts], shown_facts, concurrency_id='story', trigger_mode='multiple', show_progress='hidden')
        # Already in the browser, a second change can come before the first is saved
        story_facts.blur(None, [story_facts, shown_facts], shown_facts, js=NOTE_FACTS, trigger_mode='multiple')
        earlier_button.click(earlier_version, None, [chat, *version_controls], concurrency_id='story')
        later_button.click(later_version, None, [chat, *version_controls], concurrency_id='story')
        # A new story is only saved with its first reply, which can come from Continue or Act
        library_tab.select(show_stories, None, saved_stories)
        story_outputs = [language, story_info, new_name, download_save, download_text, delete_button, confirm_delete_button]
        saved_stories.change(show_story, saved_stories, story_outputs)
        # The downloads are copies made when the story was picked, so make them again after playing
        library_tab.select(lambda name: show_story(name)[1:], saved_stories, story_outputs[1:])
        delete_button.click(ask_to_delete, None, [delete_button, confirm_delete_button], queue=False)
        confirm_delete_button.click(delete_story, saved_stories, [saved_stories, chat, story_title], concurrency_id='story').then(
            **update_below_story)
        rename_button.click(rename_story, [saved_stories, new_name], [saved_stories, story_title], concurrency_id='story')
        new_name.submit(rename_story, [saved_stories, new_name], [saved_stories, story_title], concurrency_id='story')
        duplicate_button.click(duplicate_story, saved_stories, saved_stories)
        # The AI reads a long chat first, in the same queue as the replies
        import_buttons = [import_button, stop_import_button]
        import_button.upload(reading, None, import_buttons, queue=False).then(
            import_story, import_button, saved_stories, concurrency_id='story'
        ).then(read, None, import_buttons, queue=False)
        stop_import_button.click(stop_reading, None, stop_import_button, queue=False)
        # A long story takes a while to translate, the progress shows over the saved story
        load_controls = [load_button, stop_load_button, start_button, memory_tab]
        # Kept at the click, the player can pick another story while this one waits for a reply
        picked = [gr.State(), gr.State()]
        load_button.click(loading, [saved_stories, language], [*picked, *load_controls], queue=False).then(
            # In the queue ahead of the load, so the Story tab stays open until a running reply is done
            close_story, None, [tabs, story_tab], concurrency_id='story'
        ).then(
            load, picked, [chat, story_title, tabs], concurrency_id='story', show_progress_on=saved_stories
        ).then(loaded, None, [*load_controls, story_tab], queue=False).then(**update_below_story)
        stop_load_button.click(stop_load, None, stop_load_button, queue=False)
        # The memory changes as the story is played, so it's read each time the tab opens
        memory_boxes = [note, facts, chapters, lore]
        shown_memory = gr.State()
        # Behind a reply, it can fold old turns into the memory first
        memory_tab.select(show_memory, None, [*memory_boxes, context, shown_memory], concurrency_id='story')
        save_memory_button.click(save_memory, [*memory_boxes, shown_memory], [*memory_boxes, context, shown_memory], concurrency_id='story').then(
            show_facts, None, facts_controls, queue=False)
        # Save has to wait for the new rows, or it would drop them
        import_lore_button.upload(lambda: gr.Button(interactive=False), None, save_memory_button, queue=False).then(
            import_lore, [import_lore_button, lore, shown_memory], [lore, context], concurrency_id='story').then(
            lambda: gr.Button(interactive=True), None, save_memory_button, queue=False)
        characters_tab.select(show_characters, [characters, play_as], [characters, play_as])
        library_tab.select(show_characters, [characters, play_as], [characters, play_as])
        characters.change(show_character, characters,
                          [picture, character_name, backstory, delete_character_button, confirm_delete_character_button, download_card])
        import_character_button.upload(import_character, import_character_button, [characters, play_as])
        new_character_button.click(new_character, None, [characters, picture, character_name, backstory], queue=False)
        save_character_button.click(save_character, [character_name, backstory, picture], [characters, play_as, story_title, download_card])
        delete_character_button.click(ask_to_delete, None, [delete_character_button, confirm_delete_character_button], queue=False)
        confirm_delete_character_button.click(delete_character, characters, [characters, play_as])
        # Switching provider shows its saved address, key and model, saving picks it
        provider_boxes = [base_url, api_key, model, temperature, presence_penalty]
        provider.change(show_provider, provider, provider_boxes)
        # Only while the settings are open, so loading the page doesn't ask any provider
        list_quietly = {'fn': list_models, 'inputs': provider, 'outputs': model, 'show_progress': 'hidden', 'trigger_mode': 'always_last'}
        provider.input(show_provider, provider, provider_boxes, trigger_mode='always_last').then(**list_quietly)
        settings_tab.select(**list_quietly)
        model.change(describe_model, [provider, model], model)
        save_ai_button.click(save_ai_settings, [provider, base_url, api_key, model, system_prompt, temperature, presence_penalty]).success(**list_quietly)
        ui.load(lambda: game.config.get('ai_settings.provider'), None, provider)
        ui.load(show_stories, None, saved_stories)
        ui.load(show_characters, [characters, play_as], [characters, play_as])
        relabeled = [component for component, _ in translated] + [language, interface_language, story_title, chat, lore, idea]
        idea.input(use_idea, idea, [story_name, setting])
        ui.load(show_language, None, relabeled).then(show_provider, provider, provider_boxes)
        ui.load(**update_below_story)
        # Only the player's own pick, a change from code would switch it back and forth
        roll_dice.input(show_errors(game.set_roll_dice), roll_dice, None)
        interface_language.input(switch_language, interface_language, relabeled).then(
            show_provider, provider, provider_boxes).then(show_story, saved_stories, story_outputs).then(**list_quietly)

    return ui
