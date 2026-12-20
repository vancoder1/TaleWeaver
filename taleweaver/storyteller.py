from typing import Any, Dict, List

import requests
from openai import OpenAI

# A local model can take minutes to load and answer on a slow PC
OLLAMA_TIMEOUT = 600


class Storyteller:
    def __init__(self, base_url: str, api_key: str, model: str):
        self.model = model
        self.client = self._initialize_client(base_url, api_key)

    def _initialize_client(self, base_url: str, api_key: str) -> OpenAI:
        # Always pass the key, or an OPENAI_API_KEY on the PC gets sent to another site
        return OpenAI(base_url=base_url, api_key=api_key)

    def tell(self, system_prompt: str, messages: List[Dict[str, str]]) -> str:
        response = self.client.chat.completions.create(
            model=self.model,
            messages=[{'role': 'system', 'content': system_prompt}, *messages],
        )
        # Some free providers answer with no choices at all, the game treats it as empty
        return response.choices[0].message.content if response.choices else ''

    def summarize(self, summary_prompt: str, summary: str, messages: List[Dict[str, str]]) -> str:
        return self.tell(summary_prompt, [{'role': 'user', 'content': summary_request(summary, messages)}])


class OllamaStoryteller:
    def __init__(self, base_url: str, model: str, options: Dict[str, Any]):
        self.base_url = base_url.rstrip('/')
        self.model = model
        self.options = options

    def tell(self, system_prompt: str, messages: List[Dict[str, str]]) -> str:
        # Ollama's OpenAI API ignores num_ctx and quietly cuts long stories short
        response = requests.post(f"{self.base_url}/api/chat", timeout=OLLAMA_TIMEOUT, json={
            'model': self.model,
            'messages': [{'role': 'system', 'content': system_prompt}, *messages],
            'stream': False,
            'think': False,
            'options': self.options,
        })
        response.raise_for_status()
        return response.json()['message']['content']

    def summarize(self, summary_prompt: str, summary: str, messages: List[Dict[str, str]]) -> str:
        return self.tell(summary_prompt, [{'role': 'user', 'content': summary_request(summary, messages)}])


def summary_request(summary: str, messages: List[Dict[str, str]]) -> str:
    events = '\n'.join(f"{message['role']}: {message['content']}" for message in messages)
    return f"Summary:\n{summary}\n\nNew events:\n{events}"
