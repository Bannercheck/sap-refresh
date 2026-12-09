"""Capture adımı: bir komutun stdout'unu satır satır kaydeder, öncesi/sonrası farkını çıkarır.

Dosya düzeni snapshot ile aynıdır; tablo adı sabit OUTPUT, tek kolon LINE. Böylece diff komutu
ve fark ekranı capture adımlarında da değişmeden çalışır.
"""

from app.engine.handler import Ctx
from app.steps.check import CommandTemplateError, render_command
from app.steps.snapshot import SnapshotHandler, StepFailed, failure_detail

TABLE = "OUTPUT"
COLUMN = "LINE"


class CaptureHandler(SnapshotHandler):
    writes = False

    def commands(self, ctx: Ctx) -> list[str]:
        try:
            return [render_command(ctx)]
        except CommandTemplateError:
            return []

    def _names(self, ctx: Ctx) -> list[str]:
        return [TABLE]

    def _read(self, ctx: Ctx) -> list[tuple[str, list[str], dict]]:
        try:
            command = render_command(ctx)
        except CommandTemplateError as exc:
            raise StepFailed(str(exc)) from exc
        result = ctx.runner.run(command)
        if result.exit_code != 0:
            raise StepFailed(
                f"{TABLE}: komut hatası (çıkış kodu {result.exit_code}): {failure_detail(result)}")
        rows = [{COLUMN: line} for line in result.stdout.splitlines()]
        return [(TABLE, [], {"columns": [COLUMN], "rows": rows})]
