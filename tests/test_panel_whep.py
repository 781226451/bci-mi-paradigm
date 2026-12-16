"""WebGrid relays WHEP signaling for local and permitted LAN clients."""

import json
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Thread

import pytest

from bci_mi_paradigm.panel import server as panel_server
from conftest import make_station


PATH = "/media/camera-local/camera1/whep"
PREVIEW = "/media/camera-local/camera1-preview/whep"
UPSTREAM = PATH.removeprefix("/media")
SESSION = f"{PATH}/session-1"


@pytest.fixture
def relay(monkeypatch, request):
    requests = []
    network, peer, preview, control = getattr(request, "param", (None, None, None, False))
    monkeypatch.setenv("BCIMI_WEBGRID_LAN_CONTROL", "1" if control else "0")
    monkeypatch.delenv("BCIMI_WEBGRID_LAN_WHEP_PATH", raising=False)
    if preview:
        monkeypatch.setenv("BCIMI_WEBGRID_LAN_WHEP_PATH", preview)
    if network is None:
        monkeypatch.delenv("BCIMI_WEBGRID_LAN_NETWORK", raising=False)
    else:
        monkeypatch.setenv("BCIMI_WEBGRID_LAN_NETWORK", network)
    if peer:
        accept = panel_server._Server.get_request

        def accept_from_peer(server):
            connection, (_, port) = accept(server)
            return connection, (peer, port)

        monkeypatch.setattr(panel_server._Server, "get_request", accept_from_peer)

    class MediaHandler(BaseHTTPRequestHandler):
        def respond(self):
            body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
            requests.append((self.command, self.path, body, self.headers.get("If-Match")))
            self.send_response(201 if self.command == "POST" else 204)
            if self.command == "OPTIONS":
                self.send_header("Link", '<stun:localhost:3478>; rel="ice-server"')
            elif self.command == "POST":
                self.send_header("Content-Type", "application/sdp")
                self.send_header("Location", f"{self.path}/session-1")
                self.send_header("ETag", '"ice-1"')
            self.end_headers()
            if self.command == "POST":
                self.wfile.write(b"sdp answer")

        do_OPTIONS = do_POST = do_PATCH = do_DELETE = respond

    with HTTPServer(("127.0.0.1", 0), MediaHandler) as media:
        thread = Thread(target=media.serve_forever, daemon=True)
        thread.start()
        monkeypatch.setenv("BCIMI_WEBGRID_WHEP_PATH", PATH)
        monkeypatch.setattr(panel_server, "MEDIA_MTX_PORT", media.server_port)
        station = make_station()
        try:
            yield station.panel.port, requests
        finally:
            station.close()
            media.shutdown()
            thread.join()


def request(port, method, path, body=None, **headers):
    connection = HTTPConnection("127.0.0.1", port, timeout=3)
    try:
        connection.request(method, path, body, headers)
        with connection.getresponse() as response:
            return response.status, response.headers, response.read()
    finally:
        connection.close()


def test_whep_relay_covers_the_playback_lifecycle(relay):
    port, requests = relay
    status, headers, _ = request(port, "OPTIONS", PATH)
    assert status == 204
    assert headers["Link"] == '<stun:localhost:3478>; rel="ice-server"'

    status, headers, body = request(port, "POST", PATH, b"sdp offer", **{"Content-Type": "application/sdp"})
    assert status == 201
    assert headers["Location"] == SESSION
    assert headers["Content-Type"] == "application/sdp"
    assert headers["ETag"] == '"ice-1"'
    assert body == b"sdp answer"

    assert request(port, "PATCH", SESSION, b"candidate", **{"If-Match": '"ice-1"'})[0] == 204
    assert request(port, "DELETE", SESSION)[0] == 204
    assert requests == [
        ("OPTIONS", UPSTREAM, b"", None),
        ("POST", UPSTREAM, b"sdp offer", None),
        ("PATCH", f"{UPSTREAM}/session-1", b"candidate", '"ice-1"'),
        ("DELETE", f"{UPSTREAM}/session-1", b"", None),
    ]


def test_whep_relay_does_not_grant_local_media_access_to_other_clients(relay):
    port, requests = relay
    assert request(port, "POST", "/media/camera-local/other/whep")[0] == 404
    assert request(port, "DELETE", f"{SESSION}/more")[0] == 404
    assert request(port, "POST", PATH, Host="192.168.0.20")[0] == 403
    assert request(port, "OPTIONS", PATH, **{"X-Forwarded-For": "192.168.0.2"})[0] == 403
    assert request(port, "POST", PATH, Origin="http://other.example")[0] == 403
    assert requests == []


@pytest.mark.parametrize(
    "relay",
    [("192.168.0.0/24", "192.168.0.35", None, False), ("192.168.0.0/24", "192.168.0.42", None, False)],
    indirect=True,
)
def test_lan_subnet_allows_webui_and_whep_without_login(relay):
    port, requests = relay
    assert request(port, "GET", "/")[0] == 200
    assert request(port, "GET", "/api/monitor")[0] == 200
    for path in ("/api/state", "/api/config"):
        status, _, body = request(port, "GET", path)
        assert status == 200
        assert json.loads(body)["control"] is False
    assert request(port, "POST", "/api/stop")[0] == 403
    assert request(port, "POST", "/api/video/open")[0] == 403
    assert request(port, "OPTIONS", PATH)[0] == 204
    assert request(port, "POST", PATH, b"sdp offer")[0] == 201
    assert request(port, "POST", PATH, Origin="http://other.example")[0] == 403
    assert [item[0] for item in requests] == ["OPTIONS", "POST"]


@pytest.mark.parametrize(
    "relay", [("192.168.0.0/24", "192.168.0.35", PREVIEW, True)], indirect=True
)
def test_lan_control_allows_experiment_actions_and_video(relay):
    port, requests = relay
    for path in ("/api/state", "/api/config"):
        status, _, body = request(port, "GET", path)
        assert status == 200
        assert json.loads(body)["control"] is True

    connection = HTTPConnection("127.0.0.1", port, timeout=3)
    try:
        connection.request("GET", "/events")
        with connection.getresponse() as response:
            assert response.status == 200
            assert json.loads(response.readline().removeprefix(b"data: "))["control"] is True
    finally:
        connection.close()

    _, _, body = request(port, "GET", "/api/monitor")
    assert json.loads(body)["whep_path"] == PREVIEW
    assert request(port, "POST", PREVIEW, b"sdp offer")[0] == 201
    assert requests[0][1] == PREVIEW.removeprefix("/media")

    assert request(port, "POST", "/api/config/reset", Origin="http://other.example")[0] == 403
    assert request(port, "POST", "/api/config/reset", **{"X-Forwarded-For": "192.168.0.35"})[0] == 403
    assert request(port, "POST", "/api/config/reset", Origin=f"http://127.0.0.1:{port}")[0] == 200
    status, _, body = request(port, "POST", "/api/start", json.dumps({"values": {"rows": 6}}))
    assert status == 200
    assert json.loads(body)["config"]["rows"] == 6


@pytest.mark.parametrize(
    "relay",
    [("192.168.0.0/24", "192.168.1.35", None, True), ("invalid-network", "192.168.0.35", None, True)],
    indirect=True,
)
def test_lan_subnet_blocks_outside_clients_and_invalid_configuration(relay):
    port, requests = relay
    assert request(port, "GET", "/")[0] == 403
    assert request(port, "GET", "/api/state")[0] == 403
    assert request(port, "POST", "/api/start", "{}")[0] == 403
    assert request(port, "OPTIONS", PATH)[0] == 403
    assert requests == []


@pytest.mark.parametrize("relay", [("192.168.0.0/24", "192.168.0.35", PREVIEW, False)], indirect=True)
def test_lan_preview_uses_its_own_media_endpoint(relay):
    port, requests = relay
    _, _, body = request(port, "GET", "/api/monitor")
    assert json.loads(body)["whep_path"] == PREVIEW
    assert request(port, "OPTIONS", PATH)[0] == 404
    status, headers, _ = request(port, "POST", PREVIEW, b"sdp offer")
    assert status == 201
    assert headers["Location"] == f"{PREVIEW}/session-1"
    assert requests[0][1] == PREVIEW.removeprefix("/media")


@pytest.mark.parametrize("relay", [("192.168.0.0/24", None, PREVIEW, False)], indirect=True)
def test_local_monitor_keeps_its_original_endpoint_when_lan_preview_is_enabled(relay):
    port, _ = relay
    _, _, body = request(port, "GET", "/api/monitor")
    assert json.loads(body)["whep_path"] == PATH
    assert request(port, "OPTIONS", PATH)[0] == 204
    assert request(port, "OPTIONS", PREVIEW)[0] == 404
