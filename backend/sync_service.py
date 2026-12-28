"""Dedicated anonymous GitHub fetcher. No application database, model, cluster or document mounts."""
import asyncio
import hmac
import ipaddress
import os
import ssl

from aiohttp import web

from .public_git import github_snapshot, bundle, Denied, Unavailable, Refused, MAX_BYTES
from .sync_protocol import authorization, Ref


def service():
    if any(os.getenv(k) for k in (
        "IA_DATABASE_URL", "IA_REDIS_URL", "IA_KAFKA_BOOTSTRAP", "IA_PRIVATE_MODEL_KEY",
        "IA_TARGETS_FILE", "IA_EXECUTOR_TARGETS_FILE", "IA_CAPABILITIES_FILE", "GITHUB_TOKEN",
        "GH_TOKEN", "DEEPSEEK_API_KEY", "DASHSCOPE_API_KEY", "IA_ACCESS_TOKEN",
    )):
        raise RuntimeError("下载服务不得配置业务凭据。")
    authorization()
    slot = asyncio.Lock()

    async def download(request):
        if (len(request.headers.getall("Authorization", [])) != 1
                or not hmac.compare_digest(request.headers["Authorization"].encode(), authorization().encode())):
            raise web.HTTPUnauthorized()
        if (request.content_type != "application/json" or request.query_string
                or "Content-Encoding" in request.headers):
            raise web.HTTPBadRequest()
        try:
            source = Ref(**await request.json())
        except (ValueError, TypeError):
            raise web.HTTPBadRequest() from None
        if slot.locked():
            raise web.HTTPTooManyRequests()
        async with slot:
            try:
                sha, files = await github_snapshot(source)
                if files is None:
                    return web.Response(status=204)
                raw = bundle(source, sha, files)
                if len(raw) > MAX_BYTES:
                    raise web.HTTPRequestEntityTooLarge(max_size=MAX_BYTES, actual_size=len(raw))
                return web.Response(body=raw, content_type="application/zip", headers={"Cache-Control":"no-store"})
            except Denied:
                raise web.HTTPGone() from None
            except Unavailable:
                raise web.HTTPServiceUnavailable() from None
            except Refused:
                raise web.HTTPUnprocessableEntity() from None

    app = web.Application(client_max_size=2048, handler_args={"auto_decompress":False})
    app.router.add_post("/v1/snapshot", download)
    return app


def main():
    host = os.getenv("IA_SYNC_BIND", "127.0.0.1")
    context = None
    if not ipaddress.ip_address(host).is_loopback or os.getenv("IA_SYNC_CERT"):
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(os.environ["IA_SYNC_CERT"], os.environ["IA_SYNC_KEY"])
    web.run_app(service(), host=host, port=int(os.getenv("IA_SYNC_PORT","8144")),
                ssl_context=context, access_log=None)


if __name__ == "__main__":
    main()
