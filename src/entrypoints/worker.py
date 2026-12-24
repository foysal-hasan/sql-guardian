"""`platform-worker` runs background jobs. Start more copies to run more at once."""

from __future__ import annotations

import asyncio
import signal
import time
from collections.abc import Mapping, Sequence

import structlog
from prometheus_client import start_http_server

from foundation.config import get_settings
from foundation.domain.privacy import describe
from foundation.infrastructure.jobs import LEASE_SECONDS, Job
from foundation.infrastructure.logs import configure_logs
from foundation.infrastructure.worker_metrics import AI_LIMIT, AI_SPENT, JOBS, JOBS_AGE, JOBS_DUE, JOBS_FAILED
from foundation.services import JobHandler, ProductFactory, Services, build_services
from products import PRODUCTS

log = structlog.get_logger()
IDLE_SECONDS = 0.5


class Worker:
    def __init__(self, services: Services, factories: Sequence[ProductFactory]):
        self._services = services
        products = [factory(services) for factory in factories]
        self._handlers: Mapping[str, JobHandler] = {
            "email.send": self._send_email,
        } | {
            kind: handler for p in products for kind, handler in p.jobs.items()
        }
        self._failed: Mapping[str, JobHandler] = {
            k: h for p in products for k, h in p.failed_jobs.items()
        }
        self.stopping = asyncio.Event()

    async def _send_email(self, job: Job) -> None:
        await self._services.mailer.send(**job.payload)

    async def run_one(self) -> bool:
        job = await self._services.jobs.take()
        if job is None:
            return False
        started, outcome = time.perf_counter(), "done"
        try:
            # Stop before the lease ends, so two workers never run the same job together.
            async with asyncio.timeout(LEASE_SECONDS - 30):
                await self._handlers[job.kind](job)
            await self._services.jobs.finish(job)
        except Exception as e:
            outcome = "failed" if job.last_attempt else "retry"
            log.exception("job_failed", kind=job.kind, job_id=str(job.id), attempt=job.attempts)
            await self._services.jobs.postpone(job, describe(e))
            if job.last_attempt and job.kind in self._failed:
                await self._failed[job.kind](job)
        finally:
            JOBS.labels(job.kind, outcome).observe(time.perf_counter() - started)
        return True

    async def _slot(self) -> None:
        while not self.stopping.is_set():
            try:
                busy = await self.run_one()
            except Exception:
                log.exception("worker_error")
                busy = False
            if not busy:
                await self._pause(IDLE_SECONDS)

    async def _housekeeping(self) -> None:
        ticks = 0
        while not self.stopping.is_set():
            try:
                due, age, failed = await self._services.jobs.waiting()
                JOBS_DUE.set(due)
                JOBS_AGE.set(age)
                JOBS_FAILED.set(failed)
                AI_SPENT.set(await self._services.budget.service_spent_usd())
                AI_LIMIT.set(self._services.settings.ai_monthly_limit_usd)
                if ticks % 40 == 0:
                    await self.clean_up()
            except Exception:
                log.exception("housekeeping_error")
            ticks += 1
            await self._pause(15)

    async def clean_up(self) -> None:
        await self._services.budget.settle_abandoned()
        async with self._services.database.transaction() as db:
            await db.execute("DELETE FROM sessions WHERE expires_at < now()")
            await db.execute("DELETE FROM email_tokens WHERE expires_at < now()")
            await db.execute("DELETE FROM invitations WHERE expires_at < now()")
            await db.execute("DELETE FROM jobs WHERE failed_at < now() - interval '14 days'")

    async def _pause(self, seconds: float) -> None:
        try:
            await asyncio.wait_for(self.stopping.wait(), seconds)
        except TimeoutError:
            pass

    async def run(self) -> None:
        async with asyncio.TaskGroup() as group:
            group.create_task(self._housekeeping())
            for _ in range(self._services.settings.worker_slots):
                group.create_task(self._slot())


async def serve() -> None:
    settings = get_settings()
    configure_logs(settings.environment == "production")
    services = build_services(settings)
    await services.open()
    worker = Worker(services, PRODUCTS)
    for name in (signal.SIGTERM, signal.SIGINT):
        asyncio.get_running_loop().add_signal_handler(name, worker.stopping.set)
    start_http_server(settings.metrics_port)
    log.info("worker_started", slots=settings.worker_slots)
    try:
        await worker.run()  # On SIGTERM, running jobs finish first.
    finally:
        await services.close()
    log.info("worker_stopped")


def main() -> None:
    asyncio.run(serve())
