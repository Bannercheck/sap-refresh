"""Adım türü → işleyici kaydı."""

from app.engine.handler import Handler
from app.steps.capture import CaptureHandler
from app.steps.check import CheckHandler
from app.steps.manual import ManualHandler
from app.steps.r3trans import ExportHandler, ImportHandler
from app.steps.snapshot import SnapshotHandler

HANDLERS: dict[str, Handler] = {"snapshot": SnapshotHandler(), "export": ExportHandler(),
    "import": ImportHandler(), "manual": ManualHandler(), "check": CheckHandler(),
    "capture": CaptureHandler()}
