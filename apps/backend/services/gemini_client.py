"""Shared Gemini client configuration using the supported Google Gen AI SDK."""

import asyncio
import os

from google import genai
from google.genai import types


class GeminiModel:
    def __init__(self, api_key: str):
        self.client = genai.Client(
            api_key=api_key, http_options=types.HttpOptions(timeout=60000)
        )
        self.model = os.getenv("GEMINI_MODEL", "gemini-2.5-flash")

    def generate_content(self, contents):
        return self.client.models.generate_content(model=self.model, contents=contents)

    async def embed_text(self, text: str) -> list[float]:
        # The ingestion worker has its own loop. The synchronous HTTP client
        # can be shared across workers without binding a connection pool to
        # a loop that is closed when a background job finishes.
        response = await asyncio.to_thread(
            self.client.models.embed_content,
            model=os.getenv("GEMINI_EMBEDDING_MODEL", "gemini-embedding-001"),
            contents=text,
        )
        if not response.embeddings or not response.embeddings[0].values:
            raise RuntimeError("Embedding provider returned an empty vector")
        return response.embeddings[0].values
