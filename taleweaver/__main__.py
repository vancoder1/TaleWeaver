import os
import sys

from taleweaver.config import Config
from taleweaver.game import Game
from taleweaver.ui import LOOK, build_ui

from loguru import logger

LOG_FILE = 'logs/taleweaver.log'


def setup_logging() -> None:
    logger.remove()
    logger.add(sys.stderr, level='INFO')
    logger.add(LOG_FILE, level='INFO', rotation='5 MB', retention=5, encoding='utf-8')


def main() -> None:
    setup_logging()
    logger.info('TaleWeaver starting...')
    game = Game(Config())
    # Gradio's copies stay private too, in their own folder or exports with one name mix up
    os.environ.setdefault('GRADIO_TEMP_DIR', os.path.join(game.export_dir.name, 'gradio'))
    build_ui(game).launch(inbrowser=True, **LOOK)


if __name__ == '__main__':
    main()
