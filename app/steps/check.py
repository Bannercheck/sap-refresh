"""Kontrol adımı: bir komutu çalıştırır, çıkış kodunu ve isteğe bağlı olarak stdout'u doğrular."""

import re

from app.engine.handler import Ctx, StepResult

STDOUT_LIMIT = 500


class CommandTemplateError(Exception):
    pass


def render_command(ctx: Ctx) -> str:
    """params.command şablonunu sistem değerleriyle doldurur ({sid} {instance_no} {schema}
    {client} {hdb_key}); check ve capture adımları kullanır."""
    template = ctx.step.params.get("command")
    if not isinstance(template, str) or not template.strip():
        raise CommandTemplateError(f"{ctx.step.type} adımında 'command' eksik")
    s = ctx.system
    try:
        return template.format(
            sid=s.sid, instance_no=s.instance_no, schema=s.schema,
            client=s.client, hdb_key=s.hdb_key,
        )
    except KeyError as exc:
        raise CommandTemplateError(f"komutta bilinmeyen yer tutucu: {{{exc.args[0]}}}") from exc
    except (IndexError, ValueError, AttributeError) as exc:
        raise CommandTemplateError(f"komut şablonu geçersiz: {exc}") from exc


class CheckHandler:
    writes = False

    def commands(self, ctx: Ctx) -> list[str]:
        try:
            return [render_command(ctx)]
        except CommandTemplateError:
            return []

    def run(self, ctx: Ctx) -> StepResult:
        try:
            command = render_command(ctx)
        except CommandTemplateError as exc:
            return StepResult("failed", str(exc))
        params = ctx.step.params
        expect_exit = params.get("expect_exit", 0)
        expect_regex = params.get("expect_regex")

        res = ctx.runner.run(command)
        head = res.stdout[:STDOUT_LIMIT]
        if res.exit_code != expect_exit:
            return StepResult(
                "failed",
                f"beklenen çıkış kodu {expect_exit}, gelen {res.exit_code}; stdout: {head}",
            )
        if expect_regex is not None:
            try:
                matched = re.search(expect_regex, res.stdout)
            except (re.error, TypeError) as exc:
                return StepResult("failed", f"expect_regex geçersiz: {exc}")
            if matched is None:
                return StepResult(
                    "failed",
                    f"stdout beklenen ifadeyle eşleşmedi: {expect_regex}; "
                    f"çıkış kodu {res.exit_code}; stdout: {head}",
                )
        return StepResult("ok", f"kontrol başarılı (çıkış kodu {res.exit_code})")
