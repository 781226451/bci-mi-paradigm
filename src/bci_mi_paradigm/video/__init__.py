"""Everything that talks to the local camera-service.

The package is the boundary between the paradigm framework and Basler camera
services:

* :mod:`.client` owns HTTP transport, authentication and error translation;
* :mod:`.preview` opens the selected camera and tracks its WebRTC preview path;
* :mod:`.recording` owns the session recording lifecycle.

Callers outside this package should import the public names exported here.
"""

from .client import (
    CameraService,
    CameraServiceError,
    CameraServiceIndeterminate,
    CameraServiceInvalidResponse,
    CameraServiceRejected,
    CameraServiceUnavailable,
    list_cameras,
)
from .preview import CameraPreview
from .recording import record_session_video

__all__ = [
    "CameraPreview",
    "CameraService",
    "CameraServiceError",
    "CameraServiceIndeterminate",
    "CameraServiceInvalidResponse",
    "CameraServiceRejected",
    "CameraServiceUnavailable",
    "list_cameras",
    "record_session_video",
]
