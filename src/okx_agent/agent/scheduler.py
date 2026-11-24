"""Background periodic scheduler for autonomous Cloud API trading cycles."""

from __future__ import annotations

import asyncio
import logging

from okx_agent.agent.orchestrator import TradingOrchestrator
from okx_agent.models import utc_now_iso

logger = logging.getLogger(__name__)


class TradingScheduler:
    """Lightweight asyncio loop that periodically runs cloud LLM analysis cycles."""

    def __init__(self, orchestrator: TradingOrchestrator, interval_seconds: int = 900) -> None:
        self.orchestrator = orchestrator
        self.interval_seconds = max(60, int(interval_seconds))
        self._task: asyncio.Task[None] | None = None
        self.last_run_at: str | None = None
        self.last_error: str | None = None

    @property
    def is_running(self) -> bool:
        return self._task is not None and not self._task.done()

    def start(self, interval_seconds: int | None = None) -> None:
        if interval_seconds is not None:
            self.interval_seconds = max(60, int(interval_seconds))
        if self.is_running:
            return
        self._task = asyncio.create_task(self._loop(), name="okx-agent-scheduler")

    async def stop(self) -> None:
        if self._task is None:
            return
        self._task.cancel()
        try:
            await self._task
        except asyncio.CancelledError:
            pass
        self._task = None

    async def _loop(self) -> None:
        while True:
            try:
                kill_active, _ = self.orchestrator.db.get_kill_switch()
                if kill_active:
                    logger.info("Scheduler cycle skipped because Kill Switch is active.")
                elif not self.orchestrator.llm_router.has_available_provider():
                    self.last_error = "尚未設定自有雲端 API Key，排程待機中。"
                    logger.info("Scheduler idle: no external LLM API key configured.")
                else:
                    await self.orchestrator.run_cloud_llm_cycle()
                    self.last_run_at = utc_now_iso()
                    self.last_error = None
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.last_error = str(exc)
                logger.exception("Scheduled trading cycle failed: %s", exc)
            await asyncio.sleep(self.interval_seconds)
