"""Keep checkpoint Git maintenance off the housekeeping lane that delivers cron results."""

from contextvars import Context
import logging
import threading

from agent.checkpoints import maintenance
from gateway.run_profile_reconcile import profile_scoped_chore

logger = logging.getLogger(__name__)


class CheckpointPruneWorker:
    """One housekeeping loop's prune worker; tick/close belong to that loop's thread.

    The store lock and daily marker still gate actual maintenance. Single flight here also
    prevents a slow prune from accumulating a waiting thread on every housekeeping tick.
    Shutdown cannot interrupt a running Git rewrite safely: drain finitely, report a still
    running daemon, and skip the remaining profiles once stopped.
    """

    def __init__(self, stop_event: threading.Event, runner=None):
        self._stop = stop_event
        self._closed = False
        self._worker: threading.Thread | None = None
        self._prune_profiles = profile_scoped_chore(runner, self._prune_current_profile)

    def _prune_current_profile(self) -> None:
        if not self._closed and not self._stop.is_set():
            maintenance.auto_prune_from_config()

    def _run(self) -> None:
        try:
            self._prune_profiles()
        except Exception as exc:
            logger.debug("Checkpoint prune error: %s", exc, exc_info=True)

    def tick(self) -> None:
        if self._closed or self._stop.is_set() or (self._worker is not None and self._worker.is_alive()):
            return
        # Start outside an ambient turn's context; the callback binds every served profile itself.
        worker = threading.Thread(  # health: allow HX012 -- fresh context; callback explicitly binds each served profile
            target=self._run, name="hermes-checkpoint-prune", daemon=True, context=Context())
        worker.start()
        self._worker = worker

    def close(self, timeout: float = 4.0) -> bool:
        """Refuse new work and drain within the gateway's housekeeping shutdown budget."""
        self._closed = True
        if self._worker is None:
            return True
        self._worker.join(timeout=max(0.0, timeout))
        settled = not self._worker.is_alive()
        if not settled:
            logger.warning("Checkpoint prune still running at gateway shutdown")
        return settled
