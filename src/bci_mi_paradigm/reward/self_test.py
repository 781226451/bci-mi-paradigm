"""Send a single test pulse using a temporary reward backend."""

import time
from typing import Any

from loguru import logger

from ..core.config import BaseConfig
from ..core.params import plain
from .sink import DeliveryStatus, RewardCatalog
from .system import log_simulated_reward


def test_reward(config: BaseConfig, catalog: RewardCatalog) -> dict[str, Any]:
    if not catalog.schemas[config.reward].active:
        return {"ok": True, "backend": config.reward, "detail": "奖励已关闭，未发送"}
    backend = catalog.create(config)

    magnitude = float(config.reward_magnitude)
    latency_ms: float | None = None
    utc = ""
    try:
        command = backend.encode(magnitude)
        status = backend.deliver(command.transport)
        if backend.capabilities.async_delivery:
            deadline = time.monotonic() + 1.0
            while time.monotonic() < deadline:
                reports = backend.poll()
                if reports:
                    status = reports[-1].status
                    latency_ms = reports[-1].latency_ms
                    utc = reports[-1].utc
                    break
                time.sleep(0.01)
    finally:
        backend.close()
    if backend.capabilities.async_delivery:
        for report in backend.poll():
            status = report.status
            latency_ms = report.latency_ms
            utc = report.utc
    if status == DeliveryStatus.SIMULATED:
        log_simulated_reward(
            magnitude=magnitude, unit=backend.capabilities.unit, reason="self_test"
        )
    else:
        logger.info(
            "reward self-test: {} via {} ({} {}, {})",
            command.audit.description,
            backend.device_id,
            magnitude,
            backend.capabilities.unit,
            status.value,
        )
    return {
        "ok": True,
        "backend": backend.device_id,
        "params": plain(config.device("reward")),
        "command": command.audit.wire,
        "description": command.audit.description,
        "magnitude": magnitude,
        "unit": backend.capabilities.unit,
        "status": status.value,
        "latency_ms": latency_ms,
        "utc": utc,
    }
