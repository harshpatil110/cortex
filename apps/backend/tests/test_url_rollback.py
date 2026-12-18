import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from fastapi import BackgroundTasks, HTTPException


def test_job_creation_failure_rolls_back_only_new_resources(monkeypatch, tmp_path):
    from routers import ingest

    db = MagicMock()
    memory_table = db.table.return_value
    inserted = []

    def insert(data):
        inserted.append(data)
        if "memory_id" in data:
            raise RuntimeError("job insert failed")
        query = MagicMock()
        query.execute.return_value = SimpleNamespace(data=[data])
        return query

    memory_table.insert.side_effect = insert
    monkeypatch.setattr(ingest, "supabase", db)
    scraper = SimpleNamespace(
        scrape=AsyncMock(
            return_value={
                "webpage_url": "https://example.com",
                "creator_metadata": {},
                "thumbnail_url": "https://example.com/image.jpg",
                "raw_transcript": "text",
            }
        )
    )
    monkeypatch.setattr(ingest, "WebScraper", lambda: scraper)
    monkeypatch.setattr(
        ingest,
        "safe_get",
        AsyncMock(return_value=httpx.Response(200, content=b"image")),
    )
    monkeypatch.setattr(ingest.tempfile, "gettempdir", lambda: str(tmp_path))
    tasks = BackgroundTasks()
    with pytest.raises(HTTPException) as error:
        asyncio.run(
            ingest._ingest_url(
                tasks,
                SimpleNamespace(url="https://example.com", content_type="web_page"),
                "local-user",
            )
        )
    assert error.value.status_code == 503
    assert tasks.tasks == []
    assert len(inserted) == 2
    assert inserted[1]["memory_id"] == inserted[0]["id"]
    deleted_ids = [
        call.args[1] for call in memory_table.delete.return_value.eq.call_args_list
    ]
    assert set(deleted_ids) == {inserted[0]["id"], inserted[1]["id"]}
    key = inserted[0]["thumbnail_storage_path"].removeprefix("thumbnails/")
    db.storage.from_.return_value.remove.assert_called_once_with([key])
    assert not list(tmp_path.iterdir())
