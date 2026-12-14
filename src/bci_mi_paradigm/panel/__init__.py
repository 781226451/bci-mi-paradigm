"""Web control panel: enter parameters, start a session, watch it live.

One process, one URL, one paradigm.  The HTTP server runs in a daemon thread;
the main thread waits for a start request, runs the PsychoPy session, and then
waits again, so the page can start another session without restarting anything.
The page itself is the active paradigm's own front end: the panel serves the
files from ``<paradigm>.webui/static`` and never bundles a UI of its own.

Endpoints:

======  ==========================================  ==============================
GET     ``/``                                       the page
GET     ``/events``                                 Server-Sent Events (live state)
GET     ``/api/state``                              full JSON snapshot
GET     ``/api/config``                             form schema, draft values and sources
GET     ``/api/runs/<id>/session-config``           download a run's snapshot
POST    ``/api/start``                              start a run (edits over the draft)
POST    ``/api/stop``                               abort the running session
POST    ``/api/run/streams``                        startup step 2: open the LSL state stream
POST    ``/api/run/enter``                          startup step 3: enter the paradigm
POST    ``/api/devices/validate``                   check a device dialog
POST    ``/api/reward/test``                        send one test reward
POST    ``/api/config/import``                      layer a TOML file over the draft
POST    ``/api/config/reset``                       restore the process configuration
POST    ``/api/config/export?format=...``           download experiment/device/session TOML
======  ==========================================  ==============================

Modules:

``schema``      form groups and device dialogs generated from the declarations
``state``       draft configuration, run queue, live snapshot, ``SessionView``
``server``      HTTP routes, SSE stream and the page asset
``lsl_state``   the LSL state stream publisher
``stream_meta`` the state stream's metadata (``desc``) and its start-time check

The render loop only ever touches in-memory state (lock + dict assignment);
serialisation and socket writes happen in the server threads, so monitoring
never disturbs stimulus timing.
"""

from __future__ import annotations

from .lsl_state import LslStatePublisher
from .schema import form_field_names, form_groups, form_schema
from .server import PanelServer, start_panel
from .state import SessionView, Station

__all__ = [
    "LslStatePublisher",
    "SessionView",
    "Station",
    "form_field_names",
    "form_groups",
    "form_schema",
    "PanelServer", "start_panel",
]
