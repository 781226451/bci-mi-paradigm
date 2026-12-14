"""Application entry point for one paradigm and its configuration."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from loguru import logger

from ..core.config_io import (
    EXPORT_KIND,
    SESSION_CONFIG_NAME,
    SESSION_KIND,
    classify_table,
    dumps_toml,
    parse_session_document,
    read_toml_bytes,
    session_document,
    split_table,
)
from ..core.config_resolve import (
    IMPORT,
    PANEL_SCOPES,
    WEBUI,
    FileRef,
    Layer,
    ResolvedConfig,
    resolve,
)
from ..core.config_io import sha256_bytes
from ..core.control import TrialCursor
from ..core.devices import DeviceFamilies
from ..core.params import BOOTSTRAP, DEVICE, EXPERIMENT, config_param_map, plain
from ..recording.stream_meta import check_state_metadata
from ..reward.self_test import test_reward
from ..reward.sink import RewardCatalog, get_reward_catalog
from .draft import ConfigDraft, edit_layer
from .run_controller import RunController
from .run_state import RunRequest

MAX_IMPORT_BYTES = 256 * 1024
ExportMetadata = Callable[[], Mapping[str, Any]]


def _default_export_metadata() -> dict[str, Any]:
    return {"created_utc": datetime.now(UTC).isoformat(timespec="milliseconds")}


class Station:
    def __init__(
        self, *, base: ResolvedConfig, families: DeviceFamilies,
        reward_catalog: RewardCatalog | None = None, control: bool = True,
        locked: bool = False, export_metadata: ExportMetadata | None = None,
    ) -> None:
        self.paradigm = base.paradigm
        self.families = families
        self.reward_catalog = reward_catalog or get_reward_catalog()
        self.control = control
        self.locked = locked
        self._export_metadata = export_metadata or _default_export_metadata
        self._params = config_param_map(self.paradigm.config_class)
        self.controller = RunController(ConfigDraft(base))

    @property
    def draft(self) -> ResolvedConfig:
        return self.controller.draft_state()[0]

    def config_state(self) -> tuple[ResolvedConfig, bool]:
        resolved, _, busy = self.controller.draft_state()
        return resolved, busy

    def _require_control(self) -> None:
        if not self.control:
            raise RuntimeError("此页面为只读监控")

    def _require_unlocked(self) -> None:
        if self.locked:
            raise RuntimeError("按快照重跑：参数已锁定，只能启动或中止")

    def resolve_edits(
        self, payload: Mapping[str, Any], *, draft: ResolvedConfig | None = None
    ) -> ResolvedConfig:
        """The draft (or ``draft``) with the page's edits applied; nothing is stored."""
        layer = edit_layer(payload, self.families)
        draft = draft if draft is not None else self.draft
        if layer is None:
            return draft
        if self.locked:
            raise RuntimeError("按快照重跑：参数已锁定，只能启动或中止")
        return resolve(self.paradigm, self.families, [layer], base=draft)

    def reset_draft(self) -> None:
        self._require_control()
        self._require_unlocked()
        self.controller.replace_draft(None)

    def import_config(self, filename: str, data: bytes) -> dict[str, Any]:
        """Layer an uploaded TOML file over the draft."""
        self._require_control()
        self._require_unlocked()
        if len(data) > MAX_IMPORT_BYTES:
            raise ValueError(f"文件过大（上限 {MAX_IMPORT_BYTES // 1024} KB）")
        name = Path(filename or "imported.toml").name
        table = read_toml_bytes(data, name)
        kind = classify_table(self.paradigm.config_class, table)
        if kind == SESSION_KIND:
            document = parse_session_document(data, name)
            if document.paradigm != self.paradigm.name:
                raise ValueError(
                    f"{name} 记录的是 {document.paradigm!r} 范式，当前面板为 {self.paradigm.name!r}"
                )
            values = dict(document.config)
            scopes = PANEL_SCOPES
        else:
            values = dict(table)
            scopes = frozenset({DEVICE}) if kind == DEVICE else frozenset({EXPERIMENT})
        ignored = sorted(
            key for key in values if key in self._params and self._params[key].scope == BOOTSTRAP
        )
        for key in ignored:
            values.pop(key)
        layer = Layer(IMPORT, values, name, scopes, FileRef(name, sha256_bytes(data)))
        draft, version, _ = self.controller.draft_state()
        resolved = resolve(self.paradigm, self.families, [layer], base=draft)
        self.controller.replace_draft(resolved, version)
        logger.info("imported {} ({} file, {} key(s))", name, kind, len(values))
        return {"ok": True, "kind": kind, "ignored": ignored}

    def export_config(self, payload: Mapping[str, Any], fmt: str) -> tuple[str, str]:
        """``(filename, TOML text)`` for the draft plus the page's edits."""
        resolved = self.resolve_edits(payload)
        table = resolved.config.to_dict()
        experiment, device = split_table(self.paradigm.config_class, table)
        if fmt == "experiment":
            return "experiment.toml", dumps_toml(experiment)
        if fmt == "device":
            return "devices.toml", dumps_toml(device)
        if fmt == "session":
            meta = {**dict(self._export_metadata()), "kind": EXPORT_KIND}
            return SESSION_CONFIG_NAME, dumps_toml(session_document(resolved, meta))
        raise ValueError("format 必须是 experiment、device 或 session")

    def validate_devices(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        """Validate a device dialog without opening hardware or changing the draft."""
        self._require_control()
        resolved = self.resolve_edits(payload)
        config = resolved.config
        return {
            family.name: {
                "kind": getattr(config, family.name),
                "params": plain(config.device(family.name)),
            }
            for family in self.families
        }


    def session_config_file(self, run_id: str) -> tuple[str, bytes]:
        directory = self.controller.session_dir(run_id)
        if directory is None:
            raise KeyError(f"run {run_id} has no session directory")
        path = Path(directory) / SESSION_CONFIG_NAME
        return path.name, path.read_bytes()

    def start(self, edits: Mapping[str, Any], *, manual: bool | None = None) -> dict[str, Any]:
        self._require_control()
        draft, version, _ = self.controller.draft_state()
        resolved = self.resolve_edits(edits, draft=draft)
        config = resolved.config
        if config.lsl_state:
            check_state_metadata(self.paradigm, config, self.families)
        request = RunRequest(
            str(uuid4()), resolved, self.control if manual is None else manual,
            config.to_dict(), dict(self.paradigm.progress(config)),
        )
        self.controller.submit(request, version, commit_draft=not self.locked)
        return {"ok": True, "run_id": request.run_id, "config": request.config}

    def stop(self, run_id: str) -> bool:
        self._require_control()
        return self.controller.stop(run_id)

    def advance(self, run_id: str, step: str) -> None:
        self._require_control()
        self.controller.advance(run_id, step)

    def reward_self_test(self, edits: Mapping[str, Any]) -> dict[str, Any]:
        self._require_control()
        draft, version, _ = self.controller.draft_state()
        config = self.resolve_edits(edits, draft=draft).config
        self.controller.begin_test(version)
        error = None
        try:
            return test_reward(config, self.reward_catalog)
        except Exception as exc:
            error = str(exc)
            raise ValueError(error) from exc
        finally:
            self.controller.end_test(error)

    def snapshot(self, trials_from: TrialCursor | None = None) -> dict[str, Any]:
        snapshot = self.controller.snapshot(trials_from)
        return {**snapshot, "paradigm": self.paradigm.name, "control": self.control, "locked": self.locked}

    def wait_for_change(self, version: int, timeout: float) -> int:
        return self.controller.wait_for_change(version, timeout)

    def close(self) -> None:
        self.controller.close()
