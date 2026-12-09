"""Testler için yerel asyncssh sunucusu: rastgele port, parola ve authorized_keys doğrulaması,
gelen komutları kaydeder. Kabuk komutları geçici HOME ile yerelde çalıştırılır; sapcontrol,
hdbsql ve hdbuserstore sahte yanıtlanır.
"""

import asyncio
import os
import subprocess
import threading
from pathlib import Path

import asyncssh

USER = "xyzadm"
PASSWORD = "Dogru-Parola-42!"


class FakeServer:
    def __init__(self, home: Path):
        self.home = home
        self.commands: list[str] = []
        self.ptys: list[bool] = []
        self.stdin: list[str] = []
        self.password_logins = 0
        self.key_logins = 0
        self.hdbuserstore_exit = 0
        self.sapcontrol_exit = 3
        self.hdbsql_out = "1\n"
        self.host_key = asyncssh.generate_private_key("ssh-ed25519")
        self.loop = asyncio.new_event_loop()
        self.port = 0
        self._ready = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True, name="fake-ssh")

    # --- sunucu davranışı ---

    def _server(self):
        fake = self

        class Server(asyncssh.SSHServer):
            def begin_auth(self, username):
                return True

            def password_auth_supported(self):
                return True

            def validate_password(self, username, password):
                ok = username == USER and password == PASSWORD
                fake.password_logins += ok
                return ok

            def public_key_auth_supported(self):
                return True

            def validate_public_key(self, username, key):
                path = fake.home / ".ssh" / "authorized_keys"
                if username != USER or not path.exists():
                    return False
                keys = asyncssh.import_authorized_keys(path.read_text())
                ok = keys.validate(key, "127.0.0.1", "127.0.0.1") is not None
                fake.key_logins += ok
                return ok

        return Server()

    async def _process(self, process):
        cmd = process.command or ""
        self.commands.append(cmd)
        self.ptys.append(process.get_terminal_type() is not None)
        if "hdbuserstore" in cmd:
            process.stdout.write("Password: ")
            line = await process.stdin.readline()
            self.stdin.append(line)
            process.stdout.write("\r\n")
            process.exit(self.hdbuserstore_exit)
            return
        if "sapcontrol" in cmd:
            process.stdout.write("GetProcessList\nOK\nname, description, dispstatus\n")
            process.exit(self.sapcontrol_exit)
            return
        if "hdbsql" in cmd:
            process.stdout.write(self.hdbsql_out)
            process.exit(0)
            return
        env = {"HOME": str(self.home), "PATH": os.environ.get("PATH", "/usr/bin:/bin")}
        res = await asyncio.to_thread(subprocess.run, ["sh", "-c", cmd], env=env,
                                      capture_output=True, text=True, cwd=self.home)
        process.stdout.write(res.stdout)
        process.stderr.write(res.stderr)
        process.exit(res.returncode)

    # --- yaşam döngüsü ---

    def _run(self):
        asyncio.set_event_loop(self.loop)

        async def start():
            self._acceptor = await asyncssh.listen(
                "127.0.0.1", 0, server_host_keys=[self.host_key],
                server_factory=self._server, process_factory=self._process,
                line_editor=False)
            self.port = self._acceptor.sockets[0].getsockname()[1]
            self._ready.set()

        self.loop.run_until_complete(start())
        self.loop.run_forever()

    def start(self) -> "FakeServer":
        self._thread.start()
        assert self._ready.wait(10)
        return self

    def stop(self) -> None:
        async def close():
            self._acceptor.close()
            await self._acceptor.wait_closed()

        asyncio.run_coroutine_threadsafe(close(), self.loop).result(10)
        self.loop.call_soon_threadsafe(self.loop.stop)
        self._thread.join(10)

    @property
    def fingerprint(self) -> str:
        return self.host_key.get_fingerprint("sha256")

    @property
    def authorized_keys(self) -> Path:
        return self.home / ".ssh" / "authorized_keys"
