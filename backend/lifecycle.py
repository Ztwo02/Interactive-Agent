"""Signal-aware shutdown for independent workers. Probes contain no credentials or workload IDs."""
import asyncio
from contextlib import asynccontextmanager
import logging
import os
import signal

from aiohttp import web
from sqlalchemy import text

log = logging.getLogger(__name__)


def ready(store):
    with store.engine.connect() as con:
        con.execute(text("SELECT 1"))


def health_app(store, stop):
    async def check(request):
        if request.path == "/readyz":
            if stop.is_set():
                return web.Response(status=503)
            try:
                await asyncio.wait_for(asyncio.to_thread(ready, store), timeout=2.5)
            except Exception:
                return web.Response(status=503)
        return web.Response(text="ok\n")

    app = web.Application()
    for route in ("/livez", "/readyz", "/startupz"):
        app.router.add_get(route, check)
    return app


@asynccontextmanager
async def probes(store, stop):
    port = int(os.getenv("IA_PROBE_PORT","0"))
    if not port:
        yield
        return
    runner = web.AppRunner(health_app(store, stop), access_log=None, shutdown_timeout=2)
    await runner.setup()
    try:
        await web.TCPSite(runner, "0.0.0.0", port).start()
        yield
    finally:
        await runner.cleanup()


async def supervise(store, work):
    """Run after schema validation. A signal stops admission while active jobs retain their lease."""
    loop = asyncio.get_running_loop()
    stop = asyncio.Event()
    grace = int(os.getenv("IA_DRAIN_SECONDS", "60"))
    if not 1 <= grace <= 3600:
        raise ValueError("请将 IA_DRAIN_SECONDS 设在 1 到 3600 秒之间。")
    installed = []
    try:
        for sig in (signal.SIGTERM, signal.SIGINT):
            try:
                loop.add_signal_handler(sig, stop.set)
                installed.append(sig)
            except NotImplementedError:
                break
        async with probes(store, stop):
            task = asyncio.create_task(work(stop))
            signal_received = asyncio.create_task(stop.wait())
            try:
                await asyncio.wait({task, signal_received}, return_when=asyncio.FIRST_COMPLETED)
                if not task.done():
                    log.info("Draining the current task")
                    if not (await asyncio.wait({task}, timeout=grace))[0]:
                        log.warning("Shutdown deadline reached; unfinished work requires reconciliation")
                        return
                await task
            finally:
                signal_received.cancel()
                task.cancel()
                await asyncio.gather(task, signal_received, return_exceptions=True)
    finally:
        for sig in installed:
            loop.remove_signal_handler(sig)
