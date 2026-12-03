"""Start one session: allocate its directory, save the snapshot, then run.

The order is fixed and shared by the command line and the web panel:

1. refuse to start when ``require_clean_git`` is set and the worktree is dirty
   (no session directory is created);
2. allocate the session directory and ID (``ses-X``, ``ses-X-2`` ...; the ID
   always equals the directory name);
3. atomically write ``session-config.toml``;
4. write ``code_version.json``, attach ``session.log`` and open the CSV files;
5. tell the monitor the session started (the panel opens its LSL state
   stream here);
6. run the paradigm, which opens the window, input and reward backend and
   reports ``window_opened`` / ``startup_failed`` events.

Any failure after step 3 leaves the snapshot in place.
"""

from __future__ import annotations

import platform
from datetime import UTC, datetime
from collections.abc import Callable
from pathlib import Path
from typing import Any

from loguru import logger

from ..core.config import BaseConfig
from ..core.config_io import SESSION_CONFIG_NAME, SESSION_KIND, write_session_config
from ..core.config_resolve import ResolvedConfig
from ..core.monitor import NullMonitor, SessionMonitor
from ..recording.recorder import SessionRecorder
from ..reward.sink import RewardCatalog, get_reward_catalog, use_reward_catalog
from ..velocity_inputs import input_summary
from .log import add_session_log
from .provenance import collect_code_version, format_code_version, write_code_version

_MAX_SUFFIX = 1000


def allocate_session(config: BaseConfig) -> tuple[str, Path]:
    """The session ID and its directory; a suffix is added to both on a clash."""
    base_id = config.session_id
    root = config.output_dir / config.subject
    session_id = base_id
    for index in range(2, _MAX_SUFFIX):
        directory = root / f"ses-{session_id}"
        if not directory.exists():
            return session_id, directory
        session_id = f"{base_id}-{index}"
    raise RuntimeError(f"could not allocate a session directory under {root}")


def code_summary(version: dict[str, Any]) -> dict[str, Any]:
    return {
        "commit": version.get("commit"),
        "branch": version.get("branch"),
        "dirty": version.get("dirty"),
    }


def session_metadata(
    *,
    session_id: str | None,
    data_dir: Path | None,
    created_utc: str,
    code_version: dict[str, Any],
    kind: str = SESSION_KIND,
) -> dict[str, Any]:
    try:
        import psychopy

        psychopy_version: str | None = psychopy.__version__
    except Exception:  # noqa: BLE001 - metadata only
        psychopy_version = None
    return {
        "kind": kind,
        "id": session_id,
        "data_dir": str(data_dir.resolve()) if data_dir is not None else None,
        "created_utc": created_utc,
        "python_version": platform.python_version(),
        "psychopy_version": psychopy_version,
        "platform": platform.platform(),
        "code": code_summary(code_version),
    }


def stimulus_clock() -> Callable[[], float]:
    """The clock of ``events.csv``: PsychoPy's, which the paradigms time stimuli with."""
    from psychopy import core

    return core.getTime


def utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def start_session(
    resolved: ResolvedConfig,
    monitor: SessionMonitor | None = None,
    *,
    reward_catalog: RewardCatalog | None = None,
) -> dict[str, Any]:
    """Run one session from a resolved configuration and return its summary."""
    config = resolved.config
    paradigm = resolved.paradigm
    monitor = monitor or NullMonitor()

    code_version = collect_code_version()
    if config.require_clean_git and (
        code_version["dirty"] is not False or code_version["commit"] is None
    ):
        detail = format_code_version(code_version)
        logger.error(
            "refusing to start: require_clean_git is set but the git state is {}", detail
        )
        raise RuntimeError(
            "require_clean_git: the worktree is not a clean git commit "
            f"({detail}); commit or stash the changes first"
        )

    session_id, data_dir = allocate_session(config)
    data_dir.mkdir(parents=True, exist_ok=False)
    created_utc = utc_now()
    meta = session_metadata(
        session_id=session_id,
        data_dir=data_dir,
        created_utc=created_utc,
        code_version=code_version,
    )
    config_sha256 = write_session_config(data_dir / SESSION_CONFIG_NAME, resolved, meta)
    write_code_version(data_dir, code_version)
    sink_id = add_session_log(data_dir)
    try:
        recorder = SessionRecorder(
            config,
            directory=data_dir,
            session_id=session_id,
            trial_fields=paradigm.trial_fields,
            created_utc=created_utc,
            config_file=SESSION_CONFIG_NAME,
            config_sha256=config_sha256,
        )
        # Every event shares the stimulus clock, including those written
        # before the paradigm opens its window (a failed marker stream, an
        # LSL state switch from the panel).
        recorder.clock = stimulus_clock()
        try:
            _log_start(resolved, session_id, data_dir, code_version)
            monitor.session_started(recorder)
            with use_reward_catalog(reward_catalog or get_reward_catalog()):
                return paradigm.run(config, recorder, monitor=monitor)
        finally:
            recorder.close()
    finally:
        logger.remove(sink_id)


def _log_start(
    resolved: ResolvedConfig, session_id: str, data_dir: Path, code_version: dict[str, Any]
) -> None:
    config = resolved.config
    paradigm = resolved.paradigm
    logger.info("code version: {}", format_code_version(code_version))
    if code_version["dirty"]:
        logger.warning(
            "git worktree is dirty; only the recorded code.diff/tracked changes "
            "are reproducible from {}",
            code_version["commit_short"] or "the current checkout",
        )
    if resolved.replay_of is not None:
        logger.info(
            "replaying session {} from {}",
            resolved.replay_of.session_id or "(exported configuration)",
            resolved.replay_of.path,
        )
    logger.info("paradigm={} ({})", paradigm.name, paradigm.title)
    logger.info(
        "subject={} session={} {}", config.subject, session_id, paradigm.describe(config)
    )
    logger.info("{}", input_summary(config))
    if config.lsl_state:
        logger.info("LSL state stream: {} @ {} Hz", config.lsl_state_stream, config.lsl_state_rate)
    logger.info("saving to {}", data_dir)
