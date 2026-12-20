from typing import Dict, List

from openai import OpenAI


class Storyteller:
    def __init__(self, base_url: str, api_key: str, model: str):
        self.model = model
        # Always pass the key, or an OPENAI_API_KEY on the PC gets sent to another site
        self.client = OpenAI(base_url=base_url, api_key=api_key)

    def tell(self, system_prompt: str, messages: List[Dict[str, str]]) -> str:
        response = self.client.chat.completions.create(
            model=self.model,
            messages=[{'role': 'system', 'content': system_prompt}, *messages],
        )
        return response.choices[0].message.content

    def summarize(self, summary_prompt: str, summary: str, messages: List[Dict[str, str]]) -> str:
        return self.tell(summary_prompt, [{'role': 'user', 'content': summary_request(summary, messages)}])


def summary_request(summary: str, messages: List[Dict[str, str]]) -> str:
    events = '\n'.join(f"{message['role']}: {message['content']}" for message in messages)
    return f"Summary:\n{summary}\n\nNew events:\n{events}"
