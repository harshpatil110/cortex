"""Cross-layer regression with real PDF/Chroma and explicit external adapters.

This verifies application integration, not Supabase or AI-provider availability.
"""

import copy
import importlib
import json
import re
import uuid
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import chromadb
import fitz
import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient


class FixtureDatabase:
    def __init__(self):
        self.tables = {}
        self.objects = {}
        self.storage = self

    def table(self, name):
        return FixtureQuery(self.tables.setdefault(name, []))

    def from_(self, bucket):
        objects = self.objects

        class Bucket:
            def upload(self, key, data, **kwargs):
                objects[bucket, key] = data.read() if hasattr(data, "read") else data

            def download(self, key):
                return objects[bucket, key]

            def create_signed_url(self, key, ttl):
                return {"signedURL": f"https://storage.example/{bucket}/{key}"}

        return Bucket()

    def rpc(self, name, params):
        assert name == "lexical_search_memories"
        # The SQL implementation is verified separately with PostgreSQL. This
        # adapter preserves the RPC contract without implementing its ranking.
        matches = [
            dict(row, rank=1, snippet="Vectors", total_count=2)
            for row in self.tables.get("user_memories", [])
            if row["user_id"] == params["p_user_id"]
            and "vector" in (row.get("raw_transcript") or "").lower()
        ]
        return SimpleNamespace(execute=lambda: SimpleNamespace(data=matches))


class FixtureQuery:
    def __init__(self, rows):
        self.source = rows
        self.rows = list(rows)
        self.insertion = None
        self.change = None

    def select(self, *args, **kwargs):
        return self

    def eq(self, key, value):
        self.rows = [row for row in self.rows if row.get(key) == value]
        return self

    def in_(self, key, values):
        self.rows = [row for row in self.rows if row.get(key) in values]
        return self

    def or_(self, expression):
        # Graph only asks whether this exact undirected pair already exists.
        ids = re.findall(r"asset_id\.eq\.([a-f0-9-]+)", expression)
        wanted = set(ids)
        self.rows = [
            row
            for row in self.rows
            if {row.get("source_asset_id"), row.get("target_asset_id")} == wanted
        ]
        return self

    def order(self, key, desc=False):
        self.rows.sort(key=lambda row: row.get(key, ""), reverse=desc)
        return self

    def limit(self, count):
        self.rows = self.rows[:count]
        return self

    def range(self, start, end):
        self.rows = self.rows[start : end + 1]
        return self

    def insert(self, payload):
        self.insertion = payload
        return self

    def update(self, payload):
        self.change = payload
        return self

    def execute(self):
        if self.insertion is not None:
            row = {
                "id": str(uuid.uuid4()),
                "created_at": datetime.now(timezone.utc).isoformat(),
                **copy.deepcopy(self.insertion),
            }
            self.source.append(row)
            self.rows = [row]
        if self.change is not None:
            for row in self.rows:
                row.update(copy.deepcopy(self.change))
        return SimpleNamespace(data=copy.deepcopy(self.rows), count=len(self.rows))


def test_pdf_and_web_to_search_chat_graph_and_curriculum(monkeypatch):
    # Import only here so collection never constructs a production database.
    from services import cache_service, clustering_service, embedding_service
    from services.processors.synthesis_service import SynthesisService
    from services.rag_service import rag_service
    from services.syllabus_service import syllabus_service

    db = FixtureDatabase()
    service_modules = [
        "services.storage_service",
        "services.ingestion_service",
        "services.embedding_service",
        "services.clustering_service",
        "services.graph_service",
        "services.search_service",
        "services.rag_service",
        "services.syllabus_service",
        "utils.supabase_client",
    ]
    for name in service_modules:
        module = importlib.import_module(name)
        if hasattr(module, "get_supabase_client"):
            monkeypatch.setattr(module, "get_supabase_client", lambda: db)
        if hasattr(module, "supabase"):
            monkeypatch.setattr(module, "supabase", db)

    # Contract tests deliberately replace routers' provider imports. Rebind
    # actual service boundaries before assembling this integration application.
    for name in (
        "chat",
        "graph",
        "ingest",
        "jobs",
        "memories",
        "plates",
        "search",
        "syllabus",
    ):
        module = importlib.import_module("routers." + name)
        importlib.reload(module)
    import main

    main = importlib.reload(main)
    ingest = importlib.import_module("routers.ingest")

    monkeypatch.setattr(ingest, "supabase", db)
    for name in ("memories", "jobs", "plates", "graph"):
        monkeypatch.setattr(
            importlib.import_module("routers." + name),
            "get_supabase_client",
            lambda: db,
        )
    collection_client = chromadb.EphemeralClient()
    collection = collection_client.create_collection(
        "workflow-" + uuid.uuid4().hex,
        metadata={
            "hnsw:space": "cosine",
            "embedding_model": embedding_service.EMBEDDING_MODEL,
        },
    )
    monkeypatch.setattr(embedding_service.embedding_service, "collection", collection)
    monkeypatch.setattr(
        embedding_service.embedding_service,
        "embed_text",
        AsyncMock(return_value=[1.0, 0.0, 0.0]),
    )
    monkeypatch.setattr(cache_service.cache_service, "_store", {})
    monkeypatch.setenv("LLM_PROVIDER", "ollama")
    summary = {
        "title": "Vector indexing",
        "abstract": "Vectors preserve semantic meaning.",
        "takeaways": ["Use cosine similarity"],
        "tags": ["vectors"],
        "tech_stack": ["Chroma"],
        "difficulty": "beginner",
        "code_blocks": [],
    }
    monkeypatch.setattr(
        SynthesisService, "_call_ollama", AsyncMock(return_value=json.dumps(summary))
    )
    monkeypatch.setattr(
        clustering_service.clustering_service,
        "_generate_plate_name",
        AsyncMock(return_value="Vector databases"),
    )
    # Thumbnail generation is cosmetic and does not affect retrieval correctness.
    from services.thumbnail_service import ThumbnailService

    monkeypatch.setattr(ThumbnailService, "process_thumbnail", lambda *args: None)
    web = importlib.import_module("services.scrapers.web_scraper")
    monkeypatch.setattr(
        web,
        "safe_get",
        AsyncMock(
            return_value=httpx.Response(
                200,
                text="<html><head><title>Vectors</title></head><body><article>"
                + "Vector indexes preserve semantic meaning. " * 30
                + "</article></body></html>",
                request=httpx.Request("GET", "https://example.com"),
            )
        ),
    )

    async def complete(**kwargs):
        if kwargs.get("stream"):
            prompt = kwargs["messages"][0]["content"]
            cited = re.search(r"\[Memory ([a-f0-9-]+)\]", prompt).group(1)

            async def tokens():
                yield SimpleNamespace(
                    choices=[
                        SimpleNamespace(
                            delta=SimpleNamespace(
                                content=f"Vectors preserve meaning [Memory {cited}]."
                            )
                        )
                    ]
                )

            return tokens()
        sources = re.findall(r"ID: ([a-f0-9-]+)", kwargs["messages"][1]["content"])
        result = {
            "title": "Vector curriculum",
            "steps": [
                {
                    "order": index,
                    "memory_id": source,
                    "step_title": "Vectors",
                    "objectives": ["Understand cosine similarity"],
                    "estimated_minutes": 10,
                    "concept_group": "Foundations",
                }
                for index, source in enumerate(sources, 1)
            ],
        }
        return SimpleNamespace(
            choices=[
                SimpleNamespace(message=SimpleNamespace(content=json.dumps(result)))
            ]
        )

    fake_client = SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=complete))
    )
    monkeypatch.setattr(rag_service, "client", fake_client)
    monkeypatch.setattr(rag_service, "groq_api_key", "fixture")
    monkeypatch.setattr(syllabus_service, "client", fake_client)

    try:
        with TestClient(
            main.app, base_url="http://localhost", client=("127.0.0.1", 12000)
        ) as client:
            pdf = fitz.open()
            pdf.new_page().insert_text(
                (72, 72), "Vectors preserve semantic meaning using cosine similarity."
            )
            payload = pdf.tobytes()
            pdf.close()
            response = client.post(
                "/api/ingest/file",
                files={"file": ("vectors.pdf", payload, "application/pdf")},
            )
            assert response.status_code == 202, response.text
            first = response.json()
            job = client.get(f"/api/jobs/{first['job_id']}")
            assert job.json()["status"] == "COMPLETE", job.text
            assert (
                client.get(f"/api/memories/{first['memory_id']}").json()["indexed"]
                is True
            )
            assert (
                "Vectors"
                in client.get(f"/api/memories/{first['memory_id']}").json()[
                    "raw_transcript"
                ]
            )

            response = client.post(
                "/api/ingest/url",
                json={"url": "https://example.com/vectors", "content_type": "web_page"},
            )
            assert response.status_code == 202, response.text
            second = response.json()
            assert (
                client.get(f"/api/jobs/{second['job_id']}").json()["status"]
                == "COMPLETE"
            )
            assert collection.count() == 2
            ids = {first["memory_id"], second["memory_id"]}
            for mode in ("semantic", "lexical", "hybrid"):
                response = client.get(f"/api/search?q=vectors&mode={mode}")
                assert response.status_code == 200, response.text
                assert {row["id"] for row in response.json()["results"]} == ids
            graph = client.get("/api/graph").json()
            assert {node["id"] for node in graph["nodes"]} == ids
            assert len(graph["edges"]) == 1
            plates = client.get("/api/plates").json()["data"]
            assert len(plates) == 1 and plates[0]["item_count"] == 2
            assert (
                set(client.get("/api/plates/" + plates[0]["id"]).json()["memory_ids"])
                == ids
            )
            chat = client.post(
                "/api/chat", json={"user_message": "What do vectors preserve?"}
            )
            assert chat.status_code == 200
            events = [
                json.loads(line[6:])
                for line in chat.text.splitlines()
                if line.startswith("data: ")
            ]
            assert (
                events[-1]["type"] == "sources"
                and events[-1]["sources"][0]["memory_id"] in ids
            )
            syllabus = client.post(
                "/api/syllabus",
                json={"memory_ids": list(ids), "topic_title": "Vectors"},
            )
            assert syllabus.status_code == 200, syllabus.text
            saved = syllabus.json()["data"]
            assert client.get("/api/syllabus/" + saved["id"]).json()["data"] == saved
            assert client.get("/api/syllabus").json()["data"] == [saved]
            assert client.get("/api/health").status_code == 200
    finally:
        collection_client.delete_collection(collection.name)


@pytest.mark.parametrize(
    "mutation",
    [
        {"estimated_minutes": 0},
        {"estimated_minutes": "10"},
        {"order": 0},
        {"objectives": []},
        {"step_title": ""},
        {"memory_id": "unknown"},
        {"objectives": [""]},
    ],
)
def test_invalid_ai_curriculum_is_never_saved(monkeypatch, mutation):
    from routers import syllabus as route_module
    from services import syllabus_service as service_module

    resource_id = str(uuid.uuid4())
    db = FixtureDatabase()
    db.tables["user_memories"] = [
        {
            "id": resource_id,
            "user_id": "00000000-0000-0000-0000-000000000000",
            "ai_summary": {"title": "Vectors", "abstract": "Vector index"},
        }
    ]
    monkeypatch.setattr(service_module, "get_supabase_client", lambda: db)
    step = {
        "order": 1,
        "memory_id": resource_id,
        "step_title": "Vectors",
        "objectives": ["Understand cosine similarity"],
        "estimated_minutes": 10,
        "concept_group": "Foundations",
        **mutation,
    }
    create = AsyncMock(
        return_value=SimpleNamespace(
            choices=[
                SimpleNamespace(
                    message=SimpleNamespace(
                        content=json.dumps({"title": "Vectors", "steps": [step]})
                    )
                )
            ]
        )
    )
    monkeypatch.setattr(
        service_module.syllabus_service.client.chat.completions, "create", create
    )
    app = FastAPI()
    app.include_router(route_module.router)
    with TestClient(app) as client:
        response = client.post(
            "/api/syllabus",
            json={"memory_ids": [resource_id], "topic_title": "Vectors"},
        )
    assert response.status_code == 503, response.text
    assert not db.tables.get("generated_learning_paths")


def test_ai_curriculum_provider_failure_is_handled(monkeypatch):
    from routers import syllabus as route_module
    from services import syllabus_service as service_module

    resource_id = str(uuid.uuid4())
    db = FixtureDatabase()
    db.tables["user_memories"] = [
        {
            "id": resource_id,
            "user_id": "00000000-0000-0000-0000-000000000000",
            "ai_summary": {"title": "Vectors"},
        }
    ]
    monkeypatch.setattr(service_module, "get_supabase_client", lambda: db)
    monkeypatch.setattr(
        service_module.syllabus_service.client.chat.completions,
        "create",
        AsyncMock(side_effect=RuntimeError("secret provider detail")),
    )
    app = FastAPI()
    app.include_router(route_module.router)
    with TestClient(app) as client:
        response = client.post(
            "/api/syllabus",
            json={"memory_ids": [resource_id], "topic_title": "Vectors"},
        )
    assert response.status_code == 503 and "secret" not in response.text
    assert not db.tables.get("generated_learning_paths")
