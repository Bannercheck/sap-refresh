"""Komut çalıştırıcılar: gerçek sistem için SSHRunner, testler için FakeRunner."""

import asyncio
import shlex
from dataclasses import dataclass
from typing import Callable, Protocol

import asyncssh

from app.engine.inventory import System


@dataclass(frozen=True)
class CommandResult:
    exit_code: int
    stdout: str = ""
    stderr: str = ""


class Runner(Protocol):
    def run(self, command: str, *, stdin: str | None = None) -> CommandResult: ...


class FakeRunner:
    """Ağa çıkmaz; her çağrıyı kaydeder ve sonucu responder'dan alır."""

    def __init__(self, responder: Callable[[str, str | None], CommandResult]):
        self._responder = responder
        self.calls: list[tuple[str, str | None]] = []

    def run(self, command: str, *, stdin: str | None = None) -> CommandResult:
        self.calls.append((command, stdin))
        return self._responder(command, stdin)


class SSHRunner:
    """Gerçek sisteme bağlanan tek çalıştırıcı. known_hosts denetimi açık kalır."""

    def __init__(self, system: System):
        self._system = system

    def run(self, command: str, *, stdin: str | None = None) -> CommandResult:
        return asyncio.run(self._run(command, stdin))

    async def _run(self, command: str, stdin: str | None) -> CommandResult:
        # bash -lc: sidadm oturum ortamı (SAPSYSTEMNAME vb.) yüklensin.
        async with asyncssh.connect(
            self._system.host,
            username=self._system.ssh_user,
            client_keys=[self._system.ssh_key],
        ) as conn:
            result = await conn.run(
                f"bash -lc {shlex.quote(command)}", input=stdin, check=False
            )
        exit_code = result.exit_status if result.exit_status is not None else -1
        return CommandResult(
            exit_code=exit_code,
            stdout=str(result.stdout or ""),
            stderr=str(result.stderr or ""),
        )
