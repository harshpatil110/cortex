"""Bounded public HTTP downloads with DNS pinning and redirect validation."""

import asyncio
import ipaddress
import socket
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


async def safe_get(url: str, max_bytes: int = 10 * 1024 * 1024) -> httpx.Response:
    """Connect to the validated IP, retaining Host and TLS certificate checks.

    A fresh validation is required on every redirect. Environment proxies are
    disabled so they cannot bypass the pinned destination. Limits apply to the
    decompressed body as it is streamed, including responses without a length.
    """
    async with httpx.AsyncClient(timeout=20, trust_env=False) as client:
        for _ in range(6):
            parsed, ip = await validate_public_url(url)
            async with client.stream(
                "GET",
                parsed.copy_with(host=ip),
                headers={"Host": parsed.netloc.decode("ascii")},
                extensions={"sni_hostname": parsed.host},
            ) as response:
                if response.status_code in {301, 302, 303, 307, 308}:
                    location = response.headers.get("location")
                    if not location:
                        raise ValueError("Redirect is missing its destination")
                    url = urljoin(str(parsed), location)
                    continue
                body = bytearray()
                async for chunk in response.aiter_bytes():
                    if len(body) + len(chunk) > max_bytes:
                        raise ValueError("Downloaded content exceeds size limit")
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
    raise ValueError("Too many redirects")
