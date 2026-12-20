import functools
import os
import re
from typing import Any, Callable

import gradio as gr

from taleweaver.game import Game, GameError

CSS_PATH = os.path.join(os.path.dirname(__file__), 'ui.css')
THEME = gr.themes.Base(
    primary_hue=gr.themes.colors.amber,
    neutral_hue=gr.themes.colors.stone,
    font=[gr.themes.GoogleFont('Inter'), 'sans-serif'],
).set(
    body_background_fill_dark='radial-gradient(ellipse at top, #292018 0%, #0c0a09 70%)',
    block_background_fill_dark='#171310',
)
# The story reads best on a dark page, and Gradio drops the class when the system goes light
FORCE_DARK = '''() => {
    const pin = () => document.body.classList.contains('dark') || document.body.classList.add('dark');
    pin();
    new MutationObserver(pin).observe(document.body, {attributes: true, attributeFilter: ['class']});
}'''
EMPTY_STORY = '### Your story starts here\nPick a saved story on the left, or start a new one.'
# Story names can have underscores, which Markdown would turn into italics
MARKDOWN_SPECIAL = re.compile(r'([\\`*_{}\[\]<>()#+.!|~-])')


def _show_errors(callback: Callable) -> Callable:
    # Only gr.Error shows its text to the player, anything else is a bare "Error"
    @functools.wraps(callback)
    def wrapper(*args: Any) -> Any:
        try:
            return callback(*args)
        except GameError as e:
            raise gr.Error(str(e))
    return wrapper


def _story_title(game: Game) -> str:
    if not game.story:
        return ''
    return f"## {_escape_markdown(game.story.name)}\nPlaying as **{_escape_markdown(game.config.get('character.name'))}**"


def _escape_markdown(text: str) -> str:
    return MARKDOWN_SPECIAL.sub(r'\\\1', text)


def build_ui(game: Game) -> gr.Blocks:
    languages = list(game.config.get('game_options.languages'))

    with gr.Blocks(theme=THEME, css_paths=CSS_PATH, js=FORCE_DARK, title='TaleWeaver') as ui:
        with gr.Sidebar(width=340):
            gr.Markdown('# TaleWeaver', elem_id='logo')
            language = gr.Dropdown(label='Language', choices=languages, value=languages[0])
            gr.Markdown('### Saved stories')
            saved_stories = gr.Dropdown(show_label=False, choices=game.list_stories(), value=None)
            load_button = gr.Button('Load')
            gr.Markdown('### New story')
            story_name = gr.Textbox(label='Name', placeholder='The Lost Crown')
            setting = gr.Textbox(label='Setting', lines=4, placeholder='A medieval kingdom on the edge of war...')
            start_button = gr.Button('Start', variant='primary')

        with gr.Tabs() as tabs:
            with gr.Tab('Story', id='play'):
                story_title = gr.Markdown(lambda: _story_title(game), elem_id='story-title')
                chat = gr.Chatbot(
                    value=lambda: game.story.chat if game.story else [],
                    type='messages', layout='panel', height='65vh', show_label=False,
                    placeholder=EMPTY_STORY, elem_id='story',
                )
                with gr.Row(equal_height=True):
                    action = gr.Textbox(show_label=False, placeholder='What do you do?', scale=6, autofocus=True)
                    act_button = gr.Button('Act', variant='primary', scale=1, min_width=90)
                    continue_button = gr.Button('Continue', scale=1, min_width=90)

            with gr.Tab('Character', id='character'):
                character_name = gr.Textbox(label='Name', value=lambda: game.config.get('character.name'))
                backstory = gr.Textbox(label='Backstory', lines=6, value=lambda: game.config.get('character.backstory'))
                save_character_button = gr.Button('Save character', variant='primary')

            with gr.Tab('Game master', id='settings'):
                api_key = gr.Textbox(label='Groq API key', type='password', value=lambda: game.config.get('ai_settings.api_key'))
                model = gr.Textbox(label='Model', value=lambda: game.config.get('ai_settings.model'))
                system_prompt = gr.Textbox(label='Game master prompt', lines=8, value=lambda: game.config.get('ai_settings.system_prompt'))
                save_ai_button = gr.Button('Save AI settings', variant='primary')

        @_show_errors
        def start(name: str, story_setting: str, story_language: str) -> Any:
            game.start(name, story_setting, story_language)
            stories = gr.Dropdown(choices=game.list_stories(), value=game.story.name)
            return game.story.chat, _story_title(game), stories, gr.Tabs(selected='play')

        @_show_errors
        def load(name: str, story_language: str) -> Any:
            game.load(name, story_language)
            return game.story.chat, _story_title(game), gr.Tabs(selected='play')

        @_show_errors
        def show_story_language(name: str) -> Any:
            if not name:
                return gr.skip()
            return game.story_language(name) or gr.skip()

        @_show_errors
        def act(text: str) -> Any:
            if not text.strip():
                return gr.skip(), gr.skip()
            game.act(text)
            return game.story.chat, ''

        @_show_errors
        def continue_story() -> Any:
            game.continue_story()
            return game.story.chat

        @_show_errors
        def save_character(name: str, character_backstory: str) -> Any:
            game.save_character(name, character_backstory)
            gr.Info('Character saved.')
            return _story_title(game)

        @_show_errors
        def save_ai_settings(key: str, model_name: str, prompt: str) -> None:
            game.save_ai_settings(key, model_name, prompt)
            gr.Info('AI settings saved.')

        # One story is played at a time, so these never run side by side
        start_button.click(start, [story_name, setting, language], [chat, story_title, saved_stories, tabs], concurrency_id='story').success(
            continue_story, None, chat, concurrency_id='story')
        # Picking a story only shows its language, translating waits for Load
        saved_stories.change(show_story_language, saved_stories, language)
        load_button.click(load, [saved_stories, language], [chat, story_title, tabs], concurrency_id='story')
        act_button.click(act, action, [chat, action], concurrency_id='story')
        action.submit(act, action, [chat, action], concurrency_id='story')
        continue_button.click(continue_story, None, chat, concurrency_id='story')
        save_character_button.click(save_character, [character_name, backstory], story_title)
        save_ai_button.click(save_ai_settings, [api_key, model, system_prompt])
        ui.load(lambda: gr.Dropdown(choices=game.list_stories()), None, saved_stories)

    return ui
