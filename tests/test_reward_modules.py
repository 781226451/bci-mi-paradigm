"""The reward roles stay independent; the system is the only composer."""

from __future__ import annotations

import subprocess
import sys

import pytest


def _modules_after(import_stmt: str) -> set[str]:
    code = (
        "import sys\n"
        f"{import_stmt}\n"
        "print('\\n'.join(sorted(sys.modules)))\n"
    )
    out = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert out.returncode == 0, out.stderr
    return set(out.stdout.split())


def test_policy_module_does_not_pull_in_the_backend() -> None:
    loaded = _modules_after("import bci_mi_paradigm.reward.policy")
    assert "bci_mi_paradigm.reward.policy" in loaded
    assert "bci_mi_paradigm.reward.sink" not in loaded


def test_backend_module_does_not_pull_in_the_policy() -> None:
    loaded = _modules_after("import bci_mi_paradigm.reward.sink")
    assert "bci_mi_paradigm.reward.sink" in loaded
    assert "bci_mi_paradigm.reward.policy" not in loaded


def test_package_import_loads_no_role_eagerly() -> None:
    loaded = _modules_after("import bci_mi_paradigm.reward")
    assert "bci_mi_paradigm.reward.policy" not in loaded
    assert "bci_mi_paradigm.reward.sink" not in loaded
    assert "bci_mi_paradigm.reward.system" not in loaded


@pytest.mark.parametrize(
    ("module", "names"),
    [
        ("bci_mi_paradigm.reward.policy", ("RewardDecision", "build_reward_policy")),
        ("bci_mi_paradigm.reward.sink", ("RewardBackend", "build_reward_backend")),
        ("bci_mi_paradigm.reward.system", ("RewardRecord", "RewardSystem")),
    ],
)
def test_public_api_of_each_module(module: str, names: tuple[str, ...]) -> None:
    loaded = _modules_after(f"from {module} import {', '.join(names)}")
    assert module in loaded
