"""One worker process runs one host at a time. Add workers for parallel chats."""
import asyncio
from contextlib import suppress
import logging
from .lifecycle import supervise

from sqlalchemy.exc import SQLAlchemyError

from .config import Settings
from .cluster import inventory
from .accounts import Project
from .models import ProjectBudget
from .dispatch import Dispatcher
from .engine import Stopped, run_demo
from .pi_engine import PiEngine
from .store import LostLease, Store
from .transport import Mailbox

log = logging.getLogger(__name__)


def build_tools(store, job):
    from .catalog import add_inspection
    from .retrieval import add_knowledge, guard
    from .changes import add_proposals
    from .capabilities import install
    from .knowledge_access import instruction
    from .toolbox import Toolbox
    def active(rid):
        with store.tx(False) as db:
            guard(db, job.project, job.owner, job, rid)
        return inventory(job.project)
    async def lookup(rid):
        return await asyncio.to_thread(active, rid)
    targets = inventory(job.project)
    with store.tx(False) as db:
        project = db.get(Project, job.project)
        if not project or project.id != job.project:
            raise LostLease
        box = Toolbox(instruction(db, job.project, job.owner))
        add_knowledge(box, store, job)
        add_inspection(box, targets, lookup)
        add_proposals(box, store, job, targets)
        install(box, store, job, targets, lookup)
        box.max_calls = db.get(ProjectBudget, project.id).tool_limit
    return box


async def execute(dispatch, job, mailbox, *, tools=None):
    cfg = dispatch.store.cfg
    async def run(*args):
        if cfg.mode != "pi":
            return await run_demo(*args)
        registry = tools
        if registry is None and cfg.platform:
            registry = await asyncio.to_thread(build_tools, dispatch.store, job)
        return await PiEngine(cfg.model, cfg.gateway, registry).run(*args)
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
            await mailbox.wait(job.worker, job.project)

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
        # Cancel a still-owned context whose knowledge access was withdrawn.
        # A new claim or an actual lease expiry will fail the guarded close.
        status, reason = "cancelled", "执行上下文已失效。"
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


async def serve(store, stop=None):
    stop = stop or asyncio.Event()
    mailbox = Mailbox(store.cfg)
    dispatch = Dispatcher(store)
    async def sweep():
        while True:
            try:
                await asyncio.to_thread(dispatch.expire)
            except SQLAlchemyError:
                log.warning("Lease sweep unavailable")
            await asyncio.sleep(3)
    watchdog = asyncio.create_task(sweep())
    try:
        while not stop.is_set():
            try:
                job = await asyncio.to_thread(dispatch.claim, store.cfg.worker)
                if job:
                    await execute(dispatch, job, mailbox)
                else:
                    await mailbox.wait()
            except SQLAlchemyError:
                log.warning("Database unavailable; waiting to retry")
                await asyncio.sleep(2)
    finally:
        watchdog.cancel()
        await asyncio.gather(watchdog, return_exceptions=True)
        await mailbox.close()


async def main():
    store = Store(Settings.read(worker=True))
    try:
        await asyncio.to_thread(store.initialize)
        await supervise(store, lambda stop: serve(store, stop))
    finally:
        store.engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
