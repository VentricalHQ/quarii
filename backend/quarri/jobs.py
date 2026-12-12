"""In-memory job manager. Jobs run only when requested, one at a time, and are forgotten after a while.

Results are streamed to the browser as events and are not stored on the server beyond a bounded
reconnect buffer. A server restart ends running jobs; the browser keeps what it already received.
"""

from __future__ import annotations

import asyncio
import json
import secrets
import time
from collections import deque
from collections.abc import AsyncIterator
from dataclasses import asdict

from .crawler import CrawlSpec, crawl
from .fetcher import Fetcher
from .render import Browser

BUFFER_BYTES = 32 * 1024 * 1024
MAX_QUEUED = 5
RETENTION_SECONDS = 600


class QueueFull(Exception):
    pass


class Job:
    def __init__(self, spec: CrawlSpec) -> None:
        self.id = secrets.token_urlsafe(9)
        self.spec = spec
        self.state = "queued"  # queued | running | done | cancelled | failed
        self.created = time.time()
        self.finished: float | None = None
        self.summary: dict | None = None
        self.cancel = asyncio.Event()
        self.task: asyncio.Task | None = None
        self._events: deque[tuple[int, str, str, int]] = deque()  # (id, type, json, size)
        self._bytes = 0
        self._next_id = 1
        self._cond = asyncio.Condition()
        self.closed = False  # set after the final event, so streams never end early

    async def emit(self, event: dict) -> None:
        data = json.dumps(event, separators=(",", ":"))
        size = len(data)
        async with self._cond:
            self._events.append((self._next_id, event["type"], data, size))
            self._next_id += 1
            self._bytes += size
            while self._bytes > BUFFER_BYTES and len(self._events) > 1:
                _, _, _, old = self._events.popleft()
                self._bytes -= old
            self._cond.notify_all()

    async def stream(self, after: int = 0) -> AsyncIterator[tuple[int, str, str] | None]:
        """Yield (id, type, json) events after `after`; yield None as a heartbeat every 15 s."""
        cursor = after
        while True:
            async with self._cond:
                pending = [e for e in self._events if e[0] > cursor]
                if not pending:
                    if self.closed:
                        return
                    try:
                        await asyncio.wait_for(self._cond.wait(), timeout=15)
                    except TimeoutError:
                        pass
                    pending = [e for e in self._events if e[0] > cursor]
            if not pending:
                yield None
                continue
            for eid, etype, data, _ in pending:
                cursor = eid
                yield eid, etype, data

    def public(self) -> dict:
        return {
            "id": self.id,
            "state": self.state,
            "created": self.created,
            "finished": self.finished,
            "summary": self.summary,
            "spec": asdict(self.spec),
        }


class JobManager:
    def __init__(self, fetcher: Fetcher, browser: Browser | None, *, max_active: int = 1) -> None:
        self.fetcher = fetcher
        self.browser = browser
        self._sem = asyncio.Semaphore(max_active)
        self._jobs: dict[str, Job] = {}

    def _purge(self) -> None:
        now = time.time()
        for jid in [j for j, job in self._jobs.items()
                    if job.finished and now - job.finished > RETENTION_SECONDS]:
            del self._jobs[jid]

    def get(self, job_id: str) -> Job | None:
        return self._jobs.get(job_id)

    def create(self, spec: CrawlSpec) -> Job:
        self._purge()
        waiting = sum(1 for j in self._jobs.values() if j.state in ("queued", "running"))
        if waiting > MAX_QUEUED:
            raise QueueFull("too many jobs waiting; wait for one to finish or cancel it")
        job = Job(spec.clamped())
        self._jobs[job.id] = job
        job.task = asyncio.create_task(self._run(job))
        return job

    def cancel(self, job_id: str) -> bool:
        job = self._jobs.get(job_id)
        if not job or job.state not in ("queued", "running"):
            return False
        job.cancel.set()
        return True

    async def _run(self, job: Job) -> None:
        try:
            async with self._sem:
                if job.cancel.is_set():
                    job.state = "cancelled"
                    job.summary = {"stop_reason": "cancelled", "pages": 0}
                else:
                    job.state = "running"
                    await job.emit({"type": "started", "id": job.id, "spec": asdict(job.spec)})
                    try:
                        async with asyncio.timeout(job.spec.max_seconds + 30):  # hard backstop
                            job.summary = await crawl(job.spec, self.fetcher, self.browser,
                                                      job.emit, job.cancel)
                        job.state = "cancelled" if job.summary["stop_reason"] == "cancelled" else "done"
                    except TimeoutError:
                        job.summary = {"stop_reason": "time_limit"}
                        job.state = "done"
        except Exception as exc:  # noqa: BLE001 - a job must never take the server down
            job.state = "failed"
            job.summary = {"stop_reason": "error", "error": exc.__class__.__name__}
        finally:
            job.finished = time.time()
            await job.emit({"type": "finished", "state": job.state, "summary": job.summary})
            async with job._cond:
                job.closed = True
                job._cond.notify_all()
