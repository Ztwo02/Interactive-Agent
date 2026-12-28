"""No inherited proxies or redirects. Resolve hostnames in the connector, not in a preflight."""
from __future__ import annotations

from contextlib import asynccontextmanager
from ipaddress import ip_address, ip_network
from urllib.parse import urlsplit
import re
import ssl

import aiohttp
from aiohttp.resolver import ThreadedResolver

_LOCAL = tuple(map(ip_network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16",
                                "127.0.0.0/8", "::1/128", "fc00::/7")))


def allowed_ip(host):
    ip = ip_address(host)
    return any(ip in block for block in _LOCAL)


def private_url(value):
    """Only loopback can use plain HTTP. IP literals must be private even with TLS."""
    error = ValueError("私有服务地址需为内网 HTTPS 或本机回环 HTTP。")
    try:
        u = urlsplit(value)
        host = u.hostname or ""
        port = u.port
    except ValueError:
        raise error from None
    if (not host or u.scheme not in {"http", "https"} or u.username is not None
            or u.query or u.fragment or port == 0 or "\\" in value
            or re.search(r"[\s%?#]|[\x00-\x1f]", value) or ".." in u.path
            or (u.scheme == "http" and host not in ("127.0.0.1", "::1", "localhost"))):
        raise error
    try:
        ip_address(host)
    except ValueError:
        if (host != "localhost" and not host.endswith((".internal", ".lan", ".local", ".svc",
                                                       ".corp", ".intranet"))):
            raise error
    else:
        if not allowed_ip(host):
            raise error
    return value.rstrip("/")


class PrivateResolver(ThreadedResolver):
    async def resolve(self, *args, **kwargs):
        rows = await super().resolve(*args, **kwargs)
        if not rows or not all(allowed_ip(row["host"]) for row in rows):
            raise OSError("Service resolved outside the private network")
        return rows


@asynccontextmanager
async def internal_client(base, *, ca=None, timeout=10):
    private_url(base)
    context = ssl.create_default_context(cafile=ca) if ca else True
    resolver = PrivateResolver()
    try:
        connector = aiohttp.TCPConnector(resolver=resolver, ssl=context)
        async with aiohttp.ClientSession(
            connector=connector, trust_env=False, cookie_jar=aiohttp.DummyCookieJar(),
            timeout=aiohttp.ClientTimeout(total=timeout, sock_connect=5),
        ) as client:
            yield client
    finally:
        await resolver.close()
