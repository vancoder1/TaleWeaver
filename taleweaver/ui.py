import functools
import os
import re
from typing import Any, Callable

import gradio as gr

from taleweaver.game import Game, GameError

CSS_PATH = os.path.join(os.path.dirname(__file__), 'ui.css')
THEME = gr.themes.Base(
    primary_hue=gr.themes.colors.stone,
    neutral_hue=gr.themes.colors.stone,
    radius_size=gr.themes.sizes.radius_sm,
    font=[gr.themes.Font(name) for name in ['Segoe UI', 'Helvetica Neue', 'Arial', 'sans-serif']],
).set(
    # The default greys are too faint to read on white
    body_text_color_subdued='*neutral_500',
    input_placeholder_color='*neutral_600',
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
EMPTY_STORY = 'Start a new story or load a saved one in the Library.'
WAITING_STORY = 'Waiting for the game master. If nothing comes, press Continue.'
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
    return f"## {_escape_markdown(game.story.name)}\nPlaying as {_escape_markdown(game.config.get('character.name'))}"


def _story_chat(game: Game) -> gr.Chatbot:
    if not game.story:
        return gr.Chatbot(value=[], type='messages', placeholder=EMPTY_STORY)
    return gr.Chatbot(value=game.story.chat, type='messages', placeholder=WAITING_STORY)


def _escape_markdown(text: str) -> str:
    return MARKDOWN_SPECIAL.sub(r'\\\1', text)


def build_ui(game: Game) -> gr.Blocks:
    languages = list(game.config.get('game_options.languages'))

    with gr.Blocks(theme=THEME, css_paths=CSS_PATH, title='TaleWeaver') as ui:
        gr.Markdown('# TaleWeaver', elem_id='logo')
        with gr.Tabs() as tabs:
            with gr.Tab('Story', id='play'):
                story_title = gr.Markdown(lambda: _story_title(game), elem_id='story-title')
                chat = gr.Chatbot(
                    type='messages', layout='panel', height='calc(100dvh - 300px)', min_height=240, show_label=False,
                    container=False, elem_id='story',
                )
                with gr.Row(equal_height=True, elem_id='actions'):
                    action = gr.Textbox(show_label=False, placeholder='What do you do?', max_lines=1, scale=1, min_width=200, container=False, elem_id='action')
                    act_button = gr.Button('Act', variant='primary', scale=0, min_width=80)
                    continue_button = gr.Button('Continue', scale=0, min_width=80)

            with gr.Tab('Library', id='library'):
                language = gr.Dropdown(label='Language', choices=languages, value=languages[0])
                with gr.Row():
                    with gr.Column(min_width=260):
                        saved_stories = gr.Dropdown(label='Saved story', choices=game.list_stories(), value=None)
                        load_button = gr.Button('Load')
                    with gr.Column(min_width=260):
                        story_name = gr.Textbox(label='Story name', placeholder='The Lost Crown', max_lines=1)
                        setting = gr.Textbox(label='Setting', lines=4, placeholder='A medieval kingdom on the edge of war...')
                        start_button = gr.Button('Start a new story', variant='primary')

            with gr.Tab('Character', id='character'):
                character_name = gr.Textbox(label='Character name', value=lambda: game.config.get('character.name'))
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
            return _story_chat(game), _story_title(game), stories, gr.Tabs(selected='play')

        @_show_errors
        def load(name: str, story_language: str) -> Any:
            game.load(name, story_language)
            return _story_chat(game), _story_title(game), gr.Tabs(selected='play')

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
        ui.load(lambda: _story_chat(game), None, chat)
        ui.load(lambda: gr.Dropdown(choices=game.list_stories()), None, saved_stories)

    return ui
