from typing import Dict, List

from groq import Groq


class Storyteller:
    def __init__(self, api_key: str, model: str):
        self.model = model
        self.client = Groq(api_key=api_key)

    def tell(self, system_prompt: str, messages: List[Dict[str, str]]) -> str:
        response = self.client.chat.completions.create(
            model=self.model,
            messages=[{'role': 'system', 'content': system_prompt}, *messages],
        )
        return response.choices[0].message.content

    def summarize(self, summary_prompt: str, summary: str, messages: List[Dict[str, str]]) -> str:
        events = '\n'.join(f"{message['role']}: {message['content']}" for message in messages)
        request = f"Summary:\n{summary}\n\nNew events:\n{events}"
        return self.tell(summary_prompt, [{'role': 'user', 'content': request}])
