import json
import re
import sys
import time
import urllib.request
from contextlib import closing
from typing import Any, Dict, Iterator, List, Optional, Tuple
from urllib.parse import urlsplit

import openai
import requests
from openai import OpenAI

from loguru import logger

# A local model can take minutes to load and answer on a slow PC
OLLAMA_TIMEOUT = 600
# Seconds between tries, free providers are often busy for a moment and a VPN drops out
BUSY_WAITS = (1, 3, 6)
# A try that failed after this many seconds would take as long again
PATIENCE = 60
# The model box works without the list, so it isn't worth a long wait
LIST_TIMEOUT = 5
THIS_PC = ('localhost', '127.0.0.1', '::1')
NO_PROXIES = {'http': None, 'https': None, 'all': None}
# Why a reply ended, when it ended too early
CUT_OFF = ('length', 'content_filter')
# These make pictures, sound or numbers, not a story
OTHER_MODELS = re.compile(r'embed|image|imagen|veo|tts|audio|whisper|rerank', re.IGNORECASE)


def list_ollama_models(base_url: str) -> List[str]:
    models = _get_list(f"{base_url.rstrip('/')}/api/tags", {}, 'models', 'name')
    return [model.removesuffix(':latest') for model in models]


def list_online_models(base_url: str, api_key: str) -> List[str]:
    models = _get_list(f"{base_url.rstrip('/')}/models", {'Authorization': f"Bearer {api_key}"}, 'data', 'id')
    # Google puts models/ in front, but takes the name without it
    return [model.removeprefix('models/') for model in models]


def _proxies(url: str) -> Optional[Dict[str, None]]:
    # A VPN's proxy can't reach this PC, any other address goes by the system's settings
    host = urlsplit(url).hostname or ''
    return NO_PROXIES if host in THIS_PC or _skips_proxy(host) else None


def _skips_proxy(host: str) -> bool:
    # Nobody else reads this list once proxy.py has set the proxy
    return sys.platform == 'win32' and bool(urllib.request.proxy_bypass_registry(host))


def _get_list(url: str, headers: Dict[str, str], key: str, name: str) -> List[str]:
    response = requests.get(url, headers=headers, timeout=LIST_TIMEOUT, proxies=_proxies(url))
    response.raise_for_status()
    answer = response.json()
    models = answer.get(key) if isinstance(answer, dict) else None
    names = [model[name] for model in models or [] if isinstance(model, dict) and isinstance(model.get(name), str)]
    return [name for name in names if not OTHER_MODELS.search(name)]


class Storyteller:
    def __init__(self, base_url: str, api_key: str, model: str, extra_body: Dict[str, Any], reply_options: Dict[str, float]):
        self.model = model
        # Settings only that model knows, Google's sit in an extra_body of their own inside this one
        self.extra_body = extra_body
        self.reply_options = reply_options
        self.client = self._initialize_client(base_url, api_key)

    def _initialize_client(self, base_url: str, api_key: str) -> OpenAI:
        # Always pass the key, or an OPENAI_API_KEY on the PC gets sent to another site
        # Its own retries can sleep for minutes and Stop can't cut in, _ask() does them
        http_client = openai.DefaultHttpxClient(trust_env=False) if _proxies(base_url) else None
        return OpenAI(base_url=base_url, api_key=api_key, max_retries=0, http_client=http_client)

    def tell(self, system_prompt: str, messages: List[Dict[str, str]], schema: Optional[Dict[str, Any]] = None) -> str:
        # No response_format, not every free provider takes it
        response = next(answer for answer in self._ask(system_prompt, messages) if answer)
        # Some free providers answer with no choices at all, the game treats it as empty
        self.cut_off = bool(response.choices) and response.choices[0].finish_reason in CUT_OFF
        return response.choices[0].message.content if response.choices else ''

    def stream(self, system_prompt: str, messages: List[Dict[str, str]]) -> Iterator[str]:
        self.cut_off = False
        for response in self._ask(system_prompt, messages, stream=True, **self.reply_options):
            if not response:
                yield ''
                continue
            first, rest = response
            with closing(rest):
                yield first
                try:
                    yield from rest
                except openai.APIConnectionError as e:
                    self._add_problem(e, repr(e.__cause__))
                    raise

    def _ask(self, system_prompt: str, messages: List[Dict[str, str]], **options: Any) -> Iterator[Any]:
        for wait in BUSY_WAITS:
            started = time.monotonic()
            try:
                response = self._request(system_prompt, messages, **options)
            except (openai.InternalServerError, openai.APIConnectionError) as e:
                if time.monotonic() - started > PATIENCE:
                    raise
                logger.error(f"Failed to get an answer, trying again in {wait} seconds: {e}")
            else:
                yield response
                return
            # Nothing yet, but Stop can cut in every second
            yield None
            for _ in range(wait):
                time.sleep(1)
                yield None
        yield self._request(system_prompt, messages, **options)

    def _request(self, system_prompt: str, messages: List[Dict[str, str]], **options: Any) -> Any:
        try:
            response = self.client.chat.completions.create(
                model=self.model,
                messages=[{'role': 'system', 'content': system_prompt}, *messages],
                extra_body=self.extra_body,
                **options,
            )
            return self._first_word(response) if options.get('stream') else response
        except openai.APIStatusError as e:
            # Google puts its errors in a list, and openai leaves out what they say
            if isinstance(e.body, list):
                self._add_problem(e, str(e.body))
            raise
        except openai.APIConnectionError as e:
            self._add_problem(e, repr(e.__cause__))
            raise

    def _add_problem(self, error: openai.APIError, problem: str) -> None:
        # A bad key can be quoted there, and errors go to the log
        error.args = (f"{error} - {problem.replace(self.client.api_key.strip(), '***')}",)

    def _first_word(self, stream: Any) -> Tuple[str, Iterator[str]]:
        # Read while _ask() can still try again, later the reply would start over
        pieces = self._read(stream)
        return next(pieces, ''), pieces

    def _read(self, stream: Any) -> Iterator[str]:
        # Closing it on Stop hangs up, so the provider stops writing too
        with stream as response:
            for chunk in response:
                # Some providers end with a chunk that has no choices, only the usage
                if not chunk.choices:
                    continue
                if chunk.choices[0].finish_reason:
                    self.cut_off = chunk.choices[0].finish_reason in CUT_OFF
                if chunk.choices[0].delta and chunk.choices[0].delta.content:
                    yield chunk.choices[0].delta.content


class OllamaStoryteller:
    def __init__(self, base_url: str, model: str, options: Dict[str, Any], reply_options: Dict[str, float]):
        self.base_url = base_url.rstrip('/')
        self.model = model
        self.options = options
        self.reply_options = reply_options

    def tell(self, system_prompt: str, messages: List[Dict[str, str]], schema: Optional[Dict[str, Any]] = None) -> str:
        body = self._request_body(system_prompt, messages, False)
        if schema:
            body['format'] = schema
        response = self._post(body)
        response.raise_for_status()
        answer = response.json()
        self.cut_off = answer.get('done_reason') == 'length'
        return answer['message']['content']

    def stream(self, system_prompt: str, messages: List[Dict[str, str]]) -> Iterator[str]:
        self.cut_off = False
        body = self._request_body(system_prompt, messages, True)
        # Not in tell(), the memory's JSON would get cut off or too wild to read
        body['options'] = {**self.options, **self.reply_options}
        # Closing it on Stop hangs up, and Ollama stops the model when it sees that
        with self._post(body, stream=True) as response:
            response.raise_for_status()
            for line in response.iter_lines():
                if not line:
                    continue
                chunk = json.loads(line)
                # Ollama sends a crash halfway, like running out of memory, as its own line
                if 'error' in chunk:
                    raise requests.RequestException(chunk['error'])
                if chunk['done']:
                    self.cut_off = chunk.get('done_reason') == 'length'
                yield chunk['message']['content']

    def _post(self, body: Dict[str, Any], stream: bool = False) -> requests.Response:
        return requests.post(f"{self.base_url}/api/chat", timeout=OLLAMA_TIMEOUT, json=body, stream=stream, proxies=_proxies(self.base_url))

    def _request_body(self, system_prompt: str, messages: List[Dict[str, str]], stream: bool) -> Dict[str, Any]:
        # Ollama's OpenAI API ignores num_ctx and quietly cuts long stories short
        return {
            'model': self.model,
            'messages': [{'role': 'system', 'content': system_prompt}, *messages],
            'stream': stream,
            'think': False,
            'options': self.options,
        }
