import os
import re
import sys
from urllib.parse import urlsplit
from urllib.request import getproxies, getproxies_environment, proxy_bypass

import gradio as gr

from taleweaver.config import Config
from taleweaver.game import Game
from taleweaver.ui import LOOK, build_ui

from loguru import logger

LOG_FILE = 'logs/taleweaver.log'
# Windows and Linux settings don't say which SOCKS it is, and Python guesses 4
UNSURE_SOCKS = re.compile(r'socks(4a?)?://')


def setup_logging() -> None:
    logger.remove()
    logger.add(sys.stderr, level='INFO')
    logger.add(LOG_FILE, level='INFO', rotation='5 MB', retention=5, encoding='utf-8')


def _use_socks5(config: Config) -> None:
    proxies = getproxies()
    if not any(UNSURE_SOCKS.match(proxies.get(scheme, '')) for scheme in ('http', 'https', 'all')):
        return
    # With these set, nobody reads the Windows list of addresses that skip the proxy
    hosts = [urlsplit(provider['base_url']).hostname or '' for provider in config.get('ai_settings.providers').values()]
    skipped = [host for host in hosts if host and proxy_bypass(host)]
    for scheme, address in proxies.items():
        # The openai SDK only knows SOCKS5
        os.environ[f'{scheme}_proxy'] = UNSURE_SOCKS.sub('socks5h://', address)
    os.environ['no_proxy'] = ','.join([proxies.get('no', ''), *skipped])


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
    config = Config()
    _use_socks5(config)
    game = Game(config)
    # Gradio's copies stay private too, in their own folder or exports with one name mix up
    os.environ.setdefault('GRADIO_TEMP_DIR', os.path.join(game.export_dir.name, 'gradio'))
    _launch(build_ui(game))


if __name__ == '__main__':
    main()
