"""Bounded public HTTP downloads with DNS pinning and redirect validation."""

import asyncio
import ipaddress
import socket
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urljoin

import httpx


async def validate_public_url(url: str) -> tuple[httpx.URL, str]:
    parsed = httpx.URL(url)
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.host
        or parsed.username
        or parsed.password
        or parsed.port not in {None, 80, 443}
    ):
        raise ValueError("Only public HTTP(S) URLs on standard ports are allowed")
    try:
        addresses = await asyncio.wait_for(
            asyncio.get_running_loop().getaddrinfo(
                parsed.host,
                parsed.port or (443 if parsed.scheme == "https" else 80),
                type=socket.SOCK_STREAM,
            ),
            timeout=10,
        )
    except (OSError, asyncio.TimeoutError) as exc:
        raise ValueError("URL hostname could not be resolved") from exc
    ips = [address[4][0] for address in addresses]
    if not ips or any(not ipaddress.ip_address(ip).is_global for ip in ips):
        raise ValueError("URLs must resolve exclusively to public IP addresses")
    return parsed, ips[0]


@asynccontextmanager
async def _public_response(url: str):
    """Keep a DNS-pinned response open while its caller consumes the body."""
    # Different domains may share an IP. Do not reuse a TLS connection whose
    # certificate was checked for a previous domain's SNI name.
    async with httpx.AsyncClient(
        timeout=20,
        trust_env=False,
        limits=httpx.Limits(max_keepalive_connections=0),
    ) as client:
        for _ in range(6):
            parsed, ip = await validate_public_url(url)
            async with client.stream(
                "GET",
                parsed.copy_with(host=ip),
                headers={
                    "Host": parsed.netloc.decode("ascii"),
                    "Accept-Encoding": "identity",
                },
                extensions={"sni_hostname": parsed.host},
            ) as response:
                if response.status_code in {301, 302, 303, 307, 308}:
                    location = response.headers.get("location")
                    if not location:
                        raise ValueError("Redirect is missing its destination")
                    url = urljoin(str(parsed), location)
                    continue
                yield response, parsed
                return
    raise ValueError("Too many redirects")


async def _bounded_chunks(response: httpx.Response, max_bytes: int):
    # Avoid a compressed chunk expanding in the decoder before the byte limit
    # can be enforced. Public fetches explicitly request an identity response.
    if response.headers.get("content-encoding", "identity").lower() not in {
        "identity",
        "",
    }:
        raise ValueError("Compressed downloads are not supported")
    received = 0
    async for chunk in response.aiter_bytes(chunk_size=64 * 1024):
        received += len(chunk)
        if received > max_bytes:
            raise ValueError("Downloaded content exceeds size limit")
        yield chunk


async def safe_get(url: str, max_bytes: int = 10 * 1024 * 1024) -> httpx.Response:
    """Buffer a small public response, bounding its decompressed body size."""
    async with _public_response(url) as (response, parsed):
        body = bytearray()
        async for chunk in _bounded_chunks(response, max_bytes):
            body.extend(chunk)
        headers = dict(response.headers)
        headers.pop("content-encoding", None)
        headers.pop("content-length", None)
        return httpx.Response(
            response.status_code,
            headers=headers,
            content=bytes(body),
            request=httpx.Request("GET", parsed),
        )


async def safe_download(url: str, destination, max_bytes: int) -> Path:
    """Stream public media to a new file; remove partial output on any failure.

    DNS, redirects, Host/SNI and TLS checks are shared with safe_get. The file
    is exclusively created so a failed download never replaces existing data.
    """
    destination = Path(destination)
    created = False
    try:
        async with _public_response(url) as (response, _):
            response.raise_for_status()
            with destination.open("xb", buffering=0) as output:
                created = True
                async for chunk in _bounded_chunks(response, max_bytes):
                    output.write(chunk)
        return destination
    except BaseException:
        if created:
            destination.unlink(missing_ok=True)
        raise
