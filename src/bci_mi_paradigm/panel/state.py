"""Panel state: the draft configuration, the run queue and the live snapshot.

The HTTP server (see :mod:`.server`) only reads and writes this object; the
render loop talks to it through :class:`SessionView`.  Its state is guarded
by one condition variable (the page log by its own small lock, see
:meth:`Station.log`), so the render loop never blocks on the network.

Configuration lives on the server as a *draft* (a
:class:`~bci_mi_paradigm.core.config_resolve.ResolvedConfig`):

* it starts as the process configuration (``base``);
* every run replaces it with that run's configuration, so an unchanged form
  starts the next run with the same values and the same sources;
* importing a file layers the file over it (sources ``import``);
* ``reset`` restores ``base``.

The page submits only what the user changed relative to the draft; the
server layers those edits over it with the same resolver the command line
uses.
"""

from __future__ import annotations

import json
import socket
import threading
import time
import webbrowser
from collections import deque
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
    WEBUI,
    FileRef,
    Layer,
    ResolvedConfig,
    resolve,
)
from ..core.devices import DeviceFamilies
from ..core.monitor import PARADIGM, STEPS, STREAMS
from ..core.params import BOOTSTRAP, DEVICE, EXPERIMENT, ConfigError, config_param_map, plain, section_field
from ..core.config_io import sha256_bytes
from ..reward.sink import DeliveryStatus, RewardCatalog, get_reward_catalog, serial_ports, use_reward_catalog
from ..reward.system import log_simulated_reward
from .lsl_state import LslStatePublisher
from .schema import form_field_names, form_schema
from .stream_meta import STATE_SCHEMA, check_state_metadata, state_metadata, state_source_id
from .server import _make_handler, _Server

MAX_IMPORT_BYTES = 256 * 1024

# Addresses that make the server listen on every interface / only on loopback.
_WILDCARD_HOSTS = frozenset({"", "0.0.0.0", "::", "[::]"})
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1", "[::1]"})

ExportMetadata = Callable[[], Mapping[str, Any]]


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


def _default_export_metadata() -> dict[str, Any]:
    return {"created_utc": datetime.now(UTC).isoformat(timespec="milliseconds")}


class Station:
    """Control panel server plus the shared state it publishes."""

    PUSH_INTERVAL = 0.1  # max ~10 SSE messages per second per browser
    KEEPALIVE = 15.0
    # How often an otherwise idle SSE stream looks for new log lines: logging
    # does not wake it (see log()), so a line shows within this delay.
    LOG_POLL = 0.2

    def __init__(
        self,
        host: str = "127.0.0.1",
        port: int = 8765,
        *,
        base: ResolvedConfig,
        families: DeviceFamilies,
        reward_catalog: RewardCatalog | None = None,
        control: bool = True,
        open_browser: bool = False,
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
        self._form_fields = tuple(form_field_names(self.paradigm))
        self._cond = threading.Condition()
        self._version = 0
        self._closed = False
        self._status = "idle"  # idle | running | stopping
        self._draft = base
        # Bumped whenever the draft is replaced: a request that resolved over
        # an older draft must not overwrite a newer one.
        self._draft_version = 0
        self._session: dict[str, Any] = {}
        self._trials: list[dict[str, Any]] = []
        self._blocks: list[dict[str, Any]] = []
        # The page's log lines have their own lock, separate from self._cond:
        # log() runs inside loguru while it holds its handler lock, so taking
        # self._cond there could deadlock with a thread that logs while holding
        # self._cond.  Nothing is done while holding _log_lock but touching
        # these two fields, so it can never be part of a lock cycle.
        self._log_lock = threading.Lock()
        self._logs: deque[tuple[int, str]] = deque(maxlen=400)
        self._log_seq = 0
        self._pending: list[tuple[ResolvedConfig, str, dict[str, Any]]] = []
        self._stop = threading.Event()
        self._current: dict[str, Any] | None = None
        self._runs: list[dict[str, Any]] = []
        self._run_counter = 0
        self._sink_id: int | None = None
        self._lsl_publisher: LslStatePublisher | None = None
        self._lsl_last: LslStatePublisher | None = None  # this run's, for its counts
        self._lsl_error: str | None = None
        self._lsl_counts = {"hits": 0, "timeouts": 0, "misclicks": 0}
        self._reward_error: str | None = None
        # Startup steps of the current run (see core.monitor).
        self._gate: str | None = None  # the step the experimenter allowed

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
        """URLs a browser on another computer can use (empty on loopback)."""
        if not self._wildcard:
            return []
        return [f"http://{address}:{self.port}/" for address in lan_ipv4_addresses()]

    @property
    def is_wildcard(self) -> bool:
        return self._wildcard

    @property
    def is_loopback(self) -> bool:
        return self._loopback

    @property
    def draft(self) -> ResolvedConfig:
        with self._cond:
            return self._draft

    def _draft_state(self) -> tuple[ResolvedConfig, int]:
        with self._cond:
            return self._draft, self._draft_version

    def _set_draft(self, resolved: ResolvedConfig) -> None:
        """Replace the draft; the caller holds the lock."""
        if resolved is not self._draft:
            self._draft = resolved
            self._draft_version += 1
        self._bump()

    def _check_draft_version(self, version: int) -> None:
        """The caller holds the lock."""
        if version != self._draft_version:
            raise RuntimeError("参数草稿已被其他操作更新（例如实验已启动或导入了文件），请刷新后重试")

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
        """Add one line to the page's log (the loguru sink; any thread).

        Takes only ``_log_lock`` and does not wake the SSE streams: they look
        for new lines every ``LOG_POLL`` seconds.
        """
        with self._log_lock:
            self._log_seq += 1
            self._logs.append((self._log_seq, line))

    def _logs_since(self, log_seq: int) -> tuple[list[str], int]:
        """The lines after ``log_seq`` and the newest sequence number."""
        with self._log_lock:
            return [line for seq, line in self._logs if seq > log_seq], self._log_seq

    def _newest_log(self) -> int:
        with self._log_lock:
            return self._log_seq

    def _require_control(self) -> None:
        if not self.control:
            raise RuntimeError("此页面为只读监控")

    def _require_unlocked(self) -> None:
        if self.locked:
            raise RuntimeError("按快照重跑：参数已锁定，只能启动或中止")

    # --- configuration ----------------------------------------------------
    def _edit_layer(self, payload: Mapping[str, Any]) -> Layer | None:
        """The page's edits (``{"values": {...}, "devices": {family: {...}}}``)."""
        if not isinstance(payload, Mapping):
            raise ValueError("请求体必须是 JSON 对象")
        unknown = sorted(set(payload) - {"values", "devices"})
        if unknown:
            raise ValueError(f"未知请求字段: {', '.join(unknown)}")
        values = payload.get("values") or {}
        devices = payload.get("devices") or {}
        if not isinstance(values, Mapping) or not isinstance(devices, Mapping):
            raise ValueError("values 与 devices 必须是对象")
        layer_values: dict[str, Any] = dict(values)
        for family, sections in devices.items():
            if family not in self.families.families:
                raise ConfigError(f"unknown device family {family!r}", path="devices")
            layer_values[section_field(family)] = sections
        if not layer_values:
            return None
        return Layer(WEBUI, layer_values, "web form", PANEL_SCOPES)

    def resolve_edits(
        self, payload: Mapping[str, Any], *, draft: ResolvedConfig | None = None
    ) -> ResolvedConfig:
        """The draft (or ``draft``) with the page's edits applied; nothing is stored."""
        layer = self._edit_layer(payload)
        draft = draft if draft is not None else self.draft
        if layer is None:
            return draft
        if self.locked:
            raise RuntimeError("按快照重跑：参数已锁定，只能启动或中止")
        return resolve(self.paradigm, self.families, [layer], base=draft)

    def config_payload(self) -> dict[str, Any]:
        """Form schema, the draft's values and sources, and panel flags."""
        draft = self.draft
        with self._cond:
            busy = self._status != "idle"
        config = draft.config.to_dict()
        families = [section_field(family.name) for family in self.families]
        return {
            "paradigm": {
                "name": self.paradigm.name,
                "title": self.paradigm.title,
                "description": self.paradigm.description,
            },
            "schema": form_schema(self.paradigm, self.families),
            "values": {key: value for key, value in config.items() if key not in families},
            "devices": {family.name: config[section_field(family.name)] for family in self.families},
            "sources": {path: source.text() for path, source in draft.sources.items()},
            "files": {
                key: {"path": ref.path, "sha256": ref.sha256} for key, ref in draft.files.items()
            },
            "editable": {
                name: not self.locked and self._params[name].scope != BOOTSTRAP
                for name in self._form_fields
            },
            "locked": self.locked,
            "replay_of": (
                {
                    "session_id": draft.replay_of.session_id,
                    "path": draft.replay_of.path,
                }
                if draft.replay_of is not None
                else None
            ),
            "busy": busy,
            "control": self.control,
            "options": {"serial_ports": serial_ports()},
        }

    def reset_draft(self) -> dict[str, Any]:
        self._require_control()
        self._require_unlocked()
        with self._cond:
            self._set_draft(self.base)
        return self.config_payload()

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
        draft, version = self._draft_state()
        resolved = resolve(self.paradigm, self.families, [layer], base=draft)
        with self._cond:
            self._check_draft_version(version)
            self._set_draft(resolved)
        logger.info("imported {} ({} file, {} key(s))", name, kind, len(values))
        return {"ok": True, "kind": kind, "ignored": ignored, "config": self.config_payload()}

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

    def session_config_file(self, run_id: int) -> tuple[str, bytes]:
        """The ``session-config.toml`` of one finished or running run."""
        with self._cond:
            record = next((run for run in self._runs if run["id"] == run_id), None)
            if record is None and self._current is not None and self._current["id"] == run_id:
                record = {"data_dir": self._session.get("data_dir", "")}
        if record is None or not record.get("data_dir"):
            raise KeyError(f"run {run_id} has no session directory")
        path = Path(record["data_dir"]) / SESSION_CONFIG_NAME
        return path.name, path.read_bytes()

    # --- control (called from HTTP threads) -------------------------------
    def request_start(self, resolved: ResolvedConfig, source: str = "web") -> None:
        self._check_stream_metadata(resolved)
        initial = self._initial_state(resolved)
        with self._cond:
            self._queue(resolved, source, initial)

    def _check_stream_metadata(self, resolved: ResolvedConfig) -> None:
        """Fail fast on a state-stream description that cannot be written."""
        if resolved.config.lsl_state:
            check_state_metadata(self.paradigm, resolved.config, self.families)

    def _queue(self, resolved: ResolvedConfig, source: str, initial: dict[str, Any]) -> None:
        """Queue a run; it becomes the draft at once.  The caller holds the lock.

        Updating the draft here, not when the run loop picks the request up,
        keeps an import made in between from being overwritten later.
        """
        if self._closed or self._status != "idle" or self._pending:
            # A second click before the run loop picks up the first request
            # must not queue a second session.
            raise RuntimeError("已有实验在运行或等待启动，请先中止或等待结束")
        self._pending.append((resolved, source, initial))
        if not self.locked:
            self._set_draft(resolved)
        self._cond.notify_all()

    def start(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        """Resolve the page's edits over the draft and queue a run (HTTP thread)."""
        self._require_control()
        if self.locked and (payload.get("values") or payload.get("devices")):
            raise RuntimeError("按快照重跑：参数已锁定，只能启动或中止")
        draft, version = self._draft_state()
        resolved = self.resolve_edits(payload, draft=draft)
        self._check_stream_metadata(resolved)
        initial = self._initial_state(resolved)
        with self._cond:
            self._check_draft_version(version)
            self._queue(resolved, "web", initial)
        return resolved.config.to_dict()

    def request_stop(self) -> bool:
        with self._cond:
            if self._status != "running":
                return False
            self._status = "stopping"
            self._stop.set()
            self._bump()
        logger.warning("stop requested from the web panel")
        return True

    # --- reward hardware --------------------------------------------------
    def reward_status(self) -> dict[str, Any]:
        with self._cond:
            config = (
                self._current["resolved"].config if self._current is not None else self._draft.config
            )
            error = self._reward_error
        return {
            "kind": config.reward,
            "params": plain(config.device("reward")),
            "error": error,
        }

    def reward_self_test(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        """Open a temporary backend, send one pulse, then close it."""
        self._require_control()
        resolved = self.resolve_edits(payload)
        with self._cond:
            if self._closed or self._status != "idle" or self._pending:
                raise RuntimeError("实验运行中，奖励设备由会话占用，不能自检")
            self._status = "testing"
            self._bump()
        try:
            return self._test_reward(resolved)
        finally:
            with self._cond:
                self._status = "idle"
                self._bump()

    def _test_reward(self, resolved: ResolvedConfig) -> dict[str, Any]:
        config = resolved.config
        if not self.reward_catalog.schemas[config.reward].active:
            return {"ok": True, "backend": config.reward, "detail": "奖励已关闭，未发送"}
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
            "params": plain(config.device("reward")),
            "command": command.audit.wire,
            "description": command.audit.description,
            "magnitude": magnitude,
            "unit": backend.capabilities.unit,
            "status": status.value,
            "latency_ms": latency_ms,
            "utc": utc,
        }

    # --- LSL state stream -------------------------------------------------
    # One outlet per run, opened in startup step 2 with the locked
    # configuration and closed at the end screen; it cannot be switched during
    # the run.  The outlet belongs to its publisher thread from creation to
    # close (see .lsl_state): this class only starts the publisher, asks it to
    # close and reads its status.
    def _open_lsl_state(self) -> None:
        """Open the run's state stream (startup step 2, the session thread).

        Fast fail: any problem raises, and the session fails before the
        paradigm opens - a run that asked for the stream never goes on
        without it.
        """
        with self._cond:
            if self._lsl_publisher is not None or self._current is None:
                return
            run_id = self._current["id"]
            config = self._current["resolved"].config
            name, hz = config.lsl_state_stream, config.lsl_state_rate
            session_id = str(self._session.get("session_id") or "")
        publisher: LslStatePublisher | None = None
        owned = False
        try:
            try:
                metadata = state_metadata(
                    self.paradigm, config, self.families, session_id=session_id
                )
                publisher = LslStatePublisher(
                    lambda: self.lsl_snapshot(run_id=run_id),
                    name,
                    hz,
                    metadata=metadata,
                    source_id=state_source_id(session_id),
                )
                publisher.start()
                with self._cond:
                    self._lsl_publisher = publisher
                    owned = True
                    self._lsl_last = publisher
                    self._lsl_error = None
                    self._bump()
            finally:
                if publisher is not None and not owned:
                    # Failed or interrupted (Ctrl+C) before the station took
                    # it over: close it here, and keep it as the run's last
                    # publisher so Station.close() still waits for its outlet.
                    publisher.close()
                    with self._cond:
                        self._lsl_last = publisher
        except Exception as exc:
            # The metadata was checked when the run was requested
            # (_check_stream_metadata); whatever failed here, the run stops.
            logger.error("could not open the LSL state stream: {}", exc)
            with self._cond:
                self._lsl_error = f"{type(exc).__name__}: {exc}"
                self._session["streams_opening"] = False
                self._bump()
            raise RuntimeError(
                f"LSL 状态流创建失败（{type(exc).__name__}: {exc}），本次运行已终止"
            ) from exc
        logger.info("LSL state stream {!r} opened for this run ({} Hz)", name, hz)

    def _close_lsl_state(self, *, final_sample: bool = False) -> None:
        """Ask the run's publisher to close; never waits for liblsl.

        The final sample is taken here, under the lock, so it describes the
        moment of the request; the publisher thread pushes it and closes.

        The close request is made in the same locked section: a sample the
        publisher builds after this one (it needs the lock too) then always
        sees the request and is dropped, so nothing newer than the final
        sample is pushed before it.  ``close()`` only sets an event - it
        never blocks and takes no other lock, so this cannot deadlock.
        """
        with self._cond:
            publisher = self._request_lsl_close(final_sample=final_sample)
        if publisher is not None:
            logger.info("LSL state stream {!r} closing", publisher.stream_name)

    def _request_lsl_close(self, *, final_sample: bool) -> LslStatePublisher | None:
        """Take the final sample and ask the publisher to close; the caller
        holds the lock and logs the returned publisher after releasing it.

        A producer that sets ``phase="done"`` calls this in the same locked
        section, so no periodic sample can be built in between: ``done`` only
        ever goes out in the final sample.
        """
        publisher = self._lsl_publisher
        if publisher is None:
            return None
        self._lsl_publisher = None
        final = self.lsl_snapshot(final=True) if final_sample else None
        publisher.close(final)
        self._bump()
        return publisher

    def lsl_status(self) -> dict[str, Any]:
        with self._cond:
            publisher = self._lsl_publisher
            last = self._lsl_last
            config = (
                self._current["resolved"].config if self._current is not None else self._draft.config
            )
            return {
                "enabled": publisher is not None if self._current is not None else config.lsl_state,
                "live": publisher is not None,
                "running": self._current is not None,
                # Step 2 of the run has happened (the stream is open, or not wanted).
                "streams_open": bool(self._session.get("streams_open"))
                and self._current is not None,
                # Step 2 was allowed and the stream is being created right now.
                "opening": bool(self._session.get("streams_opening"))
                and self._current is not None,
                "stream": publisher.stream_name if publisher else config.lsl_state_stream,
                "rate": publisher.rate if publisher else config.lsl_state_rate,
                # Counts cached by the publisher thread: no liblsl call here.
                "sent": last.sent if last is not None else 0,
                "consumers": publisher.consumers if publisher else 0,
                "error": self._lsl_error or (publisher.error if publisher else None),
            }

    def _lsl_change_key(self) -> tuple[Any, ...]:
        """What the LSL card shows that the publisher thread changes without
        notifying anyone; the caller holds the lock.

        The SSE streams compare it every LOG_POLL, so the page sees a
        recorder connect while a startup step waits (nothing else changes
        then).  While publishing, the sent count only counts in whole seconds
        of samples - about one message a second, not one per sample; once the
        stream is closed it is exact, for the final count.
        """
        publisher, last = self._lsl_publisher, self._lsl_last
        if last is None:
            return (None,)
        sent = last.sent if publisher is None else last.sent // max(1, int(last.rate))
        return (
            id(last),
            sent,
            publisher.consumers if publisher is not None else 0,
            publisher.error if publisher is not None else None,
        )

    def lsl_snapshot(
        self, *, final: bool = False, run_id: int | None = None
    ) -> dict[str, Any] | None:
        """The JSON document published on the LSL state stream.

        Only what changes during a run is here; the run's fixed facts
        (paradigm, subject, experimental condition) are in
        the stream metadata, see :mod:`.stream_meta`.  ``session_id`` stays so
        a single sample can still be matched to its session.

        With ``run_id`` the snapshot is bound to that run: None once the run
        is over, so a publisher never pushes another run's state.
        """
        with self._cond:
            if run_id is not None and not self._owns(run_id):
                return None
            session = dict(self._session)
            target = session.get("target") or None
            # No wall-clock time in the sample: each LSL sample carries its own
            # timestamp (monotonic, synchronised across machines by recorders).
            return {
                "schema": STATE_SCHEMA,
                "status": self._status,  # idle | running | stopping
                "phase": session.get("phase"),
                "session_id": session.get("session_id"),
                "error": session.get("error"),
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
                "final": bool(final),
            }

    # --- startup steps (session start, via SessionView) -------------------
    def _view_locked(self, run_id: int, recorder: Any) -> None:
        """Step 1 done: the run's configuration is frozen and on disk."""
        with self._cond:
            if not self._owns(run_id):
                return
            self._session["data_dir"] = str(getattr(recorder, "dir", ""))
            self._session["session_id"] = getattr(recorder, "session_id", "")
            self._session["phase"] = "locked"
            self._bump()

    def _view_wait(self, run_id: int, step: str) -> bool:
        """Hold the session until the experimenter allows ``step``.

        Passes at once when there is nothing to confirm: no LSL stream to open
        (``streams``), or a run started from the command line (``--run-now``).
        Returns False when the run is aborted (or the panel closes) meanwhile.

        Two locked sections with the log line between them: nothing in the
        panel logs while holding ``self._cond`` (a slow console write would
        stall every thread waiting for the lock).  Nothing is lost in the gap:
        the wait loop checks its condition under the lock before it waits, so
        an ``advance``, a stop or a close that happened meanwhile is seen at
        once.
        """
        if step not in STEPS:
            raise ValueError(f"unknown startup step {step!r}")
        with self._cond:
            if not self._owns(run_id):
                return False
            if self._stop.is_set():
                # Aborted already (e.g. "中止" while step 2 was creating the
                # stream): do not announce a wait that cannot happen - no
                # phase change, no "await", no "waiting for the experimenter".
                return False
            current = self._current
            config = current["resolved"].config
            self._session["phase"] = "locked" if step == STREAMS else "ready"
            if step == STREAMS and not config.lsl_state:
                self._bump()
                return not self._stop.is_set()
            if current["source"] == "cli":
                passed = not self._stop.is_set()
                self._step_allowed(step, passed)
                self._bump()
                return passed
            self._gate = None
            self._session["await"] = step
            self._session["await_since"] = time.time()
            self._bump()
        logger.info("run #{} waiting for the experimenter: {}", run_id, step)
        with self._cond:
            while not (
                self._gate == step
                or self._stop.is_set()
                or self._closed
                or not self._owns(run_id)
            ):
                self._cond.wait(0.5)
            passed = self._gate == step and not self._stop.is_set() and not self._closed
            if self._owns(run_id):
                self._gate = None
                self._session["await"] = None
                self._session["await_since"] = None
                self._step_allowed(step, passed)
            self._bump()
        return passed

    def _step_allowed(self, step: str, passed: bool) -> None:
        """Mark what happens next, in the same locked section that clears
        ``await``, so the page never sees a moment in between.  The caller
        holds the lock.

        Step 2 (only waited for when the run wants a state stream): the stream
        is being created - ``streams_opening`` until it is open or failed, so
        the LSL card no longer asks for the click it already got.  Step 3: the
        paradigm only reports its first phase once its window, input and
        reward backend are open, which can take a while (an LSL input waits
        for data); until then the panel and the state stream say ``entering``
        instead of still claiming to be ready.
        """
        if not passed:
            return
        if step == STREAMS:
            self._session["streams_opening"] = True
        elif step == PARADIGM:
            self._session["phase"] = "entering"

    def _view_streams_opened(self, run_id: int) -> dict[str, str | None]:
        """Step 2: open the LSL state stream (when the run has ``lsl_state``)."""
        with self._cond:
            if not self._owns(run_id):
                return {}
            wanted = self._current["resolved"].config.lsl_state
        if wanted:
            self._open_lsl_state()  # raises when the stream cannot be created
        with self._cond:
            if not self._owns(run_id):
                return {}
            self._session["streams_open"] = True
            self._session["streams_opening"] = False
            publisher = self._lsl_publisher
            self._bump()
        return {"state": publisher.stream_name if publisher is not None else None}

    def advance(self, step: str) -> dict[str, Any]:
        """Allow the startup step the running session is waiting for."""
        self._require_control()
        with self._cond:
            waiting = self._session.get("await") if self._current is not None else None
            if waiting != step:
                expected = {STREAMS: "开启 LSL", PARADIGM: "进入范式"}.get(step, step)
                raise RuntimeError(f"当前不在等待“{expected}”")
            self._gate = step
            self._bump()
        logger.info("startup step {!r} allowed from the web panel", step)
        return {"ok": True, "step": step}

    # --- producer (render loop, via SessionView) -------------------------

    def _view_update(self, run_id: int, **fields: Any) -> None:
        closing = None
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
            # The run is over: stop the LSL state stream right here instead
            # of waiting for the teardown, in this locked section so that no
            # periodic sample shows ``done`` before the final one.
            if fields.get("phase") == "done":
                closing = self._request_lsl_close(final_sample=True)
        if closing is not None:
            logger.info("LSL state stream {!r} closing", closing.stream_name)

    def _view_cursor(self, run_id: int, x_px: float, y_px: float, fps: float | None) -> None:
        with self._cond:
            if not self._owns(run_id):
                return
            self._session["cursor"] = (round(x_px, 1), round(y_px, 1))
            if fps is not None:
                self._session["fps"] = round(fps, 1)
            self._bump()

    def _view_trial(self, run_id: int, row: dict[str, Any], **fields: Any) -> None:
        closing = None
        with self._cond:
            if not self._owns(run_id):
                return
            self._trials.append(row)
            # The live counters use the trial-row convention documented on
            # ``Paradigm.trial_fields`` (outcome/misclicks).
            if row.get("outcome") == "hit":
                self._lsl_counts["hits"] += 1
            else:
                self._lsl_counts["timeouts"] += 1
            self._lsl_counts["misclicks"] += int(row.get("misclicks") or 0)
            self._session.update(fields)
            self._bump()
            # The last result together with the end of the run: the final
            # sample carries it, and nothing shows ``done`` before it.
            if fields.get("phase") == "done":
                closing = self._request_lsl_close(final_sample=True)
        if closing is not None:
            logger.info("LSL state stream {!r} closing", closing.stream_name)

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
    def serve(self, run: Callable[[ResolvedConfig, SessionView], Any]) -> None:
        """Run sessions one after another until the station is closed."""
        while True:
            request = self._next_request()
            if request is None:
                return
            resolved, source, run_id = request
            view = SessionView(self, run_id)
            try:
                with use_reward_catalog(self.reward_catalog):
                    result = run(resolved, view)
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
                self._end_run(run_id, "aborted" if stopped else "finished", summary=result)

    def _initial_state(self, resolved: ResolvedConfig) -> dict[str, Any]:
        config = resolved.config
        return {
            "phase": "starting", "block": 1, "trials_done": 0,
            "paradigm": self.paradigm.name, "progress": dict(self.paradigm.progress(config)),
            "config": config.to_dict(),
        }

    def _next_request(self) -> tuple[ResolvedConfig, str, int] | None:
        with self._cond:
            self._cond.wait_for(lambda: self._pending or self._closed)
            if self._closed:
                return None
            resolved, source, initial = self._pending.pop(0)
            self._run_counter += 1
            run_id = self._run_counter
            self._trials = []
            self._blocks = []
            self._lsl_counts = {"hits": 0, "timeouts": 0, "misclicks": 0}
            self._lsl_last = None
            self._lsl_error = None
            self._session = initial
            self._current = {
                "id": run_id, "source": source, "resolved": resolved, "started": time.time(),
            }
            self._status = "running"
            self._stop.clear()
            self._bump()
        logger.info(
            "run #{} started from the web panel ({}): {}",
            run_id,
            source,
            self.paradigm.describe(resolved.config),
        )
        return resolved, source, run_id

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
            config = self._current["resolved"].config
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
            for key in ("attempts", "hits", "misclicks", "timeouts", "bps", "duration_s"):
                record[key] = (summary or {}).get(key)
            self._runs.append(record)
            self._runs = self._runs[-50:]
            self._session["phase"] = "done"
            self._session["aborted"] = status != "finished"
            self._session["run_status"] = status
            self._session["error"] = error
            self._session["target"] = None
            self._session["await"] = None
            self._session["await_since"] = None
            self._session["streams_open"] = False
            self._session["streams_opening"] = False
            self._gate = None
            self._current = None
            self._status = "idle"
            self._stop.clear()
            self._bump()
        logger.info("run #{} {}", run_id, status)
        # The state stream lives only as long as the run.
        self._close_lsl_state(final_sample=True)

    # --- consumers (HTTP threads) ----------------------------------------
    def snapshot(self) -> dict[str, Any]:
        with self._cond:
            return self._payload(0, self._logs_since(0)[0], reset=True)

    def _payload(self, trials_sent: int, logs: list[str], *, reset: bool) -> dict[str, Any]:
        """Build one message; caller holds the lock."""
        return {
            "reset": reset,
            "server_time": time.time(),
            "status": self._status,
            "control": self.control,
            "locked": self.locked,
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
            "logs": logs,
        }

    def stream(self, write: Callable[[bytes], None]) -> None:
        """Feed one SSE client until the station closes or it disconnects."""
        version = -1
        trials_sent = 0
        run_counter = -1
        log_seq = 0
        lsl_key: tuple[Any, ...] | None = None
        first = True
        while True:
            with self._cond:
                # Wake for a state change (notified) or, every LOG_POLL, for
                # what changes without a notification: new log lines and the
                # publisher's counts (a recorder connecting while a startup
                # step waits); a keepalive after KEEPALIVE.
                deadline = time.monotonic() + self.KEEPALIVE
                while not (
                    self._closed
                    or self._version != version
                    or self._newest_log() != log_seq
                    or self._lsl_change_key() != lsl_key
                ):
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        break
                    self._cond.wait(min(self.LOG_POLL, remaining))
                if self._closed:
                    return
                payload = None
                lines, newest = self._logs_since(log_seq)
                key = self._lsl_change_key()
                if self._version != version or newest != log_seq or key != lsl_key:
                    version = self._version
                    if run_counter != self._run_counter:
                        run_counter = self._run_counter
                        trials_sent = 0
                    payload = self._payload(trials_sent, lines, reset=first)
                    trials_sent = len(self._trials)
                    log_seq = newest
                    lsl_key = key
                    first = False
            if payload is None:
                write(b": keepalive\n\n")
            else:
                body = json.dumps(payload, ensure_ascii=False, default=str)
                write(f"data: {body}\n\n".encode())
            time.sleep(self.PUSH_INTERVAL)

    # ------------------------------------------------------------------
    def close(self) -> None:
        with self._cond:
            if self._closed:
                return
            self._closed = True
            self._cond.notify_all()
        self._close_lsl_state()
        with self._cond:
            # The current run's publisher, or the one a run that just ended
            # (e.g. on Ctrl+C) asked to close: the process may exit right
            # after, so let it push its final sample and close first.
            last = self._lsl_last
        if last is not None:
            last.join(timeout=2.0)
        if self._sink_id is not None:
            try:
                logger.remove(self._sink_id)
            except ValueError:
                pass
            self._sink_id = None
        self._server.shutdown()
        self._server.server_close()


class SessionView:
    """Per-run monitoring handle handed to the session and the renderer."""

    def __init__(self, station: Station, run_id: int) -> None:
        self._station = station
        self._run_id = run_id

    @property
    def stop_requested(self) -> bool:
        return self._station._stop.is_set()

    def session_locked(self, recorder: Any) -> None:
        self._station._view_locked(self._run_id, recorder)

    def wait_step(self, step: str) -> bool:
        return self._station._view_wait(self._run_id, step)

    def streams_opened(self) -> dict[str, str | None]:
        return self._station._view_streams_opened(self._run_id)

    def update(self, **fields: Any) -> None:
        self._station._view_update(self._run_id, **fields)

    def cursor(self, x_px: float, y_px: float, fps: float | None = None) -> None:
        self._station._view_cursor(self._run_id, x_px, y_px, fps)

    def add_trial(self, row: dict[str, Any], **fields: Any) -> None:
        self._station._view_trial(self._run_id, row, **fields)

    def set_blocks(self, blocks: list[dict[str, Any]]) -> None:
        self._station._view_blocks(self._run_id, blocks)

    def close(self) -> None:
        return None
