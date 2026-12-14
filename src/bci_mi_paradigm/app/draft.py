"""Configuration baseline, version and edit resolution."""

from collections.abc import Mapping
from typing import Any

from ..core.config_resolve import PANEL_SCOPES, WEBUI, Layer, ResolvedConfig, resolve
from ..core.devices import DeviceFamilies
from ..core.params import ConfigError, section_field


class ConfigDraft:
    def __init__(self, base: ResolvedConfig) -> None:
        self.base = self.current = base
        self.version = 0

    def replace(self, resolved: ResolvedConfig) -> None:
        self.current = resolved
        self.version += 1

    def check(self, version: int) -> None:
        if version != self.version:
            raise RuntimeError("参数草稿已被更新，请刷新后重试")


def edit_layer(payload: Mapping[str, Any], families: DeviceFamilies) -> Layer | None:
    """The page's edits (``{"values": {...}, "devices": {family: {...}}}``)."""
    if not isinstance(payload, Mapping):
        raise ValueError("请求体必须是 JSON 对象")
    unknown = sorted(set(payload) - {"values", "devices"})
    if unknown:
        raise ValueError(f"未知请求字段: {', '.join(unknown)}")
    values = payload.get("values", {})
    devices = payload.get("devices", {})
    if not isinstance(values, Mapping) or not isinstance(devices, Mapping):
        raise ValueError("values 与 devices 必须是对象")
    layer_values: dict[str, Any] = dict(values)
    for family, sections in devices.items():
        if family not in families.families:
            raise ConfigError(f"unknown device family {family!r}", path="devices")
        layer_values[section_field(family)] = sections
    if not layer_values:
        return None
    return Layer(WEBUI, layer_values, "web form", PANEL_SCOPES)
