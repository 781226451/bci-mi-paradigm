"""Application entry point for one paradigm and its configuration."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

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
    FileRef,
    Layer,
    ResolvedConfig,
    resolve,
)
from ..core.config_io import sha256_bytes
from ..core.devices import DeviceFamilies
from ..core.params import BOOTSTRAP, DEVICE, EXPERIMENT, config_param_map, plain
from ..recording.stream_meta import check_state_metadata
from ..reward.self_test import test_reward
from ..reward.sink import RewardCatalog, get_reward_catalog
from .draft import edit_layer
from .run_controller import RunController

MAX_IMPORT_BYTES = 256 * 1024
ExportMetadata = Callable[[], Mapping[str, Any]]


def _default_export_metadata() -> dict[str, Any]:
    return {"created_utc": datetime.now(UTC).isoformat(timespec="milliseconds")}


class Station:
    def __init__(
        self,
        *,
        base: ResolvedConfig,
        families: DeviceFamilies,
        reward_catalog: RewardCatalog | None = None,
        control: bool = True,
        locked: bool = False,
        export_metadata: ExportMetadata | None = None,
    ) -> None:
        self.paradigm = base.paradigm
        self.families = families
        self.reward_catalog = reward_catalog or get_reward_catalog()
        self.base = base
        self.control = control
        self.locked = locked
        self._export_metadata = export_metadata or _default_export_metadata
        self._params = config_param_map(self.paradigm.config_class)
        self.controller = RunController(base=base, families=families, control=control, locked=locked)

    @property
    def draft(self) -> ResolvedConfig:
        return self.controller.draft

    def config_state(self) -> tuple[ResolvedConfig, bool]:
        return self.controller.config_state()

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
        self.controller.reset_draft()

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
        draft, version = self.controller._draft_state()
        resolved = resolve(self.paradigm, self.families, [layer], base=draft)
        self.controller.commit_draft(resolved, version)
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

    def request_start(self, resolved: ResolvedConfig, source: str = "web") -> None:
        _, version = self.controller._draft_state()
        self._check_stream_metadata(resolved)
        self.controller.submit(resolved, source, version)

    def _check_stream_metadata(self, resolved: ResolvedConfig) -> None:
        """Fail fast on a state-stream description that cannot be written."""
        if resolved.config.lsl_state:
            check_state_metadata(self.paradigm, resolved.config, self.families)

    def start(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        """Resolve the page's edits over the draft and queue a run (HTTP thread)."""
        self._require_control()
        if self.locked and (payload.get("values") or payload.get("devices")):
            raise RuntimeError("按快照重跑：参数已锁定，只能启动或中止")
        draft, version = self.controller._draft_state()
        resolved = self.resolve_edits(payload, draft=draft)
        self._check_stream_metadata(resolved)
        self.controller.submit(resolved, "web", version)
        return resolved.config.to_dict()

    def reward_self_test(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        """Open a temporary backend, send one pulse, then close it."""
        self._require_control()
        draft, version = self.controller._draft_state()
        resolved = self.resolve_edits(payload, draft=draft)
        self.controller.begin_test(version)
        error = None
        try:
            return test_reward(resolved.config, self.reward_catalog)
        except Exception as exc:
            error = str(exc)
            raise ValueError(error) from exc
        finally:
            self.controller.end_test(error)


    def session_config_file(self, run_id: int) -> tuple[str, bytes]:
        directory = self.controller.session_dir(run_id)
        if not directory:
            raise KeyError(f"run {run_id} has no session directory")
        path = Path(directory) / SESSION_CONFIG_NAME
        return path.name, path.read_bytes()

    def advance(self, step: str) -> dict[str, Any]:
        self._require_control()
        return self.controller.advance(step)

    def request_stop(self) -> bool:
        self._require_control()
        return self.controller.request_stop()

    def snapshot(self) -> dict[str, Any]:
        return self.controller.snapshot()

    def wait_for_change(self, version: int, timeout: float) -> None:
        self.controller.wait_for_change(version, timeout)

    def read_update(self, version, run_counter, offset, lsl_key, *, reset, log_changed):
        return self.controller.read_update(
            version, run_counter, offset, lsl_key, reset=reset, log_changed=log_changed,
        )

    def close(self) -> None:
        self.controller.close()
