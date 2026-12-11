"""Recording side of rewards: rewards.csv, events.csv and the panel counters."""

from __future__ import annotations

import csv
import json
from pathlib import Path

import pytest
from conftest import make_config, make_resolved
from loguru import logger

from bci_mi_paradigm.core.monitor import NullMonitor
from bci_mi_paradigm.core.params import ConfigError
from bci_mi_paradigm.paradigms.center_out.geometry import Field
from bci_mi_paradigm.paradigms.center_out.reporting import Reporter as CenterOutReporter
from bci_mi_paradigm.paradigms.web_grid.geometry import Layout
from bci_mi_paradigm.paradigms.web_grid.reporting import Reporter
from bci_mi_paradigm.paradigms.web_grid.settings import TRIAL_FIELDS
from bci_mi_paradigm.recording.recorder import SessionRecorder
from bci_mi_paradigm.reward.policy import RewardDecision
from bci_mi_paradigm.reward.sink import (
    DeliveryReport,
    DeliveryStatus,
    DryRunRewardBackend,
    EncodedReward,
    OffRewardBackend,
    RewardAudit,
    RewardCapabilities,
)
from bci_mi_paradigm.reward.system import RewardSystem


def open_recorder(cfg, tmp_path: Path) -> SessionRecorder:
    return SessionRecorder(
        cfg,
        directory=tmp_path / "data" / cfg.subject / f"ses-{cfg.session}",
        session_id=cfg.session,
        trial_fields=TRIAL_FIELDS,
    )


def make_reporter(tmp_path: Path, **config: object) -> Reporter:
    cfg = make_config(
        subject="sub-01", session="reward-test", output_dir=tmp_path / "data", **config
    )
    recorder = open_recorder(cfg, tmp_path)
    layout = Layout.create(800, 600, cfg.rows, cfg.cols)
    backend = DryRunRewardBackend()
    reporter = Reporter(
        cfg, layout, recorder=recorder, reward_backend=backend
    )
    reporter.recorder = recorder  # convenience for the assertions below
    return reporter


def test_reward_system_writes_csv_event_and_counters(tmp_path: Path) -> None:
    reporter = make_reporter(
        tmp_path, reward="test", reward_magnitude=40.0
    )
    messages: list[str] = []
    log_sink = logger.add(messages.append, format="{message}")
    try:
        reporter.reward_system.deliver(
            1.5, RewardDecision(reason="hit"), trial_index=3
        )
        reporter.reward_system.deliver(
            2.5, RewardDecision(reason="hit"), trial_index=4
        )
    finally:
        logger.remove(log_sink)
    recorder = reporter.recorder

    with recorder.rewards_path.open(encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.DictReader(handle))
    assert len(rows) == 2
    assert rows[0]["magnitude"] == "40.0"
    assert rows[0]["unit"] == "pulse_ms"
    assert rows[0]["device_id"] == "test"
    assert json.loads(rows[0]["payload"]) == {}
    assert rows[0]["wire"] == ""
    assert rows[0]["payload_schema"] == "simulated/v1"
    assert rows[0]["description"] == "Simulated reward"
    assert rows[0]["status"] == "simulated"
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
    assert detail["device_id"] == "test"
    assert detail["wire"] == ""
    assert detail["payload_schema"] == "simulated/v1"
    assert detail["description"] == "Simulated reward"
    assert detail["status"] == "simulated"
    assert detail["reward_id"] == 1

    assert reporter.reward_system.accepted == 2
    assert reporter.reward_system.dispatched == 0
    assert reporter.reward_system.state().as_dict()["simulated"] == 2
    assert reporter.reward_system.total == pytest.approx(80.0)
    assert not (recorder.dir / "reward_out.txt").exists()
    assert [message.strip() for message in messages] == [
        "Simulated reward: trial=3, magnitude=40 pulse_ms, reason=hit",
        "Simulated reward: trial=4, magnitude=40 pulse_ms, reason=hit",
    ]
    reporter.close()
    recorder.close()


def test_reporter_without_recorder_still_simulates() -> None:
    backend = DryRunRewardBackend()
    reporter = Reporter(
        make_config(reward="test"),
        Layout.create(800, 600, 4, 4),
        recorder=None,
        reward_backend=backend,
    )
    reporter.reward_system.deliver(0.5, RewardDecision(reason="hit"))
    assert reporter.reward_system.state().simulated == 1
    assert reporter.reward_system.total == pytest.approx(50.0)
    reporter.close()


def test_off_backend_records_nothing(tmp_path: Path) -> None:
    """reward=off must not claim rewards in the data."""
    cfg = make_config(
        subject="sub-01", session="off-test", output_dir=tmp_path / "data", reward="off"
    )
    recorder = open_recorder(cfg, tmp_path)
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
        device_id = "test"
        capabilities = RewardCapabilities("test", "pulse_ms", 1.0, 5000.0)
        active = True

        def validate(self, magnitude: float) -> None:
            return None

        def encode(
            self, magnitude: float, *, reward_id: int = 0
        ) -> EncodedReward:
            raise OSError("wire disconnected")

        def poll(self) -> list[DeliveryReport]:
            return []

    cfg = make_config(
        subject="sub-01", session="broken-test", output_dir=tmp_path / "data",
        reward="test",
    )
    recorder = open_recorder(cfg, tmp_path)
    reporter = Reporter(
        cfg,
        Layout.create(800, 600, 4, 4),
        recorder=recorder,
        reward_backend=BrokenBackend(),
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
    assert rows[0]["device_id"] == "test"
    assert rows[0]["status"] == "error"
    assert "wire disconnected" in rows[0]["error"]
    assert reporter.reward_system.errors == 1
    reporter.close()
    recorder.close()


def test_off_backend_ignores_magnitude() -> None:
    system = RewardSystem(
        make_config(reward="off", reward_magnitude=0.5),
        backend=OffRewardBackend(),
    )
    assert system.deliver(1.0, RewardDecision(reason="hit")) is None
    assert system.accepted == 0
    system.close()


def test_reward_system_polls_queued_delivery_reports() -> None:
    class AsyncBackend:
        device_id = "serial"
        capabilities = RewardCapabilities("serial", "pulse_ms", 1.0, 5000.0)
        active = True

        def __init__(self) -> None:
            self.reports = [
                DeliveryReport(
                    status=DeliveryStatus.DISPATCHED,
                    device_id="serial",
                    reward_id=1,
                )
            ]

        def validate(self, magnitude: float) -> None:
            return None

        def encode(
            self, magnitude: float, *, reward_id: int = 0
        ) -> EncodedReward:
            return EncodedReward(
                transport={"reward_id": reward_id},
                audit=RewardAudit(
                    payload={"amount": 1, "duration_ms": 50},
                    wire="R 1 50",
                    description="R 1 50",
                    schema="serial_pulse/v1",
                ),
            )

        def deliver(self, transport: object) -> DeliveryStatus:
            return DeliveryStatus.QUEUED

        def poll(self) -> list[DeliveryReport]:
            reports, self.reports = self.reports, []
            return reports

        def close(self) -> None:
            return None

    system = RewardSystem(
        make_config(reward="test", reward_magnitude=50.0),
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


def test_reward_system_closes_pending_rewards_when_backend_omits_report() -> None:
    class MissingReportBackend(OffRewardBackend):
        active = True

        def validate(self, magnitude: float) -> None:
            return None

        def deliver(self, transport: object) -> DeliveryStatus:
            return DeliveryStatus.QUEUED

    reports: list[DeliveryReport] = []
    system = RewardSystem(
        make_config(), backend=MissingReportBackend(), delivery_journal=reports.append
    )
    assert system.deliver(1.0, RewardDecision(reason="hit")).status == "queued"
    system.close()
    system.close()
    assert [(report.reward_id, report.status) for report in reports] == [
        (1, DeliveryStatus.ERROR)
    ]
    assert reports[0].utc.endswith("+00:00")
    assert "delivery unknown" in (reports[0].error or "")
    assert system.state().pending == 0
    assert system.state().errors == 1


@pytest.mark.parametrize("report_block", [1, 2], ids=["same-block", "next-block"])
def test_async_delivery_outcome_is_logged_under_reward_block(
    tmp_path: Path, report_block: int
) -> None:
    class AsyncBackend:
        device_id = "serial"
        capabilities = RewardCapabilities("serial", "pulse_ms", 1.0, 5000.0)
        active = True

        def __init__(self) -> None:
            self.reports: list[DeliveryReport] = []

        def validate(self, magnitude: float) -> None:
            return None

        def encode(
            self, magnitude: float, *, reward_id: int = 0
        ) -> EncodedReward:
            return EncodedReward(
                transport={"reward_id": reward_id},
                audit=RewardAudit(
                    payload={"amount": 1, "duration_ms": 50},
                    wire="R 1 50",
                    description="R 1 50",
                    schema="serial_pulse/v1",
                ),
            )

        def deliver(self, transport: object) -> DeliveryStatus:
            return DeliveryStatus.QUEUED

        def poll(self) -> list[DeliveryReport]:
            reports, self.reports = self.reports, []
            return reports

        def close(self) -> None:
            return None

    cfg = make_config(
        subject="sub-01", session="async-test", output_dir=tmp_path / "data",
        reward="test",
    )
    recorder = open_recorder(cfg, tmp_path)
    backend = AsyncBackend()
    reporter = Reporter(
        cfg,
        Layout.create(800, 600, 4, 4),
        recorder=recorder,
        reward_backend=backend,  # type: ignore[arg-type]
    )
    reporter.reward_system.deliver(1.0, RewardDecision(reason="hit"))
    recorder.block = report_block
    backend.reports = [
        DeliveryReport(
            status=DeliveryStatus.DISPATCHED,
            device_id="serial",
            reward_id=1,
            latency_ms=2.5,
            utc="2026-11-23T15:14:54.764+00:00",
        )
    ]
    reporter.reward_system.poll()
    reporter.close()
    recorder.close()

    with recorder.rewards_path.open(encoding="utf-8-sig", newline="") as handle:
        attempts = list(csv.DictReader(handle))
    assert [(row["reward_id"], row["block"], row["status"]) for row in attempts] == [
        ("1", "1", "queued")
    ]
    with recorder.reward_delivery_path.open(
        encoding="utf-8-sig", newline=""
    ) as handle:
        rows = list(csv.DictReader(handle))
    assert len(rows) == 1
    assert rows[0]["reward_id"] == "1"
    assert rows[0]["block"] == attempts[0]["block"]
    assert rows[0]["device_id"] == "serial"
    assert rows[0]["status"] == "dispatched"
    assert rows[0]["error"] == ""
    assert rows[0]["latency_ms"] == "2.500"
    assert rows[0]["utc"] == "2026-11-23T15:14:54.764+00:00"
    assert "monotonic_s" not in rows[0]


def test_delivery_without_reward_attempt_leaves_block_empty(tmp_path: Path) -> None:
    recorder = open_recorder(make_config(), tmp_path)
    recorder.block = 2
    try:
        recorder.reward_delivery(
            device_id="serial",
            reward_id=7,
            status="dispatched",
            error=None,
            latency_ms=2.5,
            utc="2026-11-23T15:14:54.764+00:00",
        )
    finally:
        recorder.close()

    with recorder.reward_delivery_path.open(encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.DictReader(handle))
    assert [(row["reward_id"], row["status"], row["block"]) for row in rows] == [
        ("7", "dispatched", "")
    ]


# ---------------------------------------------------------------- resolution
def test_reward_selection_is_checked_by_the_resolver() -> None:
    assert make_config(reward="test").reward == "test"
    assert make_config().reward == "serial"
    for name in ("magic", " "):
        with pytest.raises(ConfigError, match="unknown reward device") as caught:
            make_config(reward=name)
        assert caught.value.path == "reward"


def test_active_device_bounds_an_explicit_magnitude() -> None:
    assert make_config(reward="test", reward_magnitude=5001).reward_magnitude == 5001.0
    for magnitude in (0, 65536):
        with pytest.raises(ConfigError, match=r"outside \[1, 65535\] for reward device 'test'"):
            make_config(reward="test", reward_magnitude=magnitude)
    with pytest.raises(ConfigError, match="reward_magnitude"):
        make_config(reward="test", reward_magnitude=True)


def test_off_keeps_an_explicit_magnitude() -> None:
    resolved = make_resolved(reward="off", reward_magnitude=50)
    assert resolved.config.reward_magnitude == 50.0
    assert resolved.source("reward_magnitude").kind == "cli"
    assert resolved.config.device("reward") == {}
    # Without an explicit value the device default applies.
    implicit = make_resolved(reward="off")
    assert implicit.config.reward_magnitude == 0.0
    assert implicit.source("reward_magnitude").kind == "device_default"
    with pytest.raises(ConfigError, match="reward_magnitude"):
        make_config(reward="off", reward_magnitude=float("nan"))


def test_selected_serial_params_are_filled_and_checked() -> None:
    resolved = make_resolved(reward="serial", reward_devices={"serial": {"port": "COM4"}})
    assert dict(resolved.config.device("reward")) == {"port": "COM4", "baud": 115200, "pin": 13}
    assert resolved.source("reward_devices.serial.port").kind == "cli"
    assert resolved.source("reward_devices.serial.baud").kind == "device_default"
    with pytest.raises(ConfigError) as caught:
        make_config(reward_devices={"serial": {"pin": 159}})
    assert caught.value.path == "reward_devices.serial.pin"
    with pytest.raises(ConfigError, match="must not be empty") as caught:
        make_config(reward_devices={"serial": {"port": ""}})
    assert caught.value.path == "reward_devices.serial.port"


class _QueuedBackend:
    """Serial-like backend: ``deliver`` queues, reports arrive on ``poll``."""

    device_id = "serial"
    capabilities = RewardCapabilities("serial", "pulse_ms", 1.0, 5000.0)
    active = True

    def __init__(self) -> None:
        self.reports: list[DeliveryReport] = []

    def validate(self, magnitude: float) -> None:
        return None

    def encode(self, magnitude: float, *, reward_id: int = 0) -> EncodedReward:
        return EncodedReward(
            transport={"reward_id": reward_id},
            audit=RewardAudit(
                payload={"amount": 1, "duration_ms": 50},
                wire="R 1 50",
                description="R 1 50",
                schema="serial_pulse/v1",
            ),
        )

    def deliver(self, transport: object) -> DeliveryStatus:
        return DeliveryStatus.QUEUED

    def poll(self) -> list[DeliveryReport]:
        reports, self.reports = self.reports, []
        return reports

    def close(self) -> None:
        return None


class _RecordingMonitor(NullMonitor):
    def __init__(self) -> None:
        self.fields: dict[str, object] = {}

    def update(self, **fields: object) -> None:
        self.fields.update(fields)


def _grid_reporter(cfg, monitor, backend):
    return Reporter(
        cfg, Layout.create(800, 600, 4, 4), monitor=monitor, reward_backend=backend
    )


def _center_out_reporter(cfg, monitor, backend):
    field = Field.create(
        1280,
        800,
        cfg.target_count,
        ring_radius=cfg.ring_radius,
        target_radius=cfg.target_radius,
        start_radius=cfg.start_radius,
    )
    return CenterOutReporter(cfg, field, monitor=monitor, reward_backend=backend)


@pytest.mark.parametrize(
    ("paradigm", "build"),
    [("web_grid", _grid_reporter), ("center_out", _center_out_reporter)],
    ids=["web_grid", "center_out"],
)
@pytest.mark.parametrize(
    ("status", "counter"),
    [
        (DeliveryStatus.DISPATCHED, "reward_dispatched"),
        (DeliveryStatus.ERROR, "reward_errors"),
        (DeliveryStatus.DROPPED, "reward_dropped"),
    ],
)
def test_poll_rewards_publishes_async_outcomes_without_a_new_trial(
    paradigm, build, status, counter
) -> None:
    cfg = make_config(paradigm, reward="test", reward_magnitude=50.0)
    monitor = _RecordingMonitor()
    backend = _QueuedBackend()
    reporter = build(cfg, monitor, backend)
    try:
        reporter.reward_system.deliver(1.0, RewardDecision(reason="hit"))
        assert monitor.fields["reward_count"] == 1
        assert monitor.fields[counter] == 0

        reporter.poll_rewards()  # nothing reported yet: counters unchanged
        assert monitor.fields[counter] == 0

        backend.reports = [
            DeliveryReport(status=status, device_id="serial", reward_id=1)
        ]
        reporter.poll_rewards()
        assert monitor.fields["reward_count"] == 1
        assert monitor.fields[counter] == 1
        assert reporter.reward_system.state().pending == 0
    finally:
        reporter.close()
