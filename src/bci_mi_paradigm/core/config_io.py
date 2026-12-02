"""Configuration files: experiment files, device files and session snapshots.

Three kinds of TOML file share one value format:

* an **experiment file** holds flat ``EXPERIMENT`` and ``BOOTSTRAP`` keys;
* a **device file** holds flat ``DEVICE`` keys plus ``[input_devices.<kind>]``
  and ``[reward_devices.<kind>]`` tables;
* a **session configuration file** (``session-config.toml``) holds
  ``[session]`` metadata and ``[config]``: every value of the session except
  the process start-up settings (``BOOTSTRAP`` scope, the web panel's
  ``dashboard*``), which describe how the operator ran the panel rather than
  the session, and must be chosen again on each start.

The session file exists to reproduce a session, so it holds values only.
Where each value came from (files, flags, panel edits) lives in memory
(:class:`~.config_resolve.ResolvedConfig`) for the panel's source badges.

Writing always reads the text back and compares it value by value, so a file
this module writes can always be loaded again.
"""

from __future__ import annotations

import hashlib
import os
import tempfile
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

import tomli_w

from .config_resolve import (
    ALL_SCOPES,
    CONFIG_FILE,
    DEVICE_FILE,
    DEVICE_FILE_SCOPES,
    EXPERIMENT_FILE_SCOPES,
    FileRef,
    Layer,
    ResolvedConfig,
)
from .params import (
    BOOTSTRAP,
    DEVICE,
    EXPERIMENT,
    ConfigError,
    config_params,
    device_families_of,
    plain,
    section_field,
)

if TYPE_CHECKING:
    from .config import BaseConfig

SCHEMA_VERSION = 1
SESSION_CONFIG_NAME = "session-config.toml"
SESSION_KIND = "session"
EXPORT_KIND = "export"


# ----------------------------------------------------------------------
# Encoding
# ----------------------------------------------------------------------
def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _first_difference(expected: Any, actual: Any, path: str = "") -> str | None:
    if isinstance(expected, Mapping):
        if not isinstance(actual, Mapping):
            return path or "<root>"
        for key in expected.keys() | actual.keys():
            child = f"{path}.{key}" if path else str(key)
            if key not in expected or key not in actual:
                return child
            found = _first_difference(expected[key], actual[key], child)
            if found:
                return found
        return None
    if type(expected) is not type(actual) or expected != actual:
        return path or "<root>"
    return None


def dumps_toml(data: Mapping[str, Any]) -> str:
    """Encode ``data`` as TOML and prove that it reads back unchanged."""
    document = plain(data)
    try:
        text = tomli_w.dumps(document)
    except (TypeError, ValueError) as exc:
        raise ConfigError(f"cannot be written as TOML: {exc}") from exc
    try:
        decoded = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:  # pragma: no cover - encoder bug
        raise ConfigError(f"written TOML does not parse: {exc}") from exc
    where = _first_difference(document, decoded)
    if where is not None:
        raise ConfigError("value does not survive a TOML round trip", path=where)
    return text


def write_text_atomic(path: Path, text: str) -> None:
    """Write ``text`` next to ``path`` and move it into place."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
        os.replace(temporary, path)
    except BaseException:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise


# ----------------------------------------------------------------------
# Reading input files
# ----------------------------------------------------------------------
def read_toml_bytes(data: bytes, origin: str) -> dict[str, Any]:
    try:
        return tomllib.loads(data.decode("utf-8-sig"))
    except UnicodeDecodeError as exc:
        raise ConfigError(f"not UTF-8 text: {exc}", origin=origin) from exc
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"invalid TOML: {exc}", origin=origin) from exc


def read_toml_file(path: str | Path) -> tuple[dict[str, Any], FileRef]:
    path = Path(path)
    try:
        data = path.read_bytes()
    except OSError as exc:
        raise ConfigError(f"cannot read file: {exc}", origin=str(path)) from exc
    table = read_toml_bytes(data, str(path))
    return table, FileRef(str(path.resolve()), sha256_bytes(data))


def is_session_table(table: Mapping[str, Any]) -> bool:
    """A session file has ``[session]`` and ``[config]`` tables.

    (``session`` alone is also an ordinary string field, the session label.)
    """
    return isinstance(table.get("config"), Mapping) or isinstance(table.get("session"), Mapping)


def experiment_file_layer(path: str | Path) -> Layer:
    table, ref = read_toml_file(path)
    if is_session_table(table):
        raise ConfigError(
            "is a session configuration file; use `replay` or `export --from`",
            origin=str(path),
        )
    return Layer(CONFIG_FILE, table, str(path), EXPERIMENT_FILE_SCOPES, ref)


def device_file_layer(path: str | Path) -> Layer:
    table, ref = read_toml_file(path)
    if is_session_table(table):
        raise ConfigError(
            "is a session configuration file; use `replay` or `export --from`",
            origin=str(path),
        )
    return Layer(DEVICE_FILE, table, str(path), DEVICE_FILE_SCOPES, ref, exclusive=True)


def classify_table(config_class: type[BaseConfig], table: Mapping[str, Any]) -> str:
    """``session``, ``experiment`` or ``device`` for an uploaded file."""
    if is_session_table(table):
        return SESSION_KIND
    scopes: dict[str, str] = {item.name: item.scope for item in config_params(config_class)}
    for family in device_families_of(config_class):
        scopes[section_field(family)] = DEVICE
    unknown = sorted(set(table) - set(scopes))
    if unknown:
        raise ConfigError(f"unknown configuration key(s): {', '.join(unknown)}")
    kinds = {DEVICE if scopes[key] == DEVICE else EXPERIMENT for key in table}
    if len(kinds) > 1:
        raise ConfigError(
            "mixes experiment and device settings; a file must hold one kind"
        )
    return kinds.pop() if kinds else EXPERIMENT


# ----------------------------------------------------------------------
# Plain configuration tables
# ----------------------------------------------------------------------
def config_table(config: BaseConfig) -> dict[str, Any]:
    """Every value, in declaration order, with device sections last."""
    return config.to_dict()


def bootstrap_fields(config_class: type[BaseConfig]) -> frozenset[str]:
    """Process start-up settings (the web panel); never part of a session snapshot."""
    return frozenset(item.name for item in config_params(config_class) if item.scope == BOOTSTRAP)


def snapshot_table(config: BaseConfig) -> dict[str, Any]:
    """The ``[config]`` table of a session file: everything but start-up settings."""
    excluded = bootstrap_fields(type(config))
    return {key: value for key, value in config_table(config).items() if key not in excluded}


def split_table(
    config_class: type[BaseConfig], table: Mapping[str, Any]
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Split a complete ``[config]`` table into experiment and device files."""
    experiment: dict[str, Any] = {}
    device: dict[str, Any] = {}
    for item in config_params(config_class):
        if item.name not in table:
            continue
        target = device if item.scope == DEVICE else experiment
        target[item.name] = table[item.name]
    for family in device_families_of(config_class):
        name = section_field(family)
        sections = {kind: dict(values) for kind, values in table.get(name, {}).items() if values}
        if sections:
            device[name] = sections
    return experiment, device


def _drop_none(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {key: _drop_none(item) for key, item in value.items() if item is not None}
    return value


def session_document(resolved: ResolvedConfig, session: Mapping[str, Any]) -> dict[str, Any]:
    """The full ``session-config.toml`` content."""
    meta = {"schema_version": SCHEMA_VERSION, **dict(session), "paradigm": resolved.paradigm.name}
    if resolved.replay_of is not None and "replay_of" not in meta:
        ref = resolved.replay_of
        meta["replay_of"] = {
            "path": ref.path,
            "sha256": ref.sha256,
            "session_id": ref.session_id,
            "code": dict(ref.code),
        }
    return {
        "session": _drop_none(meta),
        "config": snapshot_table(resolved.config),
    }


def write_session_config(
    path: Path, resolved: ResolvedConfig, session: Mapping[str, Any]
) -> str:
    """Atomically write a session configuration file; return its sha256."""
    text = dumps_toml(session_document(resolved, session))
    write_text_atomic(path, text)
    return sha256_bytes(text.encode("utf-8"))


@dataclass(frozen=True)
class SessionDocument:
    """A parsed ``session-config.toml``."""

    path: str
    sha256: str
    session: Mapping[str, Any]
    config: Mapping[str, Any]

    @property
    def paradigm(self) -> str:
        return str(self.session["paradigm"])

    @property
    def session_id(self) -> str | None:
        value = self.session.get("id")
        return str(value) if value is not None else None


def parse_session_document(data: bytes, origin: str) -> SessionDocument:
    document = read_toml_bytes(data, origin)
    for table in ("session", "config"):
        if not isinstance(document.get(table), Mapping):
            raise ConfigError(f"missing [{table}] table", origin=origin)
    session = document["session"]
    version = session.get("schema_version")
    if version != SCHEMA_VERSION:
        raise ConfigError(
            f"schema_version {version!r} is not supported (expected {SCHEMA_VERSION})",
            path="session.schema_version", origin=origin,
        )
    if session.get("kind") not in (SESSION_KIND, EXPORT_KIND):
        raise ConfigError("kind must be 'session' or 'export'", path="session.kind", origin=origin)
    if not isinstance(session.get("paradigm"), str):
        raise ConfigError("missing paradigm", path="session.paradigm", origin=origin)
    return SessionDocument(
        path=origin,
        sha256=sha256_bytes(data),
        session=session,
        config=document["config"],
    )


def read_session_config(path: str | Path) -> SessionDocument:
    path = Path(path)
    try:
        data = path.read_bytes()
    except OSError as exc:
        raise ConfigError(f"cannot read file: {exc}", origin=str(path)) from exc
    return parse_session_document(data, str(path.resolve()))


def load_session_config(path: str | Path) -> dict[str, Any]:
    """Read a ``session-config.toml`` for analysis scripts.

    Returns ``session`` (metadata) and ``config`` (every value).
    """
    document = read_session_config(path)
    return {"session": dict(document.session), "config": dict(document.config)}


def check_complete(
    config_class: type[BaseConfig],
    table: Mapping[str, Any],
    selected: Mapping[str, tuple[str, ...]],
    origin: str,
) -> None:
    """A replayed ``[config]`` must hold exactly the session fields of this version.

    Start-up settings (``BOOTSTRAP``) are not session fields.  ``selected``
    maps a family's section field to ``(kind, *required names)``.
    """
    names = {item.name for item in config_params(config_class)} - bootstrap_fields(config_class)
    sections = {section_field(family) for family in device_families_of(config_class)}
    missing = sorted(names - set(table))
    if missing:
        raise ConfigError(f"missing field(s): {', '.join(missing)}", origin=origin)
    unknown = sorted(set(table) - names - sections)
    if unknown:
        raise ConfigError(f"unknown field(s): {', '.join(unknown)}", origin=origin)
    for section, (kind, *required) in selected.items():
        values = table.get(section, {}).get(kind, {})
        absent = [name for name in required if name not in values]
        if absent:
            paths = ", ".join(f"{section}.{kind}.{name}" for name in absent)
            raise ConfigError(f"missing field(s): {paths}", origin=origin)


def snapshot_layer(document: SessionDocument) -> Layer:
    from .config_resolve import REPLAY

    return Layer(REPLAY, document.config, document.path, ALL_SCOPES)


def export_files(
    resolved: ResolvedConfig, directory: str | Path, session: Mapping[str, Any]
) -> list[Path]:
    """Write ``experiment.toml``, ``devices.toml`` and ``session-config.toml``."""
    directory = Path(directory)
    table = config_table(resolved.config)
    experiment, device = split_table(type(resolved.config), table)
    written = []
    for name, data in (("experiment.toml", experiment), ("devices.toml", device)):
        path = directory / name
        write_text_atomic(path, dumps_toml(data))
        written.append(path)
    path = directory / SESSION_CONFIG_NAME
    write_session_config(path, resolved, {**dict(session), "kind": EXPORT_KIND})
    written.append(path)
    return written


__all__ = [
    "BOOTSTRAP",
    "EXPORT_KIND",
    "SCHEMA_VERSION",
    "SESSION_CONFIG_NAME",
    "SESSION_KIND",
    "SessionDocument",
    "bootstrap_fields",
    "check_complete",
    "classify_table",
    "config_table",
    "device_file_layer",
    "dumps_toml",
    "experiment_file_layer",
    "export_files",
    "load_session_config",
    "parse_session_document",
    "read_session_config",
    "read_toml_bytes",
    "read_toml_file",
    "session_document",
    "snapshot_layer",
    "snapshot_table",
    "split_table",
    "write_session_config",
    "write_text_atomic",
]
