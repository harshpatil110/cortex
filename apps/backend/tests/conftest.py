"""Keep collection-time service singletons away from the user's vector database."""

import os
from pathlib import Path

import pytest

os.environ["CHROMA_PERSIST_PATH"] = str(
    Path(__file__).resolve().parents[1] / ".pytest_cache" / "chroma"
)


@pytest.fixture(autouse=True)
def _default_local_user_id(monkeypatch):
    monkeypatch.delenv("LOCAL_USER_ID", raising=False)
