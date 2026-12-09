"""Bağlantı kurulumu: sunucu parmak izi, SSH anahtarı, HANA (hdbuserstore) anahtarı, sınama.

- Aracın kendi known_hosts dosyası (`<data>/known_hosts`) yalnızca kullanıcının onayladığı
  parmak izlerini tutar; onaylanmamış host'a parola ile de anahtarla da bağlanılmaz.
- Parola yalnızca çağrı boyunca bellekte durur: log'a, hata metnine, diske ve komut satırına
  yazılmaz. hdbuserstore parolası pty üzerinden stdin'e yazılır.
- Bağlantı fabrikası (`connect`) ve host anahtarı okuyucu (`get_host_key`) testte enjekte
  edilebilir; varsayılanları asyncssh'tir.
"""

import asyncio
import fcntl
import os
import threading
import re
import shlex
import tempfile
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

import asyncssh

from app.engine.inventory import System
from app.steps.check import STDOUT_LIMIT
from app.steps.hdbsql import build_scalar_command

TIMEOUT = 20
DB_USER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")
HOSTPORT_RE = re.compile(r"^([A-Za-z0-9][A-Za-z0-9.-]{0,252}):([0-9]{1,5})$")
SAPCONTROL_ALL_RUNNING = 3  # GetProcessList: 3 = tüm süreçler çalışıyor (sistem_ayakta adımı)
UNREADABLE = "okunamadı"  # known_hosts'ta host satırı var ama anahtar ayrıştırılamadı
_KNOWN_HOSTS_LOCK = threading.Lock()  # süreç içi; süreçler arası: dosyada fcntl.flock
NOT_TRUSTED = ("{host} için sunucu parmak izi onaylanmadı: önce \"Parmak izini getir\", "
               "sonra \"Onayla\"")


class ConnectError(Exception):
    """Kullanıcıya gösterilecek hata; `manual`: kullanıcının sunucuda kendisinin
    çalıştırabileceği komut (parolasız)."""

    def __init__(self, message: str, manual: str | None = None):
        super().__init__(message)
        self.manual = manual


@dataclass(frozen=True)
class CheckLine:
    name: str
    ok: bool
    text: str


def hana_manual_command(system: System, db_user: str, hostport: str) -> str:
    """Parolasız komut: hdbuserstore parolayı kendisi sorar."""
    return f"hdbuserstore SET {system.hdb_key} {hostport} {db_user}"


def hana_input_errors(db_user: str, hostport: str) -> dict[str, str]:
    """Alan → hata. Katı biçim: kabuğa giden hiçbir özel karakter geçmez."""
    errors = {}
    if not DB_USER_RE.fullmatch(db_user or ""):
        errors["db_user"] = ("Geçersiz DB kullanıcısı: harf ya da _ ile başlar; yalnızca harf, "
                             "rakam ve _ (en çok 64)")
    m = HOSTPORT_RE.fullmatch(hostport or "")
    if not m or not 1 <= int(m.group(2)) <= 65535:
        errors["hostport"] = "Geçersiz host:port: ör. hana01.ornek:30015 (port 1-65535)"
    return errors


def _check_hana_inputs(db_user: str, hostport: str) -> None:
    errors = hana_input_errors(db_user, hostport)
    if errors:
        raise ConnectError("; ".join(errors.values()))


def _head(text: str) -> str:
    return " | ".join(line.strip() for line in str(text or "").splitlines()
                      if line.strip())[:STDOUT_LIMIT]


MIN_SCRUB = 4  # bundan kısa parolada gizleme yanlış eşleşir: uzak çıktı tümüyle bastırılır
HIDDEN = "ayrıntı gizlendi"


def _scrub(text: str, secret: str | None) -> str:
    for s in {secret or "", (secret or "").strip()}:
        if s:
            text = text.replace(s, "***")
    return text


def _clean(text: str, secret: str | None) -> str:
    """Uzaktan gelen metin: önce parola gizlenir (boşlukları kırpılmış hali de), sonra kırpılır.
    Parola MIN_SCRUB'dan kısaysa metin tümüyle bastırılır (boş döner)."""
    if secret is not None and len(secret.strip()) < MIN_SCRUB:
        return ""
    return _head(_scrub(str(text or ""), secret))


def _describe(exc: BaseException, secret: str | None = None) -> str:
    """Kullanıcıya gösterilecek kısa neden. Sabit metinler gizlenmez (kısa parola onları
    bozmasın); sunucudan gelen neden (`reason`) _clean'den geçer."""
    if isinstance(exc, asyncssh.PermissionDenied):
        return "kimlik doğrulama başarısız"
    if isinstance(exc, asyncssh.HostKeyNotVerifiable):
        return "sunucu parmak izi onaylanan kayıtla uyuşmuyor"
    if isinstance(exc, (TimeoutError, asyncio.TimeoutError)):
        return f"{TIMEOUT} sn içinde yanıt gelmedi"
    if isinstance(exc, asyncssh.Error):
        return (_clean(exc.reason, secret) or HIDDEN) if exc.reason else type(exc).__name__
    if isinstance(exc, OSError):
        return f"bağlantı kurulamadı: {exc.strerror or type(exc).__name__}"
    if isinstance(exc, asyncssh.KeyImportError):
        return "anahtar dosyası okunamadı"
    return type(exc).__name__


@dataclass
class Connector:
    known_hosts: Path
    keys_dir: Path
    port: int = 22
    timeout: float = TIMEOUT
    connect: Callable = field(default=asyncssh.connect)
    get_host_key: Callable = field(default=asyncssh.get_server_host_key)

    # --- yardımcılar ---

    def key_path(self, sid: str) -> Path:
        return Path(self.keys_dir) / f"{sid}_ed25519"

    def _entry(self, host: str) -> str:
        return host if self.port == 22 else f"[{host}]:{self.port}"

    def _lines(self) -> list[str]:
        try:
            return Path(self.known_hosts).read_text(encoding="utf-8").splitlines()
        except FileNotFoundError:
            return []

    def is_known(self, host: str) -> bool:
        entry = self._entry(host)
        return any(line.split()[:1] == [entry] for line in self._lines())

    def known_fingerprint(self, host: str) -> str | None:
        entry = self._entry(host)
        for line in self._lines():
            parts = line.split()
            if parts[:1] == [entry] and len(parts) >= 3:
                try:
                    return asyncssh.import_public_key(" ".join(parts[1:3])).get_fingerprint(
                        "sha256")
                except (asyncssh.KeyImportError, ValueError):
                    return None
        return None

    def _run(self, coro, secret: str | None = None, what: str = "Bağlantı"):
        try:
            return asyncio.run(asyncio.wait_for(coro, self.timeout))
        except ConnectError:
            raise
        except (asyncssh.Error, OSError, TimeoutError, asyncio.TimeoutError,
                asyncssh.KeyImportError) as exc:
            # Neden zinciri bağlanmaz: istisna metni hiçbir yere parola taşımasın.
            raise ConnectError(f"{what} başarısız: {_describe(exc, secret)}") from None

    def _require_known(self, host: str) -> None:
        if not self.is_known(host):
            raise ConnectError(NOT_TRUSTED.format(host=host))

    def _opts(self, system: System) -> dict:
        return {"port": self.port, "username": system.ssh_user,
                "known_hosts": str(self.known_hosts), "agent_path": None, "config": [],
                "connect_timeout": self.timeout}

    # --- 1. parmak izi ---

    def _fetch_key(self, host: str):
        return self._run(self.get_host_key(host, self.port), what="Parmak izi alma")

    def fetch_fingerprint(self, host: str) -> str:
        key = self._fetch_key(host)
        if key is None:
            raise ConnectError("Sunucu host anahtarı vermedi")
        return key.get_fingerprint("sha256")

    def _current_key(self, host: str, fingerprint: str):
        key = self._fetch_key(host)
        if key is None or key.get_fingerprint("sha256") != fingerprint:
            raise ConnectError("Sunucunun parmak izi gösterilenden farklı (değişti); yeniden "
                               "getirip karşılaştırın")
        return key

    def _line(self, host: str, key) -> str:
        public = key.export_public_key("openssh").decode().split()[:2]
        return f"{self._entry(host)} {' '.join(public)}"

    def confirm_fingerprint(self, host: str, fingerprint: str) -> None:
        """Gösterilen parmak izi sunucunun şu anki anahtarıyla aynıysa known_hosts'a yazar.
        Host başka bir parmak iziyle kayıtlıysa hata: değişim ayrı akıştır
        (`replace_fingerprint`)."""
        key = self._current_key(host, fingerprint)
        if self.is_known(host):
            known = self.known_fingerprint(host)
            if known == fingerprint:
                return
            raise ConnectError(f"{host} başka bir parmak iziyle kayıtlı ({known or UNREADABLE}); "
                               "Sunucu anahtarı değişti: değiştir akışını kullanın")
        self._append_line(self._line(host, key))

    @contextmanager
    def _locked(self):
        """known_hosts yazımları tek tek: süreç içi kilit + yan dosyada fcntl.flock."""
        path = Path(self.known_hosts)
        path.parent.mkdir(parents=True, exist_ok=True)
        with _KNOWN_HOSTS_LOCK:
            fd = os.open(str(path) + ".lock", os.O_WRONLY | os.O_CREAT, 0o600)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX)
                yield path
            finally:
                os.close(fd)  # kilit de bırakılır

    def _append_line(self, line: str) -> None:
        with self._locked() as path:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            with os.fdopen(fd, "a", encoding="utf-8") as fh:
                os.fchmod(fh.fileno(), 0o600)
                fh.write(line + "\n")

    def _rewrite(self, host: str, new_line: str | None) -> None:
        """known_hosts'u host satırları çıkarılmış (ve varsa yeni satır eklenmiş) olarak atomik
        yeniden yazar (geçici dosya + os.replace, 600); okuma ve yazma aynı kilit altında."""
        with self._locked() as path:
            entry = self._entry(host)
            lines = [line for line in self._lines() if line.split()[:1] != [entry]]
            if new_line:
                lines.append(new_line)
            fd, tmp = tempfile.mkstemp(prefix=".known_hosts.", dir=path.parent)
            try:
                os.fchmod(fd, 0o600)
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    fh.write("".join(f"{line}\n" for line in lines))
                    fh.flush()
                    os.fsync(fh.fileno())
                os.replace(tmp, path)
            except BaseException:
                if os.path.exists(tmp):
                    os.unlink(tmp)
                raise

    def replace_fingerprint(self, host: str, fingerprint: str, old_fingerprint: str) -> None:
        """Sunucu anahtarı değişti: kayıtlı parmak izi `old_fingerprint` ise ve sunucunun şu
        anki anahtarı `fingerprint` ise eski satırı silip yenisini yazar (atomik)."""
        known = self.known_fingerprint(host)
        if known is None and self.is_known(host):
            known = UNREADABLE  # ayrıştırılamayan kayıt da değiştirilebilsin
        if known != old_fingerprint:
            raise ConnectError("Kayıtlı parmak izi gösterilenden farklı; sayfayı yenileyip "
                               "yeniden deneyin")
        key = self._current_key(host, fingerprint)
        self._rewrite(host, self._line(host, key))

    def forget(self, host: str) -> None:
        """Host'un onayını siler (ör. sistemin host'u değişince)."""
        if self.is_known(host):
            self._rewrite(host, None)

    # --- 2. SSH anahtarı ---

    def ensure_key(self, sid: str) -> Path:
        """Yoksa ed25519 çifti üretir: dizin 700, özel anahtar 600, açık anahtar .pub."""
        keys = Path(self.keys_dir)
        keys.mkdir(parents=True, exist_ok=True)
        os.chmod(keys, 0o700)
        path = self.key_path(sid)
        if not path.exists():
            key = asyncssh.generate_private_key("ssh-ed25519", comment=f"sap-refresh {sid}")
            try:
                fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            except FileExistsError:  # eşzamanlı istek üretti: var olanı kullan
                return path
            with os.fdopen(fd, "wb") as fh:
                fh.write(key.export_private_key("openssh"))
            Path(str(path) + ".pub").write_bytes(key.export_public_key("openssh"))
        return path

    def public_key_line(self, sid: str) -> str:
        key = asyncssh.read_private_key(str(self.key_path(sid)))
        return key.export_public_key("openssh").decode().strip()

    def install_key(self, system: System, password: str) -> None:
        """Parola ile bağlanıp açık anahtarı authorized_keys'e ekler (çoğaltmadan), sonra
        anahtarla yeniden bağlanıp `true` çalıştırarak sınar."""
        self._require_known(system.host)
        if not password:
            raise ConnectError("Parola boş olamaz")
        path = self.ensure_key(system.sid)
        pub = shlex.quote(self.public_key_line(system.sid))
        f = "$HOME/.ssh/authorized_keys"
        script = (f'umask 077; mkdir -p "$HOME/.ssh" && chmod 700 "$HOME/.ssh" && '
                  f'touch "{f}" && chmod 600 "{f}" && '
                  f'{{ [ ! -s "{f}" ] || [ -z "$(tail -c 1 "{f}")" ] || echo >> "{f}"; }} && '
                  f'{{ grep -qxF {pub} "{f}" || printf "%s\\n" {pub} >> "{f}"; }}')

        async def add():
            async with self.connect(system.host, password=password, client_keys=None,
                                    preferred_auth="password,keyboard-interactive",
                                    **self._opts(system)) as conn:
                res = await conn.run(f"sh -c {shlex.quote(script)}", check=False)
            if res.exit_status != 0:
                detail = _clean(res.stderr, password)
                raise ConnectError("authorized_keys güncellenemedi: "
                                   f"{detail or f'çıkış kodu {res.exit_status}'}")

        self._run(add(), password, "Parola ile bağlantı")
        self._check_key_login(system, path)

    def _check_key_login(self, system: System, path: Path) -> None:
        async def check():
            async with self.connect(system.host, client_keys=[str(path)], password=None,
                                    preferred_auth="publickey", **self._opts(system)) as conn:
                res = await conn.run("true", check=False)
            if res.exit_status != 0:
                raise ConnectError(f"Anahtarla sınama başarısız (çıkış kodu {res.exit_status})")

        self._run(check(), what="Anahtarla bağlantı")

    def _key_conn(self, system: System):
        self._require_known(system.host)
        path = self.key_path(system.sid)
        if not path.exists():
            raise ConnectError("SSH anahtarı yok: önce \"SSH anahtarını kur\"")
        return self.connect(system.host, client_keys=[str(path)], password=None,
                            preferred_auth="publickey", **self._opts(system))

    # --- 3. HANA anahtarı ---

    def install_hdb_key(self, system: System, db_user: str, hostport: str,
                        password: str) -> None:
        """`hdbuserstore SET <hdb_key> <host:port> <kullanıcı>`; parola pty üzerinden stdin'e.
        Gerçek sistemde doğrulanmadı: başarısızsa hata `manual` komutu taşır."""
        _check_hana_inputs(db_user, hostport)
        self._require_known(system.host)
        if not password:
            raise ConnectError("Parola boş olamaz")
        manual = hana_manual_command(system, db_user, hostport)
        command = " ".join(shlex.quote(x) for x in (
            "hdbuserstore", "SET", system.hdb_key, hostport, db_user))

        async def setkey():
            async with self._key_conn(system) as conn:
                proc = await conn.create_process(f"bash -lc {shlex.quote(command)}",
                                                 term_type="dumb")
                seen, answered = "", 0
                while True:
                    try:
                        chunk = await asyncio.wait_for(proc.stdout.read(1024), self.timeout)
                    except asyncio.TimeoutError:
                        proc.terminate()
                        raise ConnectError("hdbuserstore yanıt vermedi", manual) from None
                    if not chunk:
                        break
                    seen = (seen + chunk)[-4096:]
                    if answered < 2 and "assword" in seen.lower().rsplit("\n", 1)[-1]:
                        proc.stdin.write(password + "\n")
                        answered += 1
                        seen = ""
                result = await proc.wait(check=False)
            out = _clean(seen, password)
            if result.exit_status != 0 or not answered:
                raise ConnectError(
                    f"hdbuserstore başarısız (çıkış kodu {result.exit_status}"
                    f"{', parola sorulmadı' if not answered else ''}){': ' + out if out else ''}",
                    manual)

        try:
            self._run(setkey(), password, "HANA anahtarı kurulumu")
        except ConnectError as exc:
            raise ConnectError(str(exc), exc.manual or manual) from None

    # --- 4. sınama ---

    def test(self, system: System) -> list[CheckLine]:
        sap_cmd = f"sapcontrol -nr {system.instance_no} -function GetProcessList"
        hdb_cmd = build_scalar_command(system.hdb_key, "SELECT 1 FROM DUMMY")

        async def run():
            async with self._key_conn(system) as conn:
                sap = await conn.run(f"bash -lc {shlex.quote(sap_cmd)}", check=False)
                hdb = await conn.run(f"bash -lc {shlex.quote(hdb_cmd)}", check=False)
            return sap, hdb

        sap, hdb = self._run(run(), what="Anahtarla bağlantı")
        lines = []
        ok = sap.exit_status == SAPCONTROL_ALL_RUNNING
        lines.append(CheckLine("sapcontrol", ok, (
            "tüm süreçler çalışıyor (çıkış kodu 3)" if ok else
            f"çıkış kodu {sap.exit_status} (beklenen 3 = tüm süreçler çalışıyor)")
            + (f"; stdout: {_head(sap.stdout)}" if not ok and _head(sap.stdout) else "")))
        first = str(hdb.stdout or "").strip().splitlines()[:1]
        ok = hdb.exit_status == 0 and first == ["1"]
        lines.append(CheckLine("hdbsql", ok, (
            "SELECT 1 FROM DUMMY tamam" if ok else
            f"çıkış kodu {hdb.exit_status}; stdout: {_head(hdb.stdout) or '-'}"
            + (f"; stderr: {_head(hdb.stderr)}" if _head(hdb.stderr) else ""))[:STDOUT_LIMIT]))
        return lines
