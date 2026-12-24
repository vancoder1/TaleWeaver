import os
import sys
from urllib.request import getproxies_environment

from taleweaver.proxy import use_socks5

# Gradio reads the proxy as soon as it's imported
use_socks5()

import gradio as gr

from taleweaver.config import Config
from taleweaver.game import Game
from taleweaver.ui import LOOK, build_ui

from loguru import logger

LOG_FILE = 'logs/taleweaver.log'


def setup_logging() -> None:
    logger.remove()
    logger.add(sys.stderr, level='INFO')
    logger.add(LOG_FILE, level='INFO', rotation='5 MB', retention=5, encoding='utf-8')


def _launch(page: gr.Blocks) -> None:
    before = os.environ.get('no_proxy')
    # Gradio opens its own address first, and a VPN's proxy can't reach it
    os.environ['no_proxy'] = f"{getproxies_environment().get('no', '')},localhost,127.0.0.1"
    page.launch(inbrowser=True, prevent_thread_lock=True, **LOOK)
    # Left set, it hides the proxy from Windows settings and the providers can need it
    if before is None:
        del os.environ['no_proxy']
    else:
        os.environ['no_proxy'] = before
    page.block_thread()


def main() -> None:
    setup_logging()
    logger.info('TaleWeaver starting...')
    game = Game(Config())
    # Gradio's copies stay private too, in their own folder or exports with one name mix up
    os.environ.setdefault('GRADIO_TEMP_DIR', os.path.join(game.export_dir.name, 'gradio'))
    _launch(build_ui(game))


if __name__ == '__main__':
    main()
