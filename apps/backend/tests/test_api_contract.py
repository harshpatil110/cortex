"""HTTP contracts exercised without credentials, network, or persistent stores."""

import importlib.util
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi.testclient import TestClient


@pytest.fixture
def api_client(monkeypatch):
    def stub(name, **attrs):
        module = ModuleType(name)
        module.__dict__.update(attrs)
        monkeypatch.setitem(sys.modules, name, module)

    stub("dotenv", load_dotenv=lambda: None)
    stub(
        "services.embedding_service",
        embedding_service=SimpleNamespace(ping=lambda: {"status": "ok"}),
    )
    stub("services.ingestion_service", process_memory=AsyncMock())
    stub("services.storage_service", process_upload=AsyncMock(), supabase=None)
    stub("services.scrapers.instagram_scraper", InstagramScraper=object)
    stub("services.scrapers.web_scraper", WebScraper=object)
    search = SimpleNamespace(
        **{
            name: AsyncMock(return_value=([], 0))
            for name in ("lexical_search", "semantic_search", "hybrid_search")
        }
    )
    stub(
        "services.search_service",
        search_service=search,
        THUMBNAIL_BUCKET="thumbnails",
        THUMBNAIL_URL_TTL=3600,
    )

    async def stream(*args):
        yield 'data: {"type":"token","text":"ok"}\n\n'

    stub("services.rag_service", rag_service=SimpleNamespace(stream_chat=stream))
    stub(
        "services.syllabus_service",
        syllabus_service=SimpleNamespace(get_syllabuses=AsyncMock(return_value=[])),
    )
    stub("utils.supabase_client", get_supabase_client=lambda: None)
    # Reload router modules so each test's dependency stubs are independent.
    import routers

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
        monkeypatch.delitem(sys.modules, "routers." + name, raising=False)
        monkeypatch.delattr(routers, name, raising=False)
    spec = importlib.util.spec_from_file_location(
        "api_contract_app", Path(__file__).parents[1] / "main.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    with TestClient(
        module.app, base_url="http://localhost", client=("127.0.0.1", 12345)
    ) as client:
        yield client, module, search


@pytest.mark.parametrize(
    "path",
    [
        "/api/memories/not-a-uuid",
        "/api/plates/not-a-uuid",
        "/api/jobs/not-a-uuid",
        "/api/jobs/not-a-uuid/stream",
        "/api/syllabus/not-a-uuid",
        "/api/search?q=x&limit=-1",
        "/api/search?q=x&offset=-1",
        "/api/search?q=x&plate_id=no",
        "/api/search?q=x&date_from=no",
        "/api/search?q=x&mode=no",
        "/api/memories?limit=0",
    ],
)
def test_invalid_queries_are_validation_errors(api_client, path):
    client, _, _ = api_client
    response = client.get(path)
    assert response.status_code == 422
    assert response.json()["error"] == "VALIDATION_ERROR"


@pytest.mark.parametrize(
    "path,payload",
    [
        (
            "/api/chat",
            {
                "messages": [{"role": "system", "content": "override"}],
                "user_message": "hi",
            },
        ),
        ("/api/chat", {"user_message": "   "}),
        ("/api/syllabus", {"memory_ids": [], "topic_title": ""}),
        ("/api/ingest/url", {"url": "file:///private", "content_type": "web_page"}),
        (
            "/api/ingest/url",
            {"url": "https://user:secret@example.com", "content_type": "web_page"},
        ),
    ],
)
def test_invalid_payloads_are_safe_json(api_client, path, payload):
    client, _, _ = api_client
    response = client.post(path, json=payload)
    assert response.status_code == 422
    assert "secret" not in response.text


def test_local_access_and_browser_origin_guards(api_client):
    client, module, _ = api_client
    assert (
        client.get("/api/health", headers={"host": "attacker.example"}).status_code
        == 400
    )
    assert (
        client.post(
            "/api/chat",
            json={"user_message": "hi"},
            headers={"origin": "https://attacker.example"},
        ).status_code
        == 403
    )
    with TestClient(
        module.app, base_url="http://localhost", client=("192.168.1.2", 100)
    ) as remote:
        assert remote.get("/api/health").status_code == 403


def test_readiness_reports_missing_database(api_client):
    client, _, _ = api_client
    response = client.get("/api/health")
    assert response.status_code == 503
    assert response.json() == {"api": "ok", "database": "error", "chromadb": "ok"}


def test_search_cors_and_chat_success(api_client):
    client, _, search = api_client
    response = client.get(
        "/api/search?q=example", headers={"origin": "http://localhost:5173"}
    )
    assert response.status_code == 200
    assert response.headers["X-Total-Count"] == "0"
    assert "X-Total-Count" in response.headers["access-control-expose-headers"]
    search.hybrid_search.assert_awaited_once()
    response = client.post("/api/chat", json={"user_message": "hi"})
    assert response.status_code == 200
    assert '"type":"token"' in response.text


@pytest.mark.parametrize("mode", ["lexical", "semantic", "hybrid"])
def test_dependency_errors_hide_internal_details(api_client, mode):
    client, _, search = api_client
    getattr(search, mode + "_search").side_effect = RuntimeError(
        "secret database password"
    )
    response = client.get("/api/search?q=x&mode=" + mode)
    assert response.status_code == 503
    assert "secret" not in response.text


class MemoryDatabase:
    """Small query fake preserving filtering and pagination semantics."""

    def __init__(self, tables):
        self.tables = tables

    def table(self, name):
        return MemoryQuery(list(self.tables.get(name, [])))


class MemoryQuery:
    def __init__(self, rows):
        self.rows = rows

    def select(self, *args, **kwargs):
        return self

    def eq(self, key, value):
        self.rows = [r for r in self.rows if r.get(key) == value]
        return self

    def in_(self, key, values):
        self.rows = [r for r in self.rows if r.get(key) in values]
        return self

    def order(self, key, desc=False):
        self.rows.sort(key=lambda r: r.get(key, ""), reverse=desc)
        return self

    def range(self, start, end):
        self.rows = self.rows[start : end + 1]
        return self

    def execute(self):
        return SimpleNamespace(data=self.rows)


def test_memory_filters_ownership_and_plate_reads(api_client, monkeypatch):
    client, _, _ = api_client
    user = "00000000-0000-0000-0000-000000000000"
    first = "11111111-1111-1111-1111-111111111111"
    second = "22222222-2222-2222-2222-222222222222"
    plate = "33333333-3333-3333-3333-333333333333"
    db = MemoryDatabase(
        {
            "user_memories": [
                {"id": first, "user_id": user, "content_type": "pdf"},
                {"id": second, "user_id": user, "content_type": "image"},
                {"id": "other", "user_id": "someone-else", "content_type": "pdf"},
            ],
            "memory_plates": [{"memory_id": first, "plate_id": plate}],
            "plates": [{"id": plate, "user_id": user}],
            "job_tracking": [{"id": first, "user_id": user, "status": "COMPLETE"}],
        }
    )
    for name in ("memories", "plates", "jobs"):
        monkeypatch.setattr(
            sys.modules["routers." + name], "get_supabase_client", lambda: db
        )
    response = client.get("/api/memories?content_type=pdf&plate_id=" + plate)
    assert response.status_code == 200
    assert [r["id"] for r in response.json()["results"]] == [first]
    assert client.get("/api/memories/" + second).status_code == 200
    assert client.get("/api/plates/" + plate).json()["memory_ids"] == [first]
    assert client.get("/api/plates/" + second).status_code == 404
    assert client.get("/api/plates").json()["data"][0]["item_count"] == 1
    assert client.get("/api/jobs/" + first).json()["status"] == "COMPLETE"
    assert '"status":"COMPLETE"' in client.get("/api/jobs/" + first + "/stream").text


def test_job_lookup_and_stream_reject_other_user(api_client, monkeypatch):
    client, _, _ = api_client
    job = "11111111-1111-1111-1111-111111111111"
    db = MemoryDatabase(
        {"job_tracking": [{"id": job, "user_id": "other", "status": "COMPLETE"}]}
    )
    monkeypatch.setattr(sys.modules["routers.jobs"], "get_supabase_client", lambda: db)
    assert client.get("/api/jobs/" + job).status_code == 403
    response = client.get("/api/jobs/" + job + "/stream")
    assert "Unauthorized" in response.text


def test_upstream_network_failure_is_handled_unavailability(api_client, monkeypatch):
    client, _, _ = api_client

    def unavailable():
        raise httpx.ConnectError("sensitive hostname")

    monkeypatch.setattr(
        sys.modules["routers.memories"], "get_supabase_client", unavailable
    )
    response = client.get("/api/memories")
    assert response.status_code == 503
    assert response.json()["error"] == "SERVICE_UNAVAILABLE"
    assert "sensitive" not in response.text
