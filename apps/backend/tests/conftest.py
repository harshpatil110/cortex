"""Keep collection-time service singletons away from the user's vector database."""

import os
from pathlib import Path

os.environ["CHROMA_PERSIST_PATH"] = str(
    Path(__file__).resolve().parents[1] / ".pytest_cache" / "chroma"
)
