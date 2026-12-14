"""Run sessions serially on the main thread."""

from collections.abc import Callable

from loguru import logger

from ..core.config_resolve import ResolvedConfig
from ..core.paradigm import ExperimentResult
from .run_controller import RunController, RunOutcome
from .run_state import RunRequest, SessionView


class RunLoop:
    def __init__(
        self, controller: RunController,
        run: Callable[[ResolvedConfig, SessionView], ExperimentResult],
    ) -> None:
        self.controller = controller
        self.run = run

    def serve(self) -> None:
        while (acquired := self.controller.acquire()) is not None:
            self._execute(*acquired, propagate=False)

    def run_once(self) -> ExperimentResult:
        acquired = self.controller.acquire()
        if acquired is None:
            return ExperimentResult(aborted=True)
        return self._execute(*acquired, propagate=True)

    def _execute(self, request: RunRequest, view: SessionView, *, propagate: bool) -> ExperimentResult:
        try:
            result = self.run(request.resolved, view)
            outcome = RunOutcome(
                "aborted" if result.aborted else "finished",
                duration_s=result.duration_s, metrics=dict(result.metrics),
            )
            self.controller.finish(request.run_id, outcome)
            return result
        except BaseException as exc:
            status = "stopped" if isinstance(exc, KeyboardInterrupt) else "failed"
            self.controller.finish(request.run_id, RunOutcome(status, f"{type(exc).__name__}: {exc}"))
            if propagate or not isinstance(exc, Exception):
                raise
            logger.exception("session failed: {}", exc)
            return ExperimentResult(aborted=True)
