"""Device families of this application run.

The core cannot import the input-source registry or the reward catalog (they
sit above it in the layering), so the application layer combines them into one
:class:`~bci_mi_paradigm.core.devices.DeviceFamilies` and hands it to the
resolver, the command line and the web panel.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from ..core.config_resolve import Layer, ResolvedConfig, resolve
from ..core.devices import DeviceFamilies
from ..core.paradigm import Paradigm
from ..paradigms import get_paradigm
from ..reward.sink import RewardCatalog, get_reward_catalog
from ..velocity_inputs import input_family


def build_device_families(reward_catalog: RewardCatalog | None = None) -> DeviceFamilies:
    catalog = reward_catalog or get_reward_catalog()
    return DeviceFamilies({"input": input_family(), "reward": catalog.family()})


def resolve_defaults(
    paradigm: Paradigm | str | None = None,
    overrides: Mapping[str, Any] | None = None,
    *,
    families: DeviceFamilies | None = None,
    layers: Sequence[Layer] = (),
) -> ResolvedConfig:
    """A fully resolved configuration from the declared defaults.

    ``overrides`` is applied as a command-line layer; this is the convenient
    way for tests and scripts to obtain a configuration that components accept.
    """
    if paradigm is None or isinstance(paradigm, str):
        paradigm = get_paradigm(paradigm)
    families = families or build_device_families()
    stack = list(layers)
    if overrides:
        stack.append(Layer("cli", dict(overrides), "overrides"))
    return resolve(paradigm, families, stack)
