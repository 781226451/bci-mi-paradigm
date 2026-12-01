"""Panel state: the run queue, the live snapshot and the per-run view.

The HTTP server (see :mod:`.server`) only reads and writes this object; the
render loop talks to it through :class:`SessionView`.  Everything is guarded
by one condition variable, so the render loop never blocks on the network.
"""

from __future__ import annotations

import json
import socket
import threading
import time
import webbrowser
from collections import deque
from collections.abc import Callable, Mapping
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

from loguru import logger

from ..core.config import BaseConfig, parse_config_int
from ..core.paradigm import Paradigm
from ..core.reward_config import (
    SERIAL_CONFIG_FIELDS,
    device_config_defaults,
    resolve_reward_config,
    reward_device_configs,
    reward_device_schemas,
    reward_form_schemas,
    reward_selection_defaults,
    validate_device_config,
)
from ..core.settings import (
    DEFAULT_SOURCE,
    SCOPE_BOOTSTRAP,
    SOURCE_WEBUI,
)
from ..paradigms import get_paradigm
from ..reward.sink import DeliveryStatus, RewardCatalog, get_reward_catalog, serial_ports, use_reward_catalog
from ..reward.system import log_simulated_reward
from .lsl_state import LslStatePublisher
from .schema import coerce_params, fields_by_name, form_groups, form_schema
from .server import _make_handler, _Server

# Experiment fields shared by the device dialog and the reward self-test.
_REWARD_CONFIG_KEYS = (
    "reward",
    "reward_magnitude",
    "reward_unit",
)

# Addresses that make the server listen on every interface / only on loopback.
_WILDCARD_HOSTS = frozenset({"", "0.0.0.0", "::", "[::]"})
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1", "[::1]"})


def is_wildcard(host: str) -> bool:
    """True when ``host`` binds every interface, i.e. other computers can connect."""
    return host.strip().lower() in _WILDCARD_HOSTS


def lan_ipv4_addresses() -> list[str]:
    """IPv4 addresses of this computer that another computer can reach.

    The default-route address comes first.  A machine with Hyper-V, WSL or
    VPN adapters resolves its own host name to several addresses, and the
    virtual-switch ones cannot be reached from the lab network.  Loopback and
    link-local (169.254/16) addresses are dropped: they never help a remote
    browser.
    """
    found: list[str] = []

    def add(address: str) -> None:
        if address not in found and not address.startswith(("127.", "169.254.")):
            found.append(address)

    # A connected UDP socket reports the address of the default route without
    # sending a single packet (192.0.2.0/24 is TEST-NET-1, never routed).
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.connect(("192.0.2.1", 9))
            add(probe.getsockname()[0])
    except OSError:
        pass
    try:
        infos = socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)
    except OSError:
        infos = []
    for info in infos:
        add(str(info[4][0]))
    return found


class Station:
    """Control panel server plus the shared state it publishes."""

    PUSH_INTERVAL = 0.1  # max ~10 SSE messages per second per browser
    KEEPALIVE = 15.0

    def __init__(
        self,
        host: str = "127.0.0.1",
        port: int = 8765,
        *,
        base_config: BaseConfig | None = None,
        base_sources: Mapping[str, str] | None = None,
        base_config_files: Mapping[str, str] | None = None,
        paradigm: Paradigm | None = None,
        reward_catalog: RewardCatalog | None = None,
        control: bool = True,
        open_browser: bool = False,
    ) -> None:
        self.paradigm = paradigm or get_paradigm()
        self.reward_catalog = reward_catalog or get_reward_catalog()
        self._fields = fields_by_name(self.paradigm, reward_schemas=self.reward_catalog.schemas)
        self._groups = form_groups(self.paradigm)
        self.base_config = base_config or self.paradigm.config_class()
        if not isinstance(self.base_config, self.paradigm.config_class):
            raise TypeError(
                f"{type(self.base_config).__name__} is not the config class of "
                f"paradigm {self.paradigm.name!r} "
                f"({self.paradigm.config_class.__name__})"
            )
        source_fields = (*self.paradigm.field_scopes, *SERIAL_CONFIG_FIELDS)
        self.base_sources = {
            name: (base_sources or {}).get(name, DEFAULT_SOURCE)
            for name in source_fields
        }
        self.base_config_files = {
            name: str(path)
            for name, path in (base_config_files or {}).items()
            if name in source_fields
        }
        self.control = control
        self._cond = threading.Condition()
        self._version = 0
        self._closed = False
        self._status = "idle"  # idle | running | stopping
        self._session: dict[str, Any] = {}
        self._trials: list[dict[str, Any]] = []
        self._blocks: list[dict[str, Any]] = []
        self._logs: deque[tuple[int, str]] = deque(maxlen=400)
        self._log_seq = 0
        self._pending: list[
            tuple[BaseConfig, str, dict[str, str], dict[str, str]]
        ] = []
        self._stop = threading.Event()
        self._current: dict[str, Any] | None = None
        self._runs: list[dict[str, Any]] = []
        self._run_counter = 0
        self._sink_id: int | None = None
        self._last_params: dict[str, Any] = {}
        self._last_reward_device_config: dict[str, Any] | None = None
        self._last_sources: dict[str, str] = {}
        self._last_config_files: dict[str, str] | None = None
        self._lsl_publisher: LslStatePublisher | None = None
        self._lsl_armed = False
        self._lsl_name = self.base_config.lsl_state_stream
        self._lsl_rate = self.base_config.lsl_state_rate
        self._lsl_sent = 0
        self._lsl_error: str | None = None
        self._lsl_counts = {"hits": 0, "timeouts": 0, "misclicks": 0}
        configured_devices = {"serial": {}, self.base_config.reward: {}}
        configured_devices.update(reward_device_configs(self.base_config, self.reward_catalog.schemas))
        self._base_reward_device_configs = {
            kind: {**device_config_defaults(kind, self.reward_catalog.schemas), **values}
            for kind, values in configured_devices.items()
        }
        self._reward_port, self._reward_baud = self._startup_reward_serial()
        self._reward_error: str | None = None

        self._server = _Server((host, port), _make_handler(self))
        self.host = host
        self.port = int(self._server.server_address[1])
        self._wildcard = is_wildcard(host)
        self._loopback = host.strip().lower() in _LOOPBACK_HOSTS
        self._thread = threading.Thread(
            target=self._server.serve_forever, name="bcimi-station", daemon=True
        )
        self._thread.start()
        if open_browser:
            webbrowser.open(self.url)

    # ------------------------------------------------------------------
    @property
    def url(self) -> str:
        """The URL to use *on this computer* (loopback when bound to all interfaces)."""
        host = "127.0.0.1" if self._wildcard else self.host.strip()
        if ":" in host and not host.startswith("["):  # bare IPv6 literal
            host = f"[{host}]"
        return f"http://{host}:{self.port}/"

    @property
    def lan_urls(self) -> list[str]:
        """URLs a browser on another computer can use.

        Empty when the panel only listens on loopback; the default-route
        address comes first.
        """
        if not self._wildcard:
            return []
        return [f"http://{address}:{self.port}/" for address in lan_ipv4_addresses()]

    @property
    def is_wildcard(self) -> bool:
        return self._wildcard

    @property
    def is_loopback(self) -> bool:
        return self._loopback

    def attach_logs(self, level: str = "INFO") -> None:
        """Mirror loguru output into the page's log panel."""
        if self._sink_id is None:
            self._sink_id = logger.add(
                lambda message: self.log(str(message).rstrip("\n")),
                level=level,
                format="{time:HH:mm:ss} | {level: <7} | {message}",
                colorize=False,
            )

    def log(self, line: str) -> None:
        with self._cond:
            self._log_seq += 1
            self._logs.append((self._log_seq, line))
            self._bump()

    # --- control (called from HTTP threads) -------------------------------
    def request_start(
        self,
        config: BaseConfig,
        source: str = "web",
        *,
        sources: Mapping[str, str] | None = None,
        config_files: Mapping[str, str] | None = None,
    ) -> None:
        with self._cond:
            if self._status != "idle":
                raise RuntimeError("已有实验在运行，请先中止或等待结束")
            merged_sources = dict(self.base_sources)
            if sources is not None:
                merged_sources.update(sources)
            files = (
                dict(config_files)
                if config_files is not None
                else dict(self.base_config_files)
            )
            self._pending.append((config, source, merged_sources, files))
            self._cond.notify_all()

    def request_stop(self) -> bool:
        with self._cond:
            if self._status != "running":
                return False
            self._status = "stopping"
            self._stop.set()
            self._bump()
        logger.warning("stop requested from the web panel")
        return True

    def run_config(self) -> dict[str, Any]:
        """Form defaults: base config, last used values, schema, extra info."""
        base_reward_device_config = self._base_reward_device_configs[self.base_config.reward]
        with self._cond:
            values = self._last_params or self._base_values()
            sources = self._last_sources or self.base_sources
            files = (
                self._last_config_files
                if self._last_config_files is not None
                else self.base_config_files
            )
            busy = self._status != "idle"
            reward_device_config = self._last_reward_device_config
            if reward_device_config is None:
                reward_device_config = base_reward_device_config
        visible = tuple(self._fields)
        return {
            "schema": form_schema(self.paradigm, reward_schemas=self.reward_catalog.schemas),
            "groups": list(self._groups),
            "paradigm": {
                "name": self.paradigm.name,
                "title": self.paradigm.title,
                "description": self.paradigm.description,
            },
            "values": values,
            "sources": {
                name: sources.get(name, DEFAULT_SOURCE) for name in visible
            },
            "source_files": {name: files.get(name) for name in visible},
            "base_values": self._base_values(),
            "base_sources": {
                name: self.base_sources.get(name, DEFAULT_SOURCE)
                for name in visible
            },
            "base_source_files": {
                name: self.base_config_files.get(name) for name in visible
            },
            "scopes": {
                name: self.paradigm.field_scopes[name] for name in visible
            },
            "editable": {
                name: self.paradigm.field_scopes[name] != SCOPE_BOOTSTRAP
                for name in visible
            },
            "busy": busy,
            "control": self.control,
            "base_config": self.base_config.to_dict(),
            "reward_device_config": reward_device_config,
            "base_reward_device_config": base_reward_device_config,
            "base_reward_device_configs": self._base_reward_device_configs,
            "reward_devices": reward_device_schemas(self.reward_catalog.schemas),
            "reward_forms": reward_form_schemas(self.reward_catalog.schemas),
            "options": {"reward_port": serial_ports()},
        }

    def _base_values(self) -> dict[str, Any]:
        data = self.base_config.to_dict()
        data["output_dir"] = str(self.base_config.output_dir)
        return {name: data[name] for name in self._fields}

    def _require_control(self) -> None:
        if not self.control:
            raise RuntimeError("此页面为只读监控")

    # --- reward hardware --------------------------------------------------
    # Each session opens and closes its own backend.
    def _startup_reward_serial(self) -> tuple[str, int]:
        device = self._base_reward_device_configs["serial"]
        port = device["reward_port"]
        try:
            baud = parse_config_int(device["reward_baud"], "reward_baud")
        except ValueError:
            baud = 0  # An invalid standby value must not prevent dry-run startup.
        return port.strip() if isinstance(port, str) else "", baud

    def reward_status(self) -> dict[str, Any]:
        with self._cond:
            port, baud = self._reward_port, self._reward_baud
            if self._current is not None:
                config = self._current["config"]
                if config.reward == "serial":
                    device = {
                        **device_config_defaults("serial", self.reward_catalog.schemas),
                        **config.reward_device_config.get("serial", {}),
                    }
                    port, baud = str(device["reward_port"]), int(device["reward_baud"])
            return {
                "session_owned": True,
                "port": port,
                "baud": baud,
                "error": self._reward_error,
                "ports": serial_ports(),
            }

    def connect_reward(
        self, port: str | None = None, baud: int | None = None
    ) -> dict[str, Any]:
        """Store the serial configuration used when a session opens the port.

        The port is not kept open here: a session owns the backend and closes it
        when the run ends.
        """
        self._require_control()
        with self._cond:
            try:
                device = validate_device_config(
                    "serial",
                    {
                        "reward_port": self._reward_port if port is None else port,
                        "reward_baud": self._reward_baud if baud is None else baud,
                    },
                    self.reward_catalog.schemas,
                )
            except ValueError as exc:
                raise ValueError(f"串口或波特率无效: {exc}") from exc
            port, baud = device["reward_port"], device["reward_baud"]
            self._reward_port = port
            self._reward_baud = baud
            self._reward_error = None
            self._bump()
        logger.info("reward serial configured: {} @ {} baud (opened per session)", port, baud)
        return self.reward_status()

    def disconnect_reward(self) -> dict[str, Any]:
        """Reset the panel's serial configuration to the startup values."""
        self._require_control()
        with self._cond:
            self._reward_port, self._reward_baud = self._startup_reward_serial()
            self._reward_error = None
            self._bump()
        return self.reward_status()

    def _reward_mode_defaults(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        kind = payload.get("reward")
        base_kind = self.base_config.reward
        if (
            not isinstance(kind, str)
            or kind == base_kind
            or kind not in self.reward_catalog.schemas
            or {kind, base_kind} == {"serial", "test"}
        ):
            return {}
        defaults = reward_selection_defaults(kind, self.reward_catalog.schemas)
        return {name: value for name, value in defaults.items() if name not in payload}

    def _reward_device_inputs(self, kind: str, overrides: Any) -> dict[str, Any]:
        if overrides is not None and not isinstance(overrides, dict):
            raise ValueError("reward_device_config must be an object")
        return {**self._base_reward_device_configs.get(kind, {}), **(overrides or {})}

    def validate_reward_device_settings(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Validate a device dialog without opening hardware or changing the session."""
        self._require_control()
        if not isinstance(payload.get("reward"), str):
            raise ValueError("reward must be a string")
        config = self._resolve_reward_payload(payload)
        return config.reward_device_config.get(config.reward, {})

    def _resolve_reward_device(self, config: BaseConfig, overrides: Any) -> BaseConfig:
        supplied = self._reward_device_inputs(config.reward, overrides)
        config, device = resolve_reward_config(
            replace(config, reward_device_config={config.reward: supplied}),
            schemas=self.reward_catalog.schemas,
        )
        return replace(config, reward_device_config={config.reward: device} if device else {})

    def _resolve_reward_payload(self, payload: Mapping[str, Any]) -> BaseConfig:
        values = {name: payload[name] for name in _REWARD_CONFIG_KEYS if name in payload}
        values.update(self._reward_mode_defaults(values))
        config = coerce_params(
            values, self.base_config, self.paradigm, validate=False,
            reward_schemas=self.reward_catalog.schemas,
        )
        return self._resolve_reward_device(config, payload.get("reward_device_config"))

    def reward_self_test(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Open a temporary backend, send one pulse, then close it.

        This is deliberately not a long-lived connection: the same session-owned
        lifecycle is used by real runs.
        """
        self._require_control()
        config = self._resolve_reward_payload(payload)
        if not self.reward_catalog.schemas[config.reward].active:
            return {
                "ok": True,
                "backend": config.reward,
                "detail": "奖励已关闭，未发送",
            }
        if config.reward == "serial":
            port = str(config.reward_device_config["serial"]["reward_port"])
        else:
            port = ""
        try:
            backend = self.reward_catalog.create(config)
        except Exception as exc:
            with self._cond:
                self._reward_error = str(exc)
                self._bump()
            raise ValueError(str(exc)) from exc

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
        with self._cond:
            self._reward_error = None
            self._bump()
        return {
            "ok": True,
            "backend": backend.device_id,
            "port": port,
            "command": command.audit.wire,
            "description": command.audit.description,
            "magnitude": magnitude,
            "unit": backend.capabilities.unit,
            "status": status.value,
            "latency_ms": latency_ms,
            "utc": utc,
        }

    # --- LSL state stream (start/stop from the page) ----------------------
    def start_lsl_state(
        self, stream_name: str | None = None, rate: float | None = None
    ) -> dict[str, Any]:
        """Enable the state stream.

        The outlet only exists while a session runs: it is opened when a run
        starts and closed (after one final sample) when the run ends, so no
        traffic is produced between sessions.
        """
        name = (stream_name or self._lsl_name or self.base_config.lsl_state_stream)
        name = name.strip()
        hz = float(rate if rate is not None else self._lsl_rate)
        if not name:
            raise ValueError("LSL 状态流名称不能为空")
        if not 0.5 <= hz <= 100:
            raise ValueError("推送频率必须在 0.5–100 Hz 之间")
        with self._cond:
            self._lsl_armed = True
            self._lsl_name = name
            self._lsl_rate = hz
            running = self._status == "running"
            self._bump()
        if running:
            self._open_lsl_state()
        logger.info(
            "LSL state stream enabled ({}, {} Hz); it opens with each run", name, hz
        )
        return self.lsl_status()

    def stop_lsl_state(self) -> dict[str, Any]:
        with self._cond:
            self._lsl_armed = False
            self._bump()
        self._close_lsl_state()
        return self.lsl_status()

    def _open_lsl_state(self) -> None:
        """Create the outlet (called when a session starts)."""
        with self._cond:
            if not self._lsl_armed or self._lsl_publisher is not None:
                return
            name, hz = self._lsl_name, self._lsl_rate
        try:
            publisher = LslStatePublisher(self, name, hz)
            publisher.start()
        except Exception as exc:  # noqa: BLE001 - the session must still run
            logger.error("could not open the LSL state stream: {}", exc)
            with self._cond:
                self._lsl_error = f"{type(exc).__name__}: {exc}"
                self._bump()
            return
        with self._cond:
            self._lsl_publisher = publisher
            self._lsl_sent += publisher.sent
            self._bump()
        logger.info(
            "LSL state stream {!r} opened for this run; it closes when the run ends",
            name,
        )

    def _close_lsl_state(self, *, final_sample: bool = False) -> None:
        """Close the outlet, optionally publishing one last snapshot first."""
        with self._cond:
            publisher = self._lsl_publisher
            self._lsl_publisher = None
        if publisher is None:
            return
        publisher.stop(final_sample=final_sample)
        with self._cond:
            self._lsl_sent += publisher.sent
            self._bump()
        logger.info("LSL state stream {!r} closed", publisher.stream_name)

    def lsl_status(self) -> dict[str, Any]:
        with self._cond:
            publisher = self._lsl_publisher
            status = {
                "enabled": self._lsl_armed,
                "live": publisher is not None,
                "stream": self._lsl_name,
                "rate": self._lsl_rate,
                "sent": self._lsl_sent + (publisher.sent if publisher else 0),
                "consumers": publisher.outlet.consumers() if publisher else 0,
                "error": self._lsl_error or (publisher.error if publisher else None),
            }
        return status

    def lsl_snapshot(self, *, final: bool = False) -> dict[str, Any]:
        """The JSON document published on the LSL state stream.

        ``final=True`` marks the last sample, pushed when the end screen
        appears and the stream is about to be closed.
        """
        with self._cond:
            session = dict(self._session)
            config = session.get("config") or {}
            progress = session.get("progress") or {}
            target = session.get("target") or None
            return {
                "schema": "bcimi.state/1",
                "utc": datetime.now(UTC).isoformat(timespec="milliseconds"),
                "status": self._status,  # idle | running | stopping
                "phase": session.get("phase"),
                "paradigm": session.get("paradigm") or self.paradigm.name,
                "subject": session.get("subject"),
                "session_id": session.get("session_id"),
                "error": session.get("error"),
                "blocks": progress.get("blocks"),
                "trials_per_block": progress.get("trials_per_block"),
                "block": session.get("block"),
                "trial": session.get("trials_done"),
                "target": dict(target) if target else None,
                "dwell_progress": session.get("dwell_progress"),
                "elapsed_s": session.get("block_elapsed"),
                "fps": session.get("fps"),
                "hits": self._lsl_counts["hits"],
                "timeouts": self._lsl_counts["timeouts"],
                "misclicks": self._lsl_counts["misclicks"],
                "last_trial": self._trials[-1] if self._trials else None,
                "event_markers": bool(config.get("lsl")),
                "final": bool(final),
            }

    # --- producer (render loop, via SessionView) -------------------------
    def _view_update(self, run_id: int, **fields: Any) -> None:
        with self._cond:
            if not self._owns(run_id):
                return
            changed = False
            for key, value in fields.items():
                if self._session.get(key) != value:
                    self._session[key] = value
                    changed = True
            if changed:
                self._bump()
            # The end screen has appeared: stop the LSL state stream right
            # here (outside the lock) instead of waiting for the teardown.
            finished = (
                fields.get("phase") == "done" and self._lsl_publisher is not None
            )
        if finished:
            self._close_lsl_state(final_sample=True)

    def _view_cursor(
        self, run_id: int, x_px: float, y_px: float, fps: float | None
    ) -> None:
        with self._cond:
            if not self._owns(run_id):
                return
            self._session["cursor"] = (round(x_px, 1), round(y_px, 1))
            if fps is not None:
                self._session["fps"] = round(fps, 1)
            self._bump()

    def _view_trial(self, run_id: int, row: dict[str, Any]) -> None:
        with self._cond:
            if not self._owns(run_id):
                return
            self._trials.append(row)
            # The live counters use the trial-row convention documented on
            # ``Paradigm.trial_fields`` (outcome/misclicks); rows from a
            # paradigm without those keys simply do not update them.
            if row.get("outcome") == "hit":
                self._lsl_counts["hits"] += 1
            else:
                self._lsl_counts["timeouts"] += 1
            self._lsl_counts["misclicks"] += int(row.get("misclicks") or 0)
            self._bump()

    def _view_blocks(self, run_id: int, blocks: list[dict[str, Any]]) -> None:
        with self._cond:
            if not self._owns(run_id):
                return
            self._blocks = list(blocks)
            self._bump()

    def _owns(self, run_id: int) -> bool:
        return self._current is not None and self._current["id"] == run_id

    def _bump(self) -> None:
        self._version += 1
        self._cond.notify_all()

    # --- run loop (main thread) ------------------------------------------
    def serve(self, run: Callable[[BaseConfig, SessionView], Any]) -> None:
        """Run sessions one after another until the station is closed."""
        while True:
            request = self._next_request()
            if request is None:
                return
            config, source, sources, config_files = request
            run_id = self._begin_run(config, source, sources, config_files)
            view = SessionView(self, run_id)
            try:
                with use_reward_catalog(self.reward_catalog):
                    result = run(config, view)
            except KeyboardInterrupt:
                self._end_run(run_id, "stopped")
                raise
            except BaseException as exc:
                logger.exception("session failed: {}", exc)
                self._end_run(run_id, "failed", error=f"{type(exc).__name__}: {exc}")
                if isinstance(exc, SystemExit):
                    raise
            else:
                stopped = self._stop.is_set() or bool((result or {}).get("aborted"))
                self._end_run(run_id, "aborted" if stopped else "finished",
                              summary=result)

    def _next_request(
        self,
    ) -> tuple[BaseConfig, str, dict[str, str], dict[str, str]] | None:
        with self._cond:
            while not self._pending and not self._closed:
                self._cond.wait(0.5)
            if self._closed:
                return None
            return self._pending.pop(0)

    def _begin_run(
        self,
        config: BaseConfig,
        source: str,
        sources: Mapping[str, str] | None = None,
        config_files: Mapping[str, str] | None = None,
    ) -> int:
        sources = sources or self.base_sources
        files = (
            dict(config_files)
            if config_files is not None
            else dict(self.base_config_files)
        )
        with self._cond:
            self._run_counter += 1
            run_id = self._run_counter
            self._trials = []
            self._blocks = []
            self._lsl_counts = {"hits": 0, "timeouts": 0, "misclicks": 0}
            self._session = {
                "phase": "starting",
                "block": 1,
                "trials_done": 0,
                "paradigm": self.paradigm.name,
                "progress": dict(self.paradigm.progress(config)),
                "config": config.to_dict(),
            }
            self._current = {
                "id": run_id,
                "source": source,
                "sources": dict(sources),
                "config_files": dict(files),
                "config": config,
                "started": time.time(),
            }
            self._status = "running"
            self._stop.clear()
            self._last_params = {
                name: getattr(config, name) for name in self._fields
            }
            self._last_params["output_dir"] = str(config.output_dir)
            self._last_reward_device_config = {
                **device_config_defaults(config.reward, self.reward_catalog.schemas),
                **config.reward_device_config.get(config.reward, {}),
            }
            self._last_sources = {
                name: sources.get(name, DEFAULT_SOURCE) for name in self._fields
            }
            self._last_config_files = {
                name: files[name] for name in self._fields if name in files
            }
            self._bump()
        logger.info(
            "run #{} started from the web panel ({}): {}",
            run_id,
            source,
            self.paradigm.describe(config),
        )
        self._open_lsl_state()
        return run_id

    def _end_run(
        self,
        run_id: int,
        status: str,
        *,
        summary: dict[str, Any] | None = None,
        error: str | None = None,
    ) -> None:
        with self._cond:
            if self._current is None or self._current["id"] != run_id:
                return
            config = self._current["config"]
            record = {
                "id": run_id,
                "status": status,
                "subject": config.subject,
                "session_id": self._session.get("session_id", ""),
                "paradigm": self.paradigm.name,
                **dict(self.paradigm.progress(config)),
                "data_dir": self._session.get("data_dir", ""),
                "started": self._current["started"],
                "finished": time.time(),
                "error": error,
            }
            for key in ("attempts", "hits", "misclicks", "timeouts",
                        "bps", "duration_s"):
                record[key] = (summary or {}).get(key)
            self._runs.append(record)
            self._runs = self._runs[-50:]
            self._session["phase"] = "done"
            self._session["aborted"] = status != "finished"
            self._session["run_status"] = status
            self._session["error"] = error
            self._session["target"] = None
            self._current = None
            self._status = "idle"
            self._stop.clear()
            self._bump()
        logger.info("run #{} {}", run_id, status)
        # The state stream lives only as long as the run: publish one final
        # snapshot, then close the outlet so clients see the stream end.
        self._close_lsl_state(final_sample=True)

    # --- consumers (HTTP threads) ----------------------------------------
    def snapshot(self) -> dict[str, Any]:
        with self._cond:
            return self._payload(0, 0, reset=True)

    def config_payload(self) -> dict[str, Any]:
        return self.run_config()

    def _payload(
        self, trials_sent: int, log_seq: int, *, reset: bool
    ) -> dict[str, Any]:
        """Build one message; caller holds the lock."""
        return {
            "reset": reset,
            "server_time": time.time(),
            "status": self._status,
            "control": self.control,
            "paradigm": {
                "name": self.paradigm.name,
                "title": self.paradigm.title,
                "description": self.paradigm.description,
            },
            "state": dict(self._session),
            "trial_offset": trials_sent,
            "trials": self._trials[trials_sent:],
            "blocks": list(self._blocks),
            "runs": list(self._runs),
            "lsl": self.lsl_status(),
            "reward_device": self.reward_status(),
            "logs": [line for seq, line in self._logs if seq > log_seq],
        }

    def stream(self, write: Callable[[bytes], None]) -> None:
        """Feed one SSE client until the station closes or it disconnects."""
        version = -1
        trials_sent = 0
        log_seq = 0
        first = True
        while True:
            with self._cond:
                seen = version
                self._cond.wait_for(
                    lambda seen=seen: self._version != seen or self._closed,
                    timeout=self.KEEPALIVE,
                )
                if self._closed:
                    return
                payload = None
                if self._version != version:
                    version = self._version
                    payload = self._payload(trials_sent, log_seq, reset=first)
                    trials_sent = len(self._trials)
                    log_seq = self._log_seq
                    first = False
            if payload is None:
                write(b": keepalive\n\n")
            else:
                body = json.dumps(payload, ensure_ascii=False, default=str)
                write(f"data: {body}\n\n".encode())
            time.sleep(self.PUSH_INTERVAL)

    def start(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Validate form values and queue a run (HTTP thread)."""
        self._require_control()
        blocked = sorted(
            name
            for name in payload
            if self.paradigm.field_scopes.get(name) == SCOPE_BOOTSTRAP
        )
        if blocked:
            raise ValueError(f"启动参数不能在面板中修改: {', '.join(blocked)}")
        form_payload = {
            key: value
            for key, value in payload.items()
            if key != "reward_device_config"
        }
        reward_defaults = self._reward_mode_defaults(form_payload)
        config = coerce_params(
            {**form_payload, **reward_defaults},
            self.base_config,
            self.paradigm,
            validate=False,
            reward_schemas=self.reward_catalog.schemas,
        )
        config = self._resolve_reward_device(
            config, payload.get("reward_device_config")
        )
        sources = {
            name: SOURCE_WEBUI
            for name in payload
            if name in self._fields
            and getattr(config, name) != getattr(self.base_config, name)
        }
        sources.update(dict.fromkeys(reward_defaults, DEFAULT_SOURCE))
        base_device = self._base_reward_device_configs.get(config.reward, {})
        device = config.reward_device_config.get(config.reward, {})
        if device != base_device:
            sources["reward_device_config"] = SOURCE_WEBUI
        if config.reward == "serial":
            for name in SERIAL_CONFIG_FIELDS:
                if device[name] != base_device[name]:
                    sources[name] = SOURCE_WEBUI
        config_files = {
            name: path
            for name, path in self.base_config_files.items()
            if name not in sources
        }
        self.request_start(
            config,
            source="web",
            sources=sources,
            config_files=config_files,
        )
        return config.to_dict()

    # ------------------------------------------------------------------
    def close(self) -> None:
        with self._cond:
            if self._closed:
                return
            self._closed = True
            self._cond.notify_all()
        self.stop_lsl_state()
        if self._sink_id is not None:
            try:
                logger.remove(self._sink_id)
            except ValueError:
                pass
            self._sink_id = None
        self._server.shutdown()
        self._server.server_close()


class SessionView:
    """Per-run monitoring handle handed to the renderer."""

    def __init__(self, station: Station, run_id: int) -> None:
        self._station = station
        self._run_id = run_id

    @property
    def stop_requested(self) -> bool:
        return self._station._stop.is_set()

    @property
    def config_sources(self) -> dict[str, str]:
        with self._station._cond:
            current = self._station._current
            if current is None or current["id"] != self._run_id:
                return {}
            return dict(current.get("sources") or {})

    @property
    def config_files(self) -> dict[str, str]:
        with self._station._cond:
            current = self._station._current
            if current is None or current["id"] != self._run_id:
                return {}
            return dict(current.get("config_files") or {})

    def update(self, **fields: Any) -> None:
        self._station._view_update(self._run_id, **fields)

    def cursor(self, x_px: float, y_px: float, fps: float | None = None) -> None:
        self._station._view_cursor(self._run_id, x_px, y_px, fps)

    def add_trial(self, row: dict[str, Any]) -> None:
        self._station._view_trial(self._run_id, row)

    def set_blocks(self, blocks: list[dict[str, Any]]) -> None:
        self._station._view_blocks(self._run_id, blocks)

    def close(self) -> None:
        return None
