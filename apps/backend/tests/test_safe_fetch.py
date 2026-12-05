import asyncio
import socket

import httpx
import pytest

from utils import safe_fetch


@pytest.mark.parametrize(
    "url",
    [
        "file:///etc/passwd",
        "http://user:pass@example.com",
        "http://example.com:8000",
        "http://127.0.0.1",
        "http://169.254.169.254/latest/meta-data",
        "http://[::1]",
        "http://10.0.0.1",
        "http://[::ffff:127.0.0.1]",
    ],
)
def test_private_or_unsafe_urls_rejected(url):
    with pytest.raises(ValueError):
        asyncio.run(safe_fetch.validate_public_url(url))


def test_mixed_dns_answers_rejected(monkeypatch):
    async def resolve(*args, **kwargs):
        return [(socket.AF_INET, 1, 6, "", (ip, 80)) for ip in ["8.8.8.8", "127.0.0.1"]]

    async def run():
        monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", resolve)
        with pytest.raises(ValueError):
            await safe_fetch.validate_public_url("https://example.com")

    asyncio.run(run())


def test_download_pins_dns_and_checks_redirects(monkeypatch):
    seen = []

    async def validate(url):
        seen.append(url)
        if "private" in url:
            raise ValueError("private redirect")
        return httpx.URL(url), "8.8.8.8"

    def handler(request):
        assert request.url.host == "8.8.8.8"
        assert request.headers["host"] == "example.com"
        assert request.extensions["sni_hostname"] == "example.com"
        return httpx.Response(302, headers={"location": "http://private/secret"})

    client_type = httpx.AsyncClient
    monkeypatch.setattr(safe_fetch, "validate_public_url", validate)
    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda **kw: client_type(transport=httpx.MockTransport(handler), **kw),
    )
    with pytest.raises(ValueError, match="private redirect"):
        asyncio.run(safe_fetch.safe_get("https://example.com"))
    assert len(seen) == 2


def test_decompressed_size_is_bounded(monkeypatch):
    async def validate(url):
        return httpx.URL(url), "8.8.8.8"

    client_type = httpx.AsyncClient
    monkeypatch.setattr(safe_fetch, "validate_public_url", validate)
    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda **kw: client_type(
            transport=httpx.MockTransport(
                lambda r: httpx.Response(200, content=b"123456")
            ),
            **kw,
        ),
    )
    with pytest.raises(ValueError, match="size limit"):
        asyncio.run(safe_fetch.safe_get("https://example.com", max_bytes=5))
