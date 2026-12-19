import functools
from typing import Any, Callable

import gradio as gr

from taleweaver.game import Game, GameError


def _show_errors(callback: Callable) -> Callable:
    # Only gr.Error shows its text to the player, anything else is a bare "Error"
    @functools.wraps(callback)
    def wrapper(*args: Any) -> Any:
        try:
            return callback(*args)
        except GameError as e:
            raise gr.Error(str(e))
    return wrapper


def build_ui(game: Game) -> gr.Blocks:
    languages = list(game.config.get('game_options.languages'))

    with gr.Blocks(theme=gr.themes.Soft(), title='TaleWeaver') as ui:
        gr.Markdown('# TaleWeaver')
        with gr.Tabs() as tabs:
            with gr.Tab('Stories', id='stories'):
                language = gr.Dropdown(label='Language', choices=languages, value=languages[0])
                with gr.Row():
                    with gr.Column():
                        gr.Markdown('### New story')
                        story_name = gr.Textbox(label='Name', placeholder='The Lost Crown')
                        setting = gr.Textbox(label='Setting', lines=4, placeholder='A medieval kingdom on the edge of war...')
                        start_button = gr.Button('Start', variant='primary')
                    with gr.Column():
                        gr.Markdown('### Saved stories')
                        saved_stories = gr.Dropdown(label='Story', choices=game.list_stories(), value=None)
                        load_button = gr.Button('Load')

            with gr.Tab('Play', id='play'):
                chat = gr.Chatbot(
                    value=lambda: game.story.chat if game.story else [],
                    type='messages', height=560, show_label=False,
                    placeholder='Start or load a story on the Stories tab.',
                )
                with gr.Row():
                    action = gr.Textbox(show_label=False, placeholder='What do you do?', scale=5)
                    act_button = gr.Button('Act', variant='primary', scale=1)
                    continue_button = gr.Button('Continue', scale=1)

            with gr.Tab('Settings', id='settings'):
                with gr.Row():
                    with gr.Column():
                        gr.Markdown('### Character')
                        character_name = gr.Textbox(label='Name', value=lambda: game.config.get('character.name'))
                        backstory = gr.Textbox(label='Backstory', lines=5, value=lambda: game.config.get('character.backstory'))
                        save_character_button = gr.Button('Save character', variant='primary')
                    with gr.Column():
                        gr.Markdown('### Groq')
                        api_key = gr.Textbox(label='API key', type='password', value=lambda: game.config.get('ai_settings.api_key'))
                        model = gr.Textbox(label='Model', value=lambda: game.config.get('ai_settings.model'))
                        system_prompt = gr.Textbox(label='Game master prompt', lines=8, value=lambda: game.config.get('ai_settings.system_prompt'))
                        save_ai_button = gr.Button('Save AI settings', variant='primary')

        @_show_errors
        def start(name: str, story_setting: str, story_language: str) -> Any:
            game.start(name, story_setting, story_language)
            return game.story.chat, gr.Dropdown(choices=game.list_stories(), value=game.story.name), gr.Tabs(selected='play')

        @_show_errors
        def load(name: str, story_language: str) -> Any:
            game.load(name, story_language)
            return game.story.chat, gr.Tabs(selected='play')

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
        def save_character(name: str, character_backstory: str) -> None:
            game.save_character(name, character_backstory)
            gr.Info('Character saved.')

        @_show_errors
        def save_ai_settings(key: str, model_name: str, prompt: str) -> None:
            game.save_ai_settings(key, model_name, prompt)
            gr.Info('AI settings saved.')

        # One story is played at a time, so these never run side by side
        start_button.click(start, [story_name, setting, language], [chat, saved_stories, tabs], concurrency_id='story').success(
            continue_story, None, chat, concurrency_id='story')
        # Loading in another language translates the whole chat, so only do it when the player picks one
        saved_stories.change(show_story_language, saved_stories, language)
        load_button.click(load, [saved_stories, language], [chat, tabs], concurrency_id='story')
        act_button.click(act, action, [chat, action], concurrency_id='story')
        action.submit(act, action, [chat, action], concurrency_id='story')
        continue_button.click(continue_story, None, chat, concurrency_id='story')
        save_character_button.click(save_character, [character_name, backstory])
        save_ai_button.click(save_ai_settings, [api_key, model, system_prompt])
        ui.load(lambda: gr.Dropdown(choices=game.list_stories()), None, saved_stories)

    return ui
