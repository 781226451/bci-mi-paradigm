"""The one configuration resolver used by the CLI, the web panel and replay.

Input arrives as ordered *layers* (defaults, files, command line, panel
edits, an imported file, a replayed snapshot).  :func:`resolve` checks which
fields each layer may set, converts every value through its declaration,
merges the layers field by field, expands the selected devices' defaults,
validates the result and records where every value came from.

The result, :class:`ResolvedConfig`, is the only unit in which a configuration
travels: the session writes it to ``session-config.toml`` and components read
its ``config``.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .devices import DeviceFamilies
from .params import (
    BOOTSTRAP,
    DEVICE,
    EXPERIMENT,
    REPLAY_CLASSES,
    SCOPES,
    ConfigError,
    config_param_map,
    device_families_of,
    frozen_sections,
    plain,
    section_field,
)

if TYPE_CHECKING:
    from .config import BaseConfig
    from .paradigm import Paradigm

# --- source kinds --------------------------------------------------------
DEFAULT = "default"
CONFIG_FILE = "config"
DEVICE_FILE = "device"
DEVICE_DEFAULT = "device_default"
CLI = "cli"
WEBUI = "webui"
IMPORT = "import"
REPLAY = "replay"
REPLAY_OVERRIDE = "replay_override"
DERIVED = "derived"
SOURCE_KINDS = (
    DEFAULT, CONFIG_FILE, DEVICE_FILE, DEVICE_DEFAULT, CLI, WEBUI, IMPORT,
    REPLAY, REPLAY_OVERRIDE, DERIVED,
)
_IMPLICIT = frozenset({DEFAULT, DEVICE_DEFAULT})

EXPERIMENT_FILE_SCOPES = frozenset({EXPERIMENT, BOOTSTRAP})
DEVICE_FILE_SCOPES = frozenset({DEVICE})
ALL_SCOPES = frozenset(SCOPES)
PANEL_SCOPES = frozenset({EXPERIMENT, DEVICE})


@dataclass(frozen=True)
class FileRef:
    """An input file: where it was and what it contained."""

    path: str
    sha256: str


@dataclass(frozen=True)
class Source:
    """Where one value came from."""

    kind: str
    file: str | None = None  # key into ResolvedConfig.files

    def __post_init__(self) -> None:
        if self.kind not in SOURCE_KINDS:
            raise ValueError(f"unknown source kind {self.kind!r}")

    def text(self) -> str:
        return f"{self.kind}:{self.file}" if self.file else self.kind

    @classmethod
    def parse(cls, text: str) -> Source:
        kind, _, file = text.partition(":")
        return cls(kind, file or None)


@dataclass(frozen=True)
class ReplayRef:
    """The snapshot a replayed session was started from."""

    path: str
    sha256: str
    session_id: str | None = None
    code: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Layer:
    """One ordered input to the resolver.

    ``values`` maps field names to raw values; a ``<family>_devices`` key maps
    device names to their private parameters.  ``scopes`` limits which fields
    the layer may set and ``replay_classes`` (when given) limits them further.
    Layers marked ``exclusive`` (device files) may not set a path another
    exclusive layer already set.
    """

    kind: str
    values: Mapping[str, Any]
    origin: str
    scopes: frozenset[str] = ALL_SCOPES
    file: FileRef | None = None
    exclusive: bool = False
    replay_classes: frozenset[str] | None = None

    def __post_init__(self) -> None:
        if self.kind not in SOURCE_KINDS:
            raise ValueError(f"unknown layer kind {self.kind!r}")
        if self.replay_classes is not None and not self.replay_classes <= set(REPLAY_CLASSES):
            raise ValueError("unknown replay class")


@dataclass(frozen=True)
class ResolvedConfig:
    """A validated configuration plus the source of every value."""

    paradigm: Paradigm
    config: BaseConfig
    sources: Mapping[str, Source]
    files: Mapping[str, FileRef] = field(default_factory=dict)
    replay_of: ReplayRef | None = None

    def source(self, path: str) -> Source:
        return self.sources.get(path, Source(DEFAULT))

    def file_for(self, path: str) -> FileRef | None:
        source = self.source(path)
        return self.files.get(source.file) if source.file else None


def _file_id(files: dict[str, FileRef], ref: FileRef) -> str:
    for key, existing in files.items():
        if existing == ref:
            return key
    stem = re.sub(r"[^a-z0-9_-]+", "_", Path(ref.path).stem.lower()).strip("_") or "file"
    key = stem
    index = 2
    while key in files:
        key = f"{stem}-{index}"
        index += 1
    files[key] = ref
    return key


def _scope_label(scope: str) -> str:
    return {
        EXPERIMENT: "experiment",
        DEVICE: "device",
        BOOTSTRAP: "startup",
    }[scope]


def resolve(
    paradigm: Paradigm,
    families: DeviceFamilies,
    layers: Sequence[Layer] = (),
    *,
    base: ResolvedConfig | None = None,
    replay_of: ReplayRef | None = None,
) -> ResolvedConfig:
    """Merge ``layers`` (over ``base`` or the declared defaults) and validate."""
    config_class = paradigm.config_class
    params = config_param_map(config_class)
    family_names = device_families_of(config_class)
    families.require(family_names)
    section_names = {section_field(name): name for name in family_names}

    values: dict[str, Any]
    sections: dict[str, dict[str, dict[str, Any]]]
    sources: dict[str, Source]
    files: dict[str, FileRef]
    if base is not None:
        if base.paradigm.name != paradigm.name:
            raise ValueError("base configuration belongs to another paradigm")
        values = {name: getattr(base.config, name) for name in params}
        sections = {
            name: plain(getattr(base.config, section_field(name))) for name in family_names
        }
        sources = dict(base.sources)
        files = dict(base.files)
        replay_of = replay_of or base.replay_of
    else:
        values = {name: item.default for name, item in params.items()}
        sections = {name: {} for name in family_names}
        sources = {name: Source(DEFAULT) for name in params}
        files = {}

    owners: dict[str, str] = {}
    for layer in layers:
        file_id = _file_id(files, layer.file) if layer.file is not None else None
        source = Source(layer.kind, file_id)

        def claim(path: str, layer: Layer = layer) -> None:
            if not layer.exclusive:
                return
            owner = owners.get(path)
            if owner is not None and owner != layer.origin:
                raise ConfigError(
                    f"set by both {owner} and {layer.origin}; keep each key in one file",
                    path=path,
                )
            owners[path] = layer.origin

        for key, raw in layer.values.items():
            if key in section_names:
                family = families[section_names[key]]
                if DEVICE not in layer.scopes:
                    raise ConfigError(
                        "device parameters belong to a device file",
                        path=key, origin=layer.origin,
                    )
                if not isinstance(raw, Mapping):
                    raise ConfigError("must be a table of devices", path=key, origin=layer.origin)
                for kind, settings in raw.items():
                    spec = family.spec(str(kind), origin=layer.origin, path=f"{key}.{kind}")
                    if not isinstance(settings, Mapping):
                        raise ConfigError(
                            "must be a table of parameters",
                            path=f"{key}.{kind}", origin=layer.origin,
                        )
                    declared = spec.param_map
                    for name, value in settings.items():
                        path = f"{key}.{kind}.{name}"
                        item = declared.get(name)
                        if item is None:
                            raise ConfigError(
                                f"unknown parameter; {kind} accepts {sorted(declared) or 'none'}",
                                path=path, origin=layer.origin,
                            )
                        if layer.replay_classes is not None and item.replay not in layer.replay_classes:
                            raise ConfigError(
                                "cannot be changed when replaying a session",
                                path=path, origin=layer.origin,
                            )
                        coerced = item.coerce(value, path=path, origin=layer.origin)
                        claim(path)
                        sections[family.name].setdefault(kind, {})[name] = coerced
                        sources[path] = source
                continue
            item = params.get(key)
            if item is None:
                raise ConfigError("unknown configuration key", path=key, origin=layer.origin)
            if item.scope not in layer.scopes:
                raise ConfigError(
                    f"belongs to the {_scope_label(item.scope)} settings and cannot be set here",
                    path=key, origin=layer.origin,
                )
            if layer.replay_classes is not None and item.replay not in layer.replay_classes:
                raise ConfigError(
                    "cannot be changed when replaying a session", path=key, origin=layer.origin,
                )
            coerced = item.coerce(raw, path=key, origin=layer.origin)
            if item.family is not None:
                families[item.family].spec(coerced, origin=layer.origin)
            claim(key)
            values[key] = coerced
            sources[key] = source

    # Expand the selected devices and their selection-dependent defaults.
    for name in family_names:
        family = families[name]
        kind = values[name]
        spec = family.spec(kind)
        for field_name, default in spec.selection_defaults.items():
            if sources.get(field_name, Source(DEFAULT)).kind in _IMPLICIT:
                values[field_name] = params[field_name].coerce(default, path=field_name)
                sources[field_name] = Source(DEVICE_DEFAULT)
        prefix = section_field(name)
        for other in list(sections[name]):
            if other == kind:
                continue
            settings = sections[name][other]
            for param_name in list(settings):
                path = f"{prefix}.{other}.{param_name}"
                if sources.get(path, Source(DEFAULT)).kind in _IMPLICIT:
                    del settings[param_name]
                    sources.pop(path, None)
            if not settings:
                del sections[name][other]
        selected = sections[name].setdefault(kind, {})
        for item in spec.params:
            path = f"{prefix}.{kind}.{item.name}"
            if item.name in selected:
                continue
            if item.required:
                raise ConfigError(f"{name} device {kind!r} requires this parameter", path=path)
            selected[item.name] = item.default
            sources[path] = Source(DEVICE_DEFAULT)

    # Drop sources of section paths that no longer exist.
    for path in [path for path in sources if "." in path]:
        family_field, kind, param_name = (path.split(".", 2) + ["", ""])[:3]
        name = section_names.get(family_field)
        if name is None or param_name not in sections[name].get(kind, {}):
            sources.pop(path)

    try:
        config = config_class(
            **values,
            **{section_field(name): frozen_sections(sections[name]) for name in family_names},
        )
        config.validate_relations()
    except ConfigError:
        raise
    except (TypeError, ValueError) as exc:
        raise ConfigError(str(exc)) from exc
    for name in family_names:
        spec = families[name].spec(getattr(config, name))
        if spec.validate is not None:
            try:
                spec.validate(config.device(name), config)
            except ConfigError:
                raise
            except (TypeError, ValueError) as exc:
                raise ConfigError(str(exc), path=f"{section_field(name)}.{spec.kind}") from exc

    ordered = {key: sources[key] for key in sorted(sources, key=_path_order(params, section_names))}
    used = {source.file for source in ordered.values() if source.file}
    return ResolvedConfig(
        paradigm=paradigm,
        config=config,
        sources=ordered,
        files={key: ref for key, ref in files.items() if key in used},
        replay_of=replay_of,
    )


def _path_order(params: Mapping[str, Any], sections: Mapping[str, str]):
    order = {name: index for index, name in enumerate(params)}
    offset = len(order)
    for index, name in enumerate(sections):
        order[name] = offset + index

    def key(path: str) -> tuple[int, str]:
        head = path.split(".", 1)[0]
        return order.get(head, len(order)), path

    return key


def replace_sources(
    resolved: ResolvedConfig, kind: str, *, keep: Collection[str] = ()
) -> ResolvedConfig:
    """The same values with every source recorded as ``kind`` (used by replay).

    Paths in ``keep`` (fields the snapshot did not record, such as start-up
    settings) keep their own source.
    """
    return ResolvedConfig(
        paradigm=resolved.paradigm,
        config=resolved.config,
        sources={
            path: source if path in keep else Source(kind)
            for path, source in resolved.sources.items()
        },
        files={},
        replay_of=resolved.replay_of,
    )
