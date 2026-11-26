"""Background periodic scheduler for autonomous Cloud API cycles and Position Guards."""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING

from okx_agent.agent.orchestrator import TradingOrchestrator
from okx_agent.models import utc_now_iso

if TYPE_CHECKING:
    from okx_agent.agent.position_guard import PositionGuardEngine

logger = logging.getLogger(__name__)


class TradingScheduler:
    """Lightweight asyncio loop for periodic cloud LLM cycles and frequent TP/SL guard checks."""

    def __init__(
        self,
        orchestrator: TradingOrchestrator,
        interval_seconds: int = 900,
        *,
        position_guard: PositionGuardEngine | None = None,
        guard_interval_seconds: int = 60,
    ) -> None:
        self.orchestrator = orchestrator
        self.interval_seconds = max(60, int(interval_seconds))
        self.position_guard = position_guard
        self.guard_interval_seconds = max(15, int(guard_interval_seconds))
        self._task: asyncio.Task[None] | None = None
        self._guard_task: asyncio.Task[None] | None = None
        self.last_run_at: str | None = None
        self.last_error: str | None = None

    @property
    def is_running(self) -> bool:
        return self._task is not None and not self._task.done()

    def start(self, interval_seconds: int | None = None) -> None:
        if interval_seconds is not None:
            self.interval_seconds = max(60, int(interval_seconds))
        if not self.is_running:
            self._task = asyncio.create_task(self._loop(), name="okx-agent-scheduler")
        if self.position_guard is not None and (
            self._guard_task is None or self._guard_task.done()
        ):
            self._guard_task = asyncio.create_task(self._guard_loop(), name="okx-agent-guard-loop")

    async def stop(self) -> None:
        for attr in ("_task", "_guard_task"):
            task = getattr(self, attr)
            if task is not None:
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
                setattr(self, attr, None)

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

    async def _guard_loop(self) -> None:
        while True:
            try:
                kill_active, _ = self.orchestrator.db.get_kill_switch()
                if not kill_active and self.position_guard is not None:
                    await self.position_guard.evaluate_all()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.exception("Scheduled position guard evaluation failed: %s", exc)
            await asyncio.sleep(self.guard_interval_seconds)
