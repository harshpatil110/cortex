"""Rebuild the vector index after a model change, retaining the old collection.

Run from apps/backend: python reindex_embeddings.py (plan) or add --apply.
The active collection is untouched until every replacement vector is created.
"""

import argparse
import asyncio
import os
import uuid
from datetime import datetime

from dotenv import load_dotenv


async def reindex(apply: bool):
    load_dotenv()
    import chromadb

    from middleware.auth import LOCAL_USER_ID
    from services.gemini_client import GeminiModel
    from utils.supabase_client import get_supabase_client

    db = get_supabase_client()
    if db is None:
        raise RuntimeError("Configure Supabase before planning a reindex")
    client = chromadb.PersistentClient(
        path=os.getenv("CHROMA_PERSIST_PATH", "./chroma_data")
    )
    active = client.get_or_create_collection(
        "mnemonic_memories", metadata={"hnsw:space": "cosine"}
    )
    model_name = os.getenv("GEMINI_EMBEDDING_MODEL", "gemini-embedding-001")
    rows = []
    offset = 0
    while True:
        batch = await asyncio.to_thread(
            lambda: db.table("user_memories")
            .select("*")
            .eq("user_id", LOCAL_USER_ID)
            .order("id")
            .range(offset, offset + 99)
            .execute()
        )
        rows.extend(batch.data or [])
        if len(batch.data or []) < 100:
            break
        offset += 100
    # Refuse to drop vectors belonging to users outside the local account.
    existing = active.get(include=["metadatas"])
    old_metadata = dict(zip(existing["ids"], existing.get("metadatas") or []))
    if any(
        (meta or {}).get("user_id") != LOCAL_USER_ID for meta in old_metadata.values()
    ):
        raise RuntimeError(
            "Index contains another user's vectors; use a separate migration"
        )
    print(
        f"Plan: rebuild {len(rows)} memories using {model_name}; "
        f"existing vectors: {active.count()}"
    )
    if not apply:
        print(
            "No vectors changed. Stop the backend, then pass --apply to create "
            "a replacement index and retain a backup."
        )
        return
    if not rows:
        raise RuntimeError("No source memories found; refusing to replace the index")
    model = GeminiModel(os.environ["GEMINI_API_KEY"])
    suffix = uuid.uuid4().hex[:12]
    replacement = client.create_collection(
        f"memories_reindex_{suffix}",
        metadata={"hnsw:space": "cosine", "embedding_model": model_name},
    )
    try:
        for row in rows:
            summary = row.get("ai_summary") or {}
            if not summary:
                raise RuntimeError(
                    "A memory has no summary; finish ingestion before reindexing"
                )
            creator = row.get("creator_metadata") or {}
            handle = creator.get("handle") or creator.get("author") or "unknown"
            takeaways = " | ".join(summary.get("takeaways", []))
            transcript = (row.get("raw_transcript") or "")[:2000]
            ocr = (row.get("ocr_extracted_text") or "")[:1000]
            text = "\n".join(
                [
                    f"{summary.get('title', '')} {handle}",
                    f"SUMMARY ABSTRACT: {summary.get('abstract', '')}",
                    f"EXTRACTED KEY TAKEAWAYS: {takeaways}",
                    f"TRANSCRIPT SYNTHESIS: {transcript}",
                    f"VISUAL TEXT CONTEXT: {ocr}",
                    f"TECH STACK: {' '.join(summary.get('tech_stack', []))}",
                ]
            )
            vector = await model.embed_text(text)
            meta = old_metadata.get(row["id"]) or {
                "user_id": LOCAL_USER_ID,
                "content_type": row["content_type"],
                "created_at": int(
                    datetime.fromisoformat(
                        row["created_at"].replace("Z", "+00:00")
                    ).timestamp()
                ),
                "plate_id": "",
                "tags_csv": ",".join(summary.get("tags", [])),
                "tech_stack_csv": ",".join(summary.get("tech_stack", [])),
            }
            replacement.upsert(
                ids=[row["id"]], embeddings=[vector], documents=[text], metadatas=[meta]
            )
        backup = f"memories_backup_{suffix}"
        active.modify(name=backup)
        try:
            replacement.modify(name="mnemonic_memories")
        except Exception:
            active.modify(name="mnemonic_memories")
            raise
        print(
            f"Reindexed {len(rows)} memories. Previous collection retained as "
            f"{backup}. Restart the backend."
        )
    except Exception:
        # Partial replacement remains available for inspection; active is untouched.
        print(f"Reindex failed; replacement retained as {replacement.name}.")
        raise


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    asyncio.run(reindex(args.apply))
