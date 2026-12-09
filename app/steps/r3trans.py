"""R3trans adımları: tabloları uzak sistemde dosyaya export eder, sonra geri import eder."""

import posixpath
import re
import shlex
from dataclasses import dataclass

from app.engine.handler import Ctx, StepResult

NAME_RE = re.compile(r"^[a-z0-9_]+$")
OK_CODES = (0, 4)


@dataclass(frozen=True)
class _Paths:
    dir: str
    dat: str
    ctl: str
    log: str


def _paths(ctx: Ctx, name: str, kind: str) -> _Paths:
    d = posixpath.join(ctx.system.work_dir, str(ctx.run_id))
    return _Paths(
        dir=d,
        dat=posixpath.join(d, f"{name}.dat"),
        ctl=posixpath.join(d, f"{name}_{kind}.ctl"),
        log=posixpath.join(d, f"{name}_{kind}.log"),
    )


def _valid_name(ctx: Ctx) -> str | None:
    name = ctx.step.params.get("name")
    if isinstance(name, str) and NAME_RE.fullmatch(name):
        return name
    return None


def _invalid_name(ctx: Ctx) -> StepResult:
    return StepResult("failed", f"geçersiz dosya adı: {ctx.step.params.get('name')!r} (izin verilen: a-z 0-9 _)")


def _mkdir(p: _Paths) -> str:
    return f"mkdir -p {shlex.quote(p.dir)}"


def _cat(p: _Paths) -> str:
    return f"cat > {shlex.quote(p.ctl)}"


def _r3trans(p: _Paths) -> str:
    return f"R3trans -w {shlex.quote(p.log)} {shlex.quote(p.ctl)}"


def _test_dat(p: _Paths) -> str:
    return f"test -s {shlex.quote(p.dat)}"


def _run_r3trans(ctx: Ctx, p: _Paths, control: str) -> StepResult:
    """Dizini açar, kontrol dosyasını yazar, R3trans'ı çalıştırır ve çıkış kodunu yorumlar."""
    for command, stdin in ((_mkdir(p), None), (_cat(p), control)):
        res = ctx.runner.run(command, stdin=stdin)
        if res.exit_code != 0:
            detail = (res.stderr or res.stdout).strip()
            return StepResult("failed", f"komut başarısız ({res.exit_code}): {command}: {detail}")
    res = ctx.runner.run(_r3trans(p))
    if res.exit_code == 0:
        return StepResult("ok", "R3trans tamamlandı")
    if res.exit_code == 4:
        return StepResult("ok", "R3trans uyarılarla tamamlandı (çıkış kodu 4)")
    tail = ctx.runner.run(f"tail -n 20 {shlex.quote(p.log)}")
    return StepResult(
        "failed",
        f"R3trans hatası (çıkış kodu {res.exit_code}); log son satırlar:\n{tail.stdout.rstrip()}",
    )


class ExportHandler:
    writes = True  # uzak dosya sistemine yazar: SID koruması her adımda çalışır

    @staticmethod
    def _control(ctx: Ctx, p: _Paths) -> str:
        lines = ["export", f"client = {ctx.system.client}", f"file = '{p.dat}'"]
        lines += [f"select * from {t}" for t in ctx.step.params.get("tables", [])]
        return "\n".join(lines) + "\n"

    def commands(self, ctx: Ctx) -> list[str]:
        name = _valid_name(ctx)
        if name is None:
            return []
        p = _paths(ctx, name, "exp")
        return [_mkdir(p), _cat(p), _r3trans(p)]

    def run(self, ctx: Ctx) -> StepResult:
        name = _valid_name(ctx)
        if name is None:
            return _invalid_name(ctx)
        p = _paths(ctx, name, "exp")
        return _run_r3trans(ctx, p, self._control(ctx, p))


class ImportHandler:
    writes = True

    def commands(self, ctx: Ctx) -> list[str]:
        name = _valid_name(ctx)
        if name is None:
            return []
        p = _paths(ctx, name, "imp")
        return [_test_dat(p), _mkdir(p), _cat(p), _r3trans(p)]

    def run(self, ctx: Ctx) -> StepResult:
        name = _valid_name(ctx)
        if name is None:
            return _invalid_name(ctx)
        p = _paths(ctx, name, "imp")
        if ctx.runner.run(_test_dat(p)).exit_code != 0:
            return StepResult("failed", f"export dosyası yok: {p.dat}")
        return _run_r3trans(ctx, p, f"import\nfile = '{p.dat}'\n")
