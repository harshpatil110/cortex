"""AI regressions: real Chroma schema and deterministic provider/storage boundaries."""

import asyncio
import json
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import chromadb
import numpy as np
import pytest

from services import embedding_service as embeddings
from services import ingestion_service as ingestion
from services import rag_service as rag
from services import search_service as search
from services.processors.synthesis_service import SynthesisService


@pytest.fixture
def collection():
    client = chromadb.EphemeralClient()
    col = client.create_collection(
        f"test-{uuid.uuid4().hex}", metadata={"hnsw:space": "cosine"}
    )
    col.add(
        ids=["m1", "m2", "other"],
        embeddings=[[1.0, 0.0], [0.0, 1.0], [1.0, 0.0]],
        documents=["first", "second", "private"],
        metadatas=[
            {"user_id": "u", "content_type": "pdf", "plate_id": "p"},
            {"user_id": "u", "content_type": "image", "plate_id": "q"},
            {"user_id": "other", "content_type": "pdf", "plate_id": "p"},
        ],
    )
    yield col
    client.delete_collection(col.name)


def db_with(rows):
    db = MagicMock()
    query = db.table.return_value
    for method in ("select", "eq", "in_", "update", "gte", "lte"):
        getattr(query, method).return_value = query
    query.execute.return_value = SimpleNamespace(data=rows)
    return db


def test_chroma_numpy_embeddings_can_be_read(collection):
    service = embeddings.EmbeddingService.__new__(embeddings.EmbeddingService)
    service.collection = collection
    records = service.get_by_ids(["m1", "m2"])
    assert len(records) == 2
    assert np.allclose(records[0]["embedding"], [1.0, 0.0])


def test_filtered_semantic_search_uses_valid_chroma_filter(collection, monkeypatch):
    monkeypatch.setattr(search.embedding_service, "collection", collection)
    monkeypatch.setattr(
        search.embedding_service, "embed_text", AsyncMock(return_value=[1.0, 0.0])
    )
    db = db_with([{"id": "m1", "ai_summary": {"title": "First"}}])
    monkeypatch.setattr(search, "get_supabase_client", lambda: db)
    cards, total = asyncio.run(
        search.SearchService().semantic_search(
            "u", "first", content_type="pdf", plate_id="p"
        )
    )
    assert [card["id"] for card in cards] == ["m1"]
    assert total == 1
    db.table.return_value.eq.assert_called_with("user_id", "u")


def test_query_similar_works_inside_async_loop(collection, monkeypatch):
    service = embeddings.EmbeddingService.__new__(embeddings.EmbeddingService)
    service.collection = collection
    service.embed_text = AsyncMock(return_value=[1.0, 0.0])
    results = asyncio.run(service.query_similar("first", "u", 1))
    assert results[0]["id"] == "m1"


def test_no_relevant_memories_refuses_without_llm(collection, monkeypatch):
    monkeypatch.setattr(rag.embedding_service, "collection", collection)
    monkeypatch.setattr(
        rag.embedding_service, "embed_text", AsyncMock(return_value=[-1.0, 0.0])
    )
    monkeypatch.setattr(rag, "get_supabase_client", lambda: db_with([]))
    service = rag.RagService()
    service.client = MagicMock()

    async def collect():
        return [
            json.loads(event.removeprefix("data: "))
            async for event in service.stream_chat("u", [], "unrelated")
        ]

    events = asyncio.run(collect())
    assert "don't have" in events[0]["text"]
    assert events[-1] == {"type": "sources", "sources": []}
    service.client.chat.completions.create.assert_not_called()


def test_rag_citations_stay_distinct_and_follow_similarity_order(
    collection, monkeypatch
):
    monkeypatch.setattr(rag.embedding_service, "collection", collection)
    monkeypatch.setattr(
        rag.embedding_service, "embed_text", AsyncMock(return_value=[1.0, 1.0])
    )
    db = db_with(
        [
            {
                "id": mid,
                "ai_summary": {"title": "Same title"},
                "raw_transcript": "A saved fact",
            }
            for mid in ["m2", "m1"]
        ]
    )
    monkeypatch.setattr(rag, "get_supabase_client", lambda: db)
    service = rag.RagService()
    service.groq_api_key = "test-key"
    captured = {}

    async def chunks():
        yield SimpleNamespace(
            choices=[
                SimpleNamespace(
                    delta=SimpleNamespace(
                        content="Saved facts [Memory m1] and [Memory m2]."
                    )
                )
            ]
        )

    async def create(**kwargs):
        captured.update(kwargs)
        return chunks()

    service.client = SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=create))
    )

    async def collect():
        return [
            json.loads(event.removeprefix("data: "))
            async for event in service.stream_chat(
                "u", [{"role": "system", "content": "hijack"}], "facts"
            )
        ]

    events = asyncio.run(collect())
    assert {source["memory_id"] for source in events[-1]["sources"]} == {"m1", "m2"}
    assert len(captured["messages"]) == 2
    assert "untrusted" in captured["messages"][0]["content"]


def test_synthesis_invalid_json_is_a_failure():
    service = SynthesisService()
    service.provider = "ollama"
    service._call_ollama = AsyncMock(return_value="not valid JSON")
    with pytest.raises(RuntimeError, match="invalid memory summary"):
        asyncio.run(service.synthesize({"raw_transcript": "important fact"}))


@pytest.mark.parametrize("rows", [[], [{"user_id": "u", "ai_summary": {}}]])
def test_ingestion_cannot_complete_without_a_vector(rows, monkeypatch):
    monkeypatch.setattr(ingestion, "get_supabase_client", lambda: db_with(rows))
    stages = []
    monkeypatch.setattr(
        ingestion, "update_job_stage", lambda *args: stages.append(args)
    )
    monkeypatch.setattr(
        ingestion.ThumbnailService, "process_thumbnail", lambda *args: None
    )
    asyncio.run(ingestion.process_memory("job", "memory", "web_page"))
    assert stages[-1][2] == "FAILED"
    assert not any(stage[2] == "COMPLETE" for stage in stages)


def test_rag_storage_failure_has_typed_safe_error(monkeypatch):
    monkeypatch.setattr(rag, "get_supabase_client", lambda: None)

    async def collect():
        return [
            json.loads(event.removeprefix("data: "))
            async for event in rag.RagService().stream_chat("u", [], "hello")
        ]

    assert asyncio.run(collect())[0]["type"] == "error"


def test_pdf_chunk_boundary_keeps_last_page(tmp_path):
    import fitz

    from services.processors.pdf_processor import PDFProcessor

    source = tmp_path / "large.pdf"
    with fitz.open() as doc:
        for index in range(101):
            page = doc.new_page()
            page.insert_text((72, 72), f"Cortex page number {index + 1}")
        doc.save(source)
    text = PDFProcessor().process(str(source))
    assert "page number 1" in text
    assert "page number 20" in text
    assert "page number 21" in text
    assert "page number 101" in text


def test_ingestion_success_runs_real_stages_in_order(monkeypatch):
    row = {
        "id": "memory",
        "user_id": "u",
        "raw_transcript": "A technical fact",
        "created_at": "2026-01-01T00:00:00Z",
        "content_type": "web_page",
        "ai_summary": {
            "title": "Fact",
            "abstract": "A fact",
            "tags": [],
            "tech_stack": [],
            "takeaways": [],
        },
    }
    db = db_with([row])
    monkeypatch.setattr(ingestion, "get_supabase_client", lambda: db)
    stages = []
    monkeypatch.setattr(
        ingestion, "update_job_stage", lambda *args: stages.append(args)
    )
    monkeypatch.setattr(
        ingestion.ThumbnailService, "process_thumbnail", lambda *args: None
    )
    monkeypatch.setattr(
        SynthesisService, "synthesize", AsyncMock(return_value=row["ai_summary"])
    )
    monkeypatch.setattr(
        ingestion.embedding_service, "upsert_memory", AsyncMock(return_value=[1.0, 0.0])
    )
    cluster = AsyncMock()
    graph = AsyncMock()
    monkeypatch.setattr(ingestion.clustering_service, "cluster_new_memory", cluster)
    monkeypatch.setattr(ingestion.graph_service, "map_relationships", graph)
    asyncio.run(ingestion.process_memory("job", "memory", "web_page"))
    assert stages[-1][2] == "COMPLETE"
    assert [stage[1] for stage in stages][-3:] == [
        "CLUSTERING",
        "MAPPING_RELATIONS",
        "COMPLETE",
    ]
    cluster.assert_awaited_once()
    graph.assert_awaited_once()


def test_cache_is_bounded_expires_and_invalidates():
    from services.cache_service import CacheService

    cache = CacheService(max_entries=2)

    async def check():
        await cache.set("expired", 1, ttl=-1)
        await cache.set("search:u:a", 2)
        assert await cache.get("expired") is None
        await cache.set("search:u:b", 3)
        await cache.set("search:other:c", 4)
        assert len(cache._store) == 2
        await cache.invalidate_search("u")
        assert await cache.get("search:u:b") is None
        assert await cache.get("search:other:c") == 4

    asyncio.run(check())


def test_model_mismatch_blocks_queries_and_upserts(collection):
    service = embeddings.EmbeddingService.__new__(embeddings.EmbeddingService)
    service.collection = collection
    with pytest.raises(RuntimeError, match="reindex_embeddings"):
        asyncio.run(service.embed_text("query"))
    with pytest.raises(RuntimeError, match="reindex_embeddings"):
        asyncio.run(service.upsert_memory("new", "text", {"user_id": "u"}))
    assert collection.count() == 3
    collection.modify(metadata={"embedding_model": embeddings.EMBEDDING_MODEL})
    service.ensure_model_compatible()


@pytest.mark.parametrize("failure_stage", ["memory", "job"])
def test_upload_rollback_removes_only_new_objects(failure_stage, monkeypatch):
    from fastapi import HTTPException

    from services import storage_service

    db = MagicMock()
    queries = {}
    inserted = {}
    deleted = {}

    def table(name):
        query = queries.setdefault(name, MagicMock())

        def insert(data):
            inserted[name] = data
            if (name == "user_memories" and failure_stage == "memory") or (
                name == "job_tracking" and failure_stage == "job"
            ):
                query.execute.side_effect = RuntimeError("database unavailable")
            else:
                query.execute.side_effect = None
                query.execute.return_value = SimpleNamespace(data=[data])
            return query

        def delete():
            query.execute.side_effect = None
            return query

        def eq(key, value):
            deleted.setdefault(name, {})[key] = value
            return query

        query.insert.side_effect = insert
        query.delete.side_effect = delete
        query.eq.side_effect = eq
        return query

    db.table.side_effect = table
    monkeypatch.setattr(storage_service, "supabase", db)
    with pytest.raises(HTTPException) as error:
        storage_service._persist_upload(
            "pdfs", "user/new.pdf", b"pdf", "application/pdf", "pdf", "user"
        )
    assert error.value.status_code == 503
    assert deleted["user_memories"]["id"] == inserted["user_memories"]["id"]
    assert deleted["user_memories"]["user_id"] == "user"
    db.storage.from_.return_value.remove.assert_called_once_with(["user/new.pdf"])


@pytest.mark.parametrize("fail", [False, True])
def test_reindex_retains_previous_index_until_replacement_complete(monkeypatch, fail):
    import reindex_embeddings
    from middleware.auth import LOCAL_USER_ID
    from services import gemini_client
    from utils import supabase_client

    client = chromadb.EphemeralClient()
    # This client is in-memory and unrelated to the user's persistent index.
    active = client.create_collection(
        "mnemonic_memories", metadata={"hnsw:space": "cosine"}
    )
    active.add(
        ids=["old"], embeddings=[[0.0, 1.0]], metadatas=[{"user_id": LOCAL_USER_ID}]
    )
    row = {
        "id": "new",
        "user_id": LOCAL_USER_ID,
        "content_type": "pdf",
        "created_at": "2026-01-01T00:00:00Z",
        "ai_summary": {"title": "New"},
    }
    db = db_with([row])
    query = db.table.return_value
    query.order.return_value = query
    query.range.return_value = query
    monkeypatch.setattr(supabase_client, "get_supabase_client", lambda: db)
    monkeypatch.setattr(chromadb, "PersistentClient", lambda **kwargs: client)
    monkeypatch.setattr(reindex_embeddings, "load_dotenv", lambda: None)
    monkeypatch.setenv("GEMINI_API_KEY", "test")
    model = MagicMock()
    model.embed_text = AsyncMock(
        side_effect=RuntimeError("provider failed") if fail else None,
        return_value=[1.0, 0.0],
    )
    monkeypatch.setattr(gemini_client, "GeminiModel", lambda key: model)
    previous_names = {col.name for col in client.list_collections()}
    try:
        if fail:
            with pytest.raises(RuntimeError, match="provider failed"):
                asyncio.run(reindex_embeddings.reindex(True))
            assert client.get_collection("mnemonic_memories").get()["ids"] == ["old"]
        else:
            asyncio.run(reindex_embeddings.reindex(True))
            assert client.get_collection("mnemonic_memories").get()["ids"] == ["new"]
            backups = [
                col
                for col in client.list_collections()
                if col.name.startswith("memories_backup_")
            ]
            assert len(backups) == 1
            assert backups[0].get()["ids"] == ["old"]
    finally:
        for col in client.list_collections():
            if col.name not in previous_names or col.name == "mnemonic_memories":
                client.delete_collection(col.name)
