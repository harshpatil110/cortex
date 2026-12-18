import asyncio
import io
import tempfile
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from fastapi import BackgroundTasks
from starlette.datastructures import UploadFile

from utils import safe_fetch


class Chunks(httpx.AsyncByteStream):
    async def __aiter__(self):
        for _ in range(4):
            yield b"x" * 65536


def transport(monkeypatch, handler):
    async def validate(url):
        if "private" in url:
            raise ValueError("Private destination")
        return httpx.URL(url), "8.8.8.8"

    client = httpx.AsyncClient
    monkeypatch.setattr(safe_fetch, "validate_public_url", validate)
    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda **kw: client(transport=httpx.MockTransport(handler), **kw),
    )


def test_media_streams_to_disk_and_pins_dns(monkeypatch, tmp_path):
    def handler(request):
        assert request.url.host == "8.8.8.8"
        assert request.headers["host"] == "example.com"
        assert request.extensions["sni_hostname"] == "example.com"
        return httpx.Response(200, stream=Chunks())

    transport(monkeypatch, handler)
    path = tmp_path / "video.mp4"
    asyncio.run(safe_fetch.safe_download("https://example.com", path, 4 * 65536))
    assert path.stat().st_size == 4 * 65536
    assert path.read_bytes() == b"x" * (4 * 65536)


@pytest.mark.parametrize("failure", ["size", "http", "redirect", "connection"])
def test_failed_download_leaves_no_partial_file(monkeypatch, tmp_path, failure):
    def handler(request):
        if failure == "http":
            return httpx.Response(503)
        if failure == "redirect":
            return httpx.Response(302, headers={"location": "https://private/secret"})
        if failure == "connection":
            raise httpx.ConnectError("offline")
        return httpx.Response(200, stream=Chunks())

    transport(monkeypatch, handler)
    path = tmp_path / "video.mp4"
    with pytest.raises((ValueError, httpx.HTTPError)):
        asyncio.run(safe_fetch.safe_download("https://example.com", path, 65536))
    assert not path.exists()


def test_existing_file_is_preserved(monkeypatch, tmp_path):
    transport(monkeypatch, lambda r: httpx.Response(200, stream=Chunks()))
    path = tmp_path / "existing.mp4"
    path.write_bytes(b"original")
    with pytest.raises(FileExistsError):
        asyncio.run(safe_fetch.safe_download("https://example.com", path, 1000000))
    assert path.read_bytes() == b"original"


def test_compressed_media_is_rejected_before_decompression(monkeypatch, tmp_path):
    def handler(request):
        assert request.headers["accept-encoding"] == "identity"
        return httpx.Response(
            200, headers={"content-encoding": "gzip"}, stream=Chunks()
        )

    transport(monkeypatch, handler)
    path = tmp_path / "compressed.mp4"
    with pytest.raises(ValueError, match="Compressed"):
        asyncio.run(safe_fetch.safe_download("https://example.com", path, 1000000))
    assert not path.exists()


@pytest.mark.parametrize("spool_limit", [1024, 1024 * 1024])
def test_upload_uses_bounded_multipart_reads(monkeypatch, spool_limit):
    from services import storage_service

    data = b"x" * (4 * 65536)
    source = tempfile.SpooledTemporaryFile(max_size=spool_limit)
    source.write(data)
    source.seek(0)
    upload = UploadFile(file=source, filename="video.mp4")
    upload.read = AsyncMock(wraps=upload.read)
    monkeypatch.setattr(storage_service, "supabase", object())
    monkeypatch.setattr(
        storage_service.magic, "from_buffer", lambda *a, **kw: "video/mp4"
    )

    def persist(bucket, path, stream, mime, content_type, user_id):
        assert isinstance(stream, io.BufferedReader)
        assert stream.tell() == 0
        request = httpx.Request(
            "POST",
            "https://storage.example",
            files={"file": ("video.mp4", stream, mime)},
        )
        parts = list(request.stream)
        assert max(map(len, parts)) <= 65536
        assert data in b"".join(parts)
        return {"memory_id": "memory", "job_id": "job"}

    monkeypatch.setattr(storage_service, "_persist_upload", persist)
    result = asyncio.run(storage_service.process_upload(upload, "user"))
    assert result["job_id"] == "job"
    upload.read.assert_awaited_once_with(2048)


def test_url_video_passes_open_file_to_storage(monkeypatch, tmp_path):
    from routers import ingest

    database = MagicMock()
    query = database.table.return_value

    def insert(row):
        query.execute.return_value = SimpleNamespace(data=[row])
        return query

    query.insert.side_effect = insert
    monkeypatch.setattr(ingest, "supabase", database)
    monkeypatch.setattr(ingest.tempfile, "gettempdir", lambda: str(tmp_path))
    scraper = SimpleNamespace(
        scrape=AsyncMock(
            return_value={
                "mp4_url": "https://example.com/video.mp4",
                "webpage_url": "https://www.instagram.com/reel/test/",
                "creator_metadata": {},
            }
        )
    )
    monkeypatch.setattr(ingest, "InstagramScraper", lambda: scraper)

    async def download(url, destination, max_bytes):
        assert max_bytes == 500 * 1024 * 1024
        with open(destination, "xb") as output:
            output.write(b"video")

    monkeypatch.setattr(ingest, "safe_download", download)
    uploaded = []

    def upload(key, content, **kwargs):
        assert isinstance(content, io.BufferedReader)
        assert not content.closed
        uploaded.append(content.read(65536))

    database.storage.from_.return_value.upload.side_effect = upload
    tasks = BackgroundTasks()
    result = asyncio.run(
        ingest._ingest_url(
            tasks,
            SimpleNamespace(
                url="https://www.instagram.com/reel/test/",
                content_type="instagram_reel",
            ),
            "user",
        )
    )
    assert result.status == "QUEUED"
    assert uploaded == [b"video"]
    assert len(tasks.tasks) == 1
    assert not list(tmp_path.iterdir())
