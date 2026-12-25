"""One worker process runs one host at a time. Add workers for parallel chats."""
import asyncio
from contextlib import suppress
import logging
import signal

from sqlalchemy.exc import SQLAlchemyError

from .config import Settings
from .dispatch import Dispatcher
from .engine import Stopped, run_demo
from .pi_engine import PiEngine
from .store import LostLease, Store
from .transport import Mailbox

log = logging.getLogger(__name__)


async def execute(dispatch, job, mailbox):
    cfg = dispatch.store.cfg
    run = PiEngine(cfg.model, cfg.gateway).run if cfg.mode == "pi" else run_demo
    controls = asyncio.Queue()

    async def emit(rid, kind, data):
        await asyncio.to_thread(dispatch.emit, job, rid, kind, data)

    async def feed():
        last = 0
        while True:
            now = asyncio.get_running_loop().time()
            renew = now - last >= cfg.lease_seconds / 4
            for packet in await asyncio.to_thread(dispatch.controls, job, renew):
                await controls.put(packet)
                if packet.get("stop"):
                    # A blocked transport must not leave the chat permanently occupied.
                    await asyncio.sleep(12)
                    raise TimeoutError
            if renew:
                last = now
            await mailbox.wait(job.worker)

    monitor = asyncio.create_task(feed())
    task = asyncio.create_task(run(job.rid, job.text, job.history, controls, emit))
    status, reason = "done", None
    try:
        async with asyncio.timeout(cfg.timeout):
            done, _ = await asyncio.wait({task, monitor}, return_when=asyncio.FIRST_COMPLETED)
            if monitor in done:
                await monitor
            await task
    except LostLease:
        return
    except Stopped:
        status = "cancelled"
    except TimeoutError:
        status, reason = "failed", "本轮运行超时，请检查模型与网络设置。"
    except Exception as exc:
        log.warning("Engine failed for run %s (%s)", job.rid, type(exc).__name__)
        status = "failed"
        reason = ("本轮执行失败，请检查 Pi 安装、模型名称和服务商授权。" if cfg.mode == "pi"
                  else "离线演练未完成，请重试或检查本地服务。")
    finally:
        monitor.cancel()
        task.cancel()
        await asyncio.gather(monitor, task, return_exceptions=True)
    with suppress(LostLease):
        await asyncio.to_thread(dispatch.finish, job, status, reason)
        await mailbox.signal(None, job.rid)


async def serve(store):
    mailbox = Mailbox(store.cfg)
    dispatch = Dispatcher(store)
    last = 0
    try:
        while True:
            try:
                now = asyncio.get_running_loop().time()
                if now - last > 3:
                    await asyncio.to_thread(dispatch.expire)
                    last = now
                job = await asyncio.to_thread(dispatch.claim, store.cfg.worker)
                if job:
                    await execute(dispatch, job, mailbox)
                else:
                    await mailbox.wait()
            except SQLAlchemyError:
                log.warning("Database unavailable; waiting to retry")
                await asyncio.sleep(2)
    finally:
        await mailbox.close()


async def main():
    store = Store(Settings.read(worker=True))
    await asyncio.to_thread(store.initialize)
    task = asyncio.create_task(serve(store))
    asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, task.cancel)
    try:
        with suppress(asyncio.CancelledError):
            await task
    finally:
        store.engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
