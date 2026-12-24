import os
import re
from urllib.request import getproxies

# Windows and Linux settings don't say which SOCKS it is, and Python guesses 4
UNSURE_SOCKS = re.compile(r'socks(4a?)?://')


def use_socks5() -> None:
    proxies = getproxies()
    if not any(UNSURE_SOCKS.match(proxies.get(scheme, '')) for scheme in ('http', 'https', 'all')):
        return
    for scheme, address in proxies.items():
        # Gradio and the openai SDK only know SOCKS5
        os.environ[f'{scheme}_proxy'] = UNSURE_SOCKS.sub('socks5h://', address)
