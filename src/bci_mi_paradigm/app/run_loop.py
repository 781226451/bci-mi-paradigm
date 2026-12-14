"""Run accepted sessions serially on the main thread."""

from collections.abc import Callable
from typing import Any

from loguru import logger

from ..core.config_resolve import ResolvedConfig
from ..reward.sink import RewardCatalog, use_reward_catalog
from .run_controller import RunController, SessionView


class RunLoop:
    def __init__(
        self, controller: RunController, run: Callable[[ResolvedConfig, SessionView], Any],
        reward_catalog: RewardCatalog,
    ) -> None:
        self.controller = controller
        self.run = run
        self.reward_catalog = reward_catalog

    def serve(self) -> None:
        """Run sessions one after another until the station is closed."""
        while True:
            request = self.controller.acquire()
            if request is None:
                return
            resolved, source, run_id = request
            view = SessionView(self.controller, run_id)
            try:
                with use_reward_catalog(self.reward_catalog):
                    result = self.run(resolved, view)
            except KeyboardInterrupt:
                self.controller.finish(run_id, "stopped")
                raise
            except BaseException as exc:
                logger.exception("session failed: {}", exc)
                self.controller.finish(run_id, "failed", error=f"{type(exc).__name__}: {exc}")
                if isinstance(exc, SystemExit):
                    raise
            else:
                stopped = view.stop_requested or bool((result or {}).get("aborted"))
                self.controller.finish(run_id, "aborted" if stopped else "finished", summary=result)
