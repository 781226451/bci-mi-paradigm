"""Recording side of rewards: rewards.csv, events.csv and the panel counters."""

from __future__ import annotations

import csv
import json
from pathlib import Path

import pytest

from bci_mi_paradigm.app.cli_args import build_parser, load_config
from bci_mi_paradigm.panel import form_schema
from bci_mi_paradigm.paradigms.web_grid.config import WebGridConfig
from bci_mi_paradigm.paradigms.web_grid.geometry import Layout
from bci_mi_paradigm.paradigms.web_grid.reporting import Reporter
from bci_mi_paradigm.paradigms.web_grid.settings import TRIAL_FIELDS
from bci_mi_paradigm.recording.recorder import SessionRecorder
from bci_mi_paradigm.reward.policy import RewardDecision
from bci_mi_paradigm.reward.sink import (
    DeliveryReport,
    DeliveryStatus,
    DryRunRewardBackend,
    OffRewardBackend,
    RewardCommand,
)
from bci_mi_paradigm.reward.system import RewardSystem


def make_reporter(tmp_path: Path, **config: object) -> Reporter:
    cfg = WebGridConfig(
        subject="sub-01", session="reward-test", output_dir=tmp_path / "data", **config
    )
    recorder = SessionRecorder(cfg, trial_fields=TRIAL_FIELDS)
    layout = Layout.create(800, 600, cfg.rows, cfg.cols)
    backend = DryRunRewardBackend(recorder.dir, amount=cfg.reward_amount)
    reporter = Reporter(
        cfg, layout, recorder=recorder, reward_backend=backend
    )
    reporter.recorder = recorder  # convenience for the assertions below
    return reporter


def test_reward_system_writes_csv_event_and_counters(tmp_path: Path) -> None:
    reporter = make_reporter(
        tmp_path, reward="test", reward_amount=2, reward_magnitude=40.0
    )
    reporter.reward_system.deliver(
        1.5, RewardDecision(reason="hit"), trial_index=3
    )
    reporter.reward_system.deliver(
        2.5, RewardDecision(reason="hit"), trial_index=4
    )
    recorder = reporter.recorder

    with recorder.rewards_path.open(encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.DictReader(handle))
    assert len(rows) == 2
    assert rows[0]["magnitude"] == "40.0"
    assert rows[0]["unit"] == "pulse_ms"
    assert rows[0]["amount"] == "2"
    assert rows[0]["duration_ms"] == "40"
    assert rows[0]["backend"] == "test"
    assert rows[0]["command"] == "R 2 40"
    assert rows[0]["status"] == "dispatched"
    assert rows[0]["error"] == ""
    assert rows[0]["reason"] == "hit"
    assert rows[0]["trial_index"] == "3"
    assert rows[0]["reward_id"] == "1"
    assert rows[0]["block"] == "1"

    with recorder.events_path.open(encoding="utf-8-sig", newline="") as handle:
        events = list(csv.DictReader(handle))
    rewards = [e for e in events if e["event"] == "reward"]
    assert len(rewards) == 2
    detail = json.loads(rewards[0]["detail"])
    assert detail["magnitude"] == 40.0
    assert detail["command"] == "R 2 40"
    assert detail["status"] == "dispatched"
    assert detail["reward_id"] == 1

    assert reporter.reward_system.accepted == 2
    assert reporter.reward_system.dispatched == 2
    assert reporter.reward_system.total == pytest.approx(80.0)
    # The dry-run backend also wrote the wire bytes.
    assert (recorder.dir / "reward_out.txt").read_text(encoding="utf-8").count(
        "R 2 40"
    ) == 2
    reporter.close()
    recorder.close()


def test_reporter_without_recorder_still_delivers(tmp_path: Path) -> None:
    backend = DryRunRewardBackend(tmp_path, amount=1)
    reporter = Reporter(
        WebGridConfig(reward="test"),
        Layout.create(800, 600, 4, 4),
        recorder=None,
        reward_backend=backend,
    )
    reporter.reward_system.deliver(0.5, RewardDecision(reason="hit"))
    assert backend.sent == 1
    assert reporter.reward_system.total == pytest.approx(50.0)
    reporter.close()


def test_off_backend_records_nothing(tmp_path: Path) -> None:
    """reward=off must not claim rewards in the data."""
    cfg = WebGridConfig(
        subject="sub-01", session="off-test", output_dir=tmp_path / "data", reward="off"
    )
    recorder = SessionRecorder(cfg, trial_fields=TRIAL_FIELDS)
    reporter = Reporter(cfg, Layout.create(800, 600, 4, 4), recorder=recorder)
    assert reporter.reward_system.deliver(
        1.0, RewardDecision(reason="hit")
    ) is None
    with recorder.rewards_path.open(encoding="utf-8-sig", newline="") as handle:
        assert list(csv.DictReader(handle)) == []
    assert reporter.reward_system.accepted == 0
    reporter.close()
    recorder.close()


def test_failed_delivery_is_recorded_as_error(tmp_path: Path) -> None:
    class BrokenBackend(OffRewardBackend):
        name = "test"
        active = True
        records = True

        def validate(self, magnitude: float) -> None:
            return None

        def encode(
            self, magnitude: float, *, reward_id: int = 0
        ) -> RewardCommand:
            raise OSError("wire disconnected")

        def poll(self) -> list[DeliveryReport]:
            return []

    cfg = WebGridConfig(
        subject="sub-01", session="broken-test", output_dir=tmp_path / "data",
        reward="test",
    )
    recorder = SessionRecorder(cfg, trial_fields=TRIAL_FIELDS)
    reporter = Reporter(
        cfg,
        Layout.create(800, 600, 4, 4),
        recorder=recorder,
        reward_backend=BrokenBackend(),
        own_reward_backend=False,
    )
    record = reporter.reward_system.deliver(
        1.0, RewardDecision(reason="hit"), trial_index=7
    )
    assert record is not None
    assert record.status == "error"
    assert "wire disconnected" in (record.error or "")
    with recorder.rewards_path.open(encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.DictReader(handle))
    assert len(rows) == 1
    assert rows[0]["backend"] == "test"
    assert rows[0]["status"] == "error"
    assert "wire disconnected" in rows[0]["error"]
    assert reporter.reward_system.errors == 1
    reporter.close()
    recorder.close()


def test_shared_backend_is_not_closed_by_the_session(tmp_path: Path) -> None:
    """A backend connected from the panel survives the session that used it."""

    class Device:
        name = "serial"
        unit = "pulse_ms"
        min_magnitude = 1.0
        max_magnitude = 5000.0
        active = True
        records = True

        def __init__(self) -> None:
            self.closed = False
            self.delivered = 0

        def validate(self, magnitude: float) -> None:
            return None

        def encode(
            self, magnitude: float, *, reward_id: int = 0
        ) -> RewardCommand:
            return RewardCommand(
                f"R 1 {int(magnitude)}", 1, int(magnitude), reward_id
            )

        def deliver(self, command: RewardCommand) -> DeliveryStatus:
            self.delivered += 1
            return DeliveryStatus.DISPATCHED

        def poll(self) -> list[DeliveryReport]:
            return []

        def close(self) -> None:
            self.closed = True

    device = Device()
    reporter = Reporter(
        WebGridConfig(reward="test", reward_magnitude=50.0),
        Layout.create(800, 600, 4, 4),
        recorder=None,
        reward_backend=device,  # type: ignore[arg-type]
        own_reward_backend=False,
    )
    reporter.reward_system.deliver(1.0, RewardDecision(reason="hit"))
    reporter.close()
    assert device.delivered == 1
    assert device.closed is False


def test_reward_system_polls_queued_delivery_reports() -> None:
    class AsyncBackend:
        name = "serial"
        unit = "pulse_ms"
        min_magnitude = 1.0
        max_magnitude = 5000.0
        active = True
        records = True

        def __init__(self) -> None:
            self.reports = [
                DeliveryReport(
                    status=DeliveryStatus.DISPATCHED, reward_id=1
                )
            ]

        def validate(self, magnitude: float) -> None:
            return None

        def encode(
            self, magnitude: float, *, reward_id: int = 0
        ) -> RewardCommand:
            return RewardCommand("R 1 50", 1, 50, reward_id)

        def deliver(self, command: RewardCommand) -> DeliveryStatus:
            return DeliveryStatus.QUEUED

        def poll(self) -> list[DeliveryReport]:
            reports, self.reports = self.reports, []
            return reports

        def close(self) -> None:
            return None

    system = RewardSystem(
        WebGridConfig(reward="test", reward_magnitude=50.0),
        backend=AsyncBackend(),  # type: ignore[arg-type]
    )
    system.deliver(1.0, RewardDecision(reason="hit"))
    assert system.accepted == 1
    assert system.dispatched == 0
    assert system.state().pending == 1
    system.poll()
    assert system.dispatched == 1
    assert system.dispatched_total == pytest.approx(50.0)
    assert system.state().pending == 0


def test_async_delivery_outcome_is_logged(tmp_path: Path) -> None:
    class AsyncBackend:
        name = "serial"
        unit = "pulse_ms"
        min_magnitude = 1.0
        max_magnitude = 5000.0
        active = True
        records = True

        def __init__(self) -> None:
            self.reports: list[DeliveryReport] = []

        def validate(self, magnitude: float) -> None:
            return None

        def encode(
            self, magnitude: float, *, reward_id: int = 0
        ) -> RewardCommand:
            return RewardCommand("R 1 50", 1, 50, reward_id)

        def deliver(self, command: RewardCommand) -> DeliveryStatus:
            return DeliveryStatus.QUEUED

        def poll(self) -> list[DeliveryReport]:
            reports, self.reports = self.reports, []
            return reports

        def close(self) -> None:
            return None

    cfg = WebGridConfig(
        subject="sub-01", session="async-test", output_dir=tmp_path / "data",
        reward="test",
    )
    recorder = SessionRecorder(cfg, trial_fields=TRIAL_FIELDS)
    backend = AsyncBackend()
    reporter = Reporter(
        cfg,
        Layout.create(800, 600, 4, 4),
        recorder=recorder,
        reward_backend=backend,  # type: ignore[arg-type]
        own_reward_backend=False,
    )
    reporter.reward_system.deliver(1.0, RewardDecision(reason="hit"))
    backend.reports = [
        DeliveryReport(
            status=DeliveryStatus.DISPATCHED,
            reward_id=1,
            latency_ms=2.5,
            utc="2026-11-23T15:14:54.764+00:00",
        )
    ]
    reporter.reward_system.poll()
    with recorder.reward_delivery_path.open(
        encoding="utf-8-sig", newline=""
    ) as handle:
        rows = list(csv.DictReader(handle))
    assert rows[0]["reward_id"] == "1"
    assert rows[0]["status"] == "dispatched"
    assert rows[0]["error"] == ""
    assert rows[0]["latency_ms"] == "2.500"
    assert rows[0]["utc"] == "2026-11-23T15:14:54.764+00:00"
    assert "monotonic_s" not in rows[0]
    reporter.close()
    recorder.close()


def test_reward_system_rejects_a_unit_the_backend_does_not_support() -> None:
    class VolumeBackend(DryRunRewardBackend):
        unit = "volume_ul"

    with pytest.raises(ValueError, match="reward_unit"):
        RewardSystem(
            WebGridConfig(reward="test", reward_unit="pulse_ms"),
            backend=VolumeBackend(None),
        )


# ---------------------------------------------------------------- wiring
def test_reward_config_validation() -> None:
    WebGridConfig(reward="test").validate()
    with pytest.raises(ValueError, match="reward must be"):
        WebGridConfig(reward="magic").validate()
    with pytest.raises(ValueError, match="reward_amount"):
        WebGridConfig(reward="test", reward_amount=999).validate()
    with pytest.raises(ValueError, match="reward_magnitude"):
        WebGridConfig(reward="test", reward_magnitude=0).validate()
    with pytest.raises(ValueError, match="reward_magnitude"):
        WebGridConfig(reward="test", reward_magnitude=0.5).validate()
    with pytest.raises(ValueError, match="reward_magnitude"):
        WebGridConfig(reward="test", reward_magnitude=5001).validate()
    with pytest.raises(ValueError, match="reward_unit"):
        WebGridConfig(reward="test", reward_unit="volts").validate()
    with pytest.raises(ValueError, match="reward_port"):
        WebGridConfig(reward="serial", reward_port="  ").validate()


def test_cli_and_form_expose_reward_options() -> None:
    parser = build_parser()
    config = load_config(
        parser.parse_args(
            [
                "--reward",
                "test",
                "--reward-magnitude",
                "80",
                "--reward-unit",
                "pulse_ms",
            ]
        )
    )
    assert (config.reward, config.reward_magnitude, config.reward_unit) == (
        "test",
        80.0,
        "pulse_ms",
    )
    assert load_config(parser.parse_args([])).reward == "serial"
    names = {field["name"] for field in form_schema()}
    # The panel exposes the backend choice, schedule and physical magnitude;
    # port, baud rate and firmware amount belong to the device file/dialog.
    assert {
        "reward",
        "reward_policy",
        "reward_ratio",
        "reward_magnitude",
        "reward_unit",
    } <= names
    assert {"reward_port", "reward_baud", "reward_amount"}.isdisjoint(names)
