"""Each paradigm's own web UI is served from the root path by the panel."""

from __future__ import annotations

import importlib
import json
import re
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from conftest import StationHarness as Station
from conftest import make_station


@pytest.fixture
def station():
    board = make_station()
    yield board
    board.close()


def _get(station: Station, path: str) -> tuple[int, str, bytes]:
    url = f"http://127.0.0.1:{station.panel.port}{path}"
    with urllib.request.urlopen(url, timeout=5) as response:
        return response.status, response.headers["Content-Type"], response.read()


def test_root_serves_the_vue_app(station: Station) -> None:
    status, content_type, body = _get(station, "/")
    assert status == 200
    assert content_type.startswith("text/html")
    text = body.decode("utf-8")
    assert "BCI MI" in text
    assert "/assets/" in text


def test_assets_have_correct_mime_types(station: Station) -> None:
    _, _, body = _get(station, "/")
    html = body.decode("utf-8")
    assets = re.findall(r"/assets/([^\"']+)", html)
    assert assets, "index.html must reference its bundle"
    for asset in assets:
        status, content_type, payload = _get(station, f"/assets/{asset}")
        assert status == 200 and payload
        if asset.endswith(".js"):
            assert "javascript" in content_type
        elif asset.endswith(".css"):
            assert content_type.startswith("text/css")


def test_missing_asset_and_traversal_are_404(station: Station) -> None:
    for path in ("/assets/nope.js", "/assets/../index.html"):
        with pytest.raises(urllib.error.HTTPError) as info:
            _get(station, path)
        assert info.value.code == 404


def test_legacy_path_is_gone(station: Station) -> None:
    with pytest.raises(urllib.error.HTTPError) as info:
        _get(station, "/legacy")
    assert info.value.code == 404


@pytest.mark.parametrize(
    ("configured", "expected"),
    [
        (None, None),
        ("/media/webgrid/whep", "/media/webgrid/whep"),
        ("/media/camera-local/4015~2E9941/whep", "/media/camera-local/4015~2E9941/whep"),
        ("https://outside.example/webgrid/whep", None),
        ("/media/webgrid/whep?token=test", None),
    ],
)
def test_monitor_path_is_opt_in(monkeypatch, configured, expected) -> None:
    if configured is None:
        monkeypatch.delenv("BCIMI_WEBGRID_WHEP_PATH", raising=False)
    else:
        monkeypatch.setenv("BCIMI_WEBGRID_WHEP_PATH", configured)
    board = make_station()
    try:
        status, _, body = _get(board, "/api/monitor")
        assert status == 200
        assert json.loads(body) == {"whep_path": expected}
    finally:
        board.close()


def test_monitor_route_belongs_to_web_grid(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BCIMI_WEBGRID_WHEP_PATH", "/media/webgrid/whep")
    board = make_station("center_out")
    try:
        with pytest.raises(urllib.error.HTTPError) as info:
            _get(board, "/api/monitor")
        assert info.value.code == 404
    finally:
        board.close()


def test_app_path_redirects_to_root(station: Station) -> None:
    request = urllib.request.Request(f"http://127.0.0.1:{station.panel.port}/app/")
    opener = urllib.request.build_opener(NoRedirect)
    with pytest.raises(urllib.error.HTTPError) as info:
        opener.open(request, timeout=5)
    assert info.value.code == 302
    assert info.value.headers["Location"] == "/"


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def test_each_paradigm_serves_its_own_page(monkeypatch: pytest.MonkeyPatch) -> None:
    from bci_mi_paradigm.paradigms.web_grid.paradigm import WebGridParadigm

    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parent))
    importlib.invalidate_caches()

    # Same backend, different front end: only webui_package changes.
    stub = WebGridParadigm()
    stub.webui_package = "webui_stub"
    station = make_station(stub)
    try:
        _, _, body = _get(station, "/")
        text = body.decode("utf-8")
        assert "Stub UI" in text
        assert "BCI MI" not in text
        # No fallback to the web-grid bundle when the active paradigm has no such asset.
        with pytest.raises(urllib.error.HTTPError) as info:
            _get(station, "/assets/missing-bundle.js")
        assert info.value.code == 404
    finally:
        station.close()
