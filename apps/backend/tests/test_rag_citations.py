"""Regressions for observed Groq citation output and source attribution."""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from services import rag_service as rag

SOURCE = "11111111-1111-4111-8111-111111111111"
OTHER = "22222222-2222-4222-8222-222222222222"
UNKNOWN = "33333333-3333-4333-8333-333333333333"


@pytest.fixture
def sources():
    return {
        f"Memory {identifier}": {"id": identifier, "title": "Atlas Audit Facts"}
        for identifier in (SOURCE, OTHER)
    }


@pytest.mark.parametrize("reference", [f"[{SOURCE}]", f"【{SOURCE}】"])
def test_observed_live_bare_uuid_resolves_only_its_source(sources, reference):
    answer = (
        "Atlas retention is 37 days, and the review interval is 19 days. " + reference
    )
    assert [source["id"] for source in rag.resolve_cited_memories(answer, sources)] == [
        SOURCE
    ]


@pytest.mark.parametrize(
    "answer",
    [
        f"[{UNKNOWN}]",
        f"Source: {SOURCE}",
        "[Atlas Audit Facts]",
        "No information found.",
    ],
)
def test_unknown_or_unmarked_references_do_not_invent_sources(answer, sources):
    assert rag.resolve_cited_memories(answer, sources) == []


def test_canonical_and_bare_uuid_deduplicate_in_first_citation_order(sources):
    answer = f"Fact [{OTHER}]. Fact [Memory {SOURCE}]. Again [{SOURCE}]."
    assert [source["id"] for source in rag.resolve_cited_memories(answer, sources)] == [
        OTHER,
        SOURCE,
    ]


def test_streamed_bare_uuid_emits_resolved_source_event(monkeypatch):
    db = MagicMock()
    query = db.table.return_value
    for method in ("select", "in_", "eq"):
        getattr(query, method).return_value = query
    query.execute.return_value = SimpleNamespace(
        data=[
            {
                "id": identifier,
                "ai_summary": {"title": "Atlas Audit Facts"},
                "raw_transcript": "Atlas retention is37days and review is19days.",
            }
            for identifier in (SOURCE, OTHER)
        ]
    )
    monkeypatch.setattr(rag, "get_supabase_client", lambda: db)
    monkeypatch.setattr(
        rag.embedding_service, "embed_text", AsyncMock(return_value=[1.0, 0.0])
    )
    monkeypatch.setattr(
        rag.embedding_service,
        "collection",
        SimpleNamespace(
            query=lambda **kwargs: {"ids": [[SOURCE, OTHER]], "distances": [[0.1, 0.2]]}
        ),
    )
    service = rag.RagService()
    service.groq_api_key = "test"

    async def chunks():
        # The reference crosses network chunks, as real SSE responses do.
        for content in (
            "Retention37days; review19days. [",
            SOURCE[:15],
            SOURCE[15:] + "]",
        ):
            yield SimpleNamespace(
                choices=[SimpleNamespace(delta=SimpleNamespace(content=content))]
            )

    service.client = SimpleNamespace(
        chat=SimpleNamespace(
            completions=SimpleNamespace(create=AsyncMock(return_value=chunks()))
        )
    )

    async def collect():
        return [
            json.loads(event[6:])
            async for event in service.stream_chat("u", [], "Atlas intervals?")
        ]

    events = asyncio.run(collect())
    assert events[-1] == {
        "type": "sources",
        "sources": [
            {"memory_id": SOURCE, "title": "Atlas Audit Facts", "thumbnail_url": None}
        ],
    }
