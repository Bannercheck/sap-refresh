"""Web veritabanı (SQLite): kullanıcılar, oturumlar ve işlem kaydı.

Zaman her zaman çağırandan gelir (`now`, saat dilimli); kayıtlar UTC ISO 8601 tutulur.
Oturum belirtecinin ham hali saklanmaz, yalnızca sha256 özeti.
"""

import hashlib
import os
import secrets
import sqlite3
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from app.dbschema import migrate, script

MAX_FAILURES = 5
LOCK_DURATION = timedelta(minutes=15)
SESSION_IDLE = timedelta(minutes=30)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    name TEXT PRIMARY KEY,
    password_hash TEXT NOT NULL,
    failures INTEGER NOT NULL DEFAULT 0,
    locked_until TEXT
);
CREATE TABLE IF NOT EXISTS sessions (
    token_hash TEXT PRIMARY KEY,
    user TEXT NOT NULL REFERENCES users(name),
    csrf TEXT NOT NULL,
    last_seen TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    at TEXT NOT NULL,
    user TEXT NOT NULL,
    run_id INTEGER,
    action TEXT NOT NULL,
    detail TEXT NOT NULL DEFAULT ''
);
"""

# Kullanıcı durumu sütunları. Şema sürümü (user_version) ARTIRILMAZ: eski sürüme dönüşte
# (sap-refresh-update --rollback) eski kod veritabanını açabilsin. Eski kod sütun adlarıyla
# okur/yazar ve bu sütunları yok sayar (eklediği kullanıcı aktif, must_change 0 olur). Her
# açılışta eksik olan sütun eklenir (idempotent; yazma kilidiyle).
_USER_COLUMNS = (("active", "INTEGER NOT NULL DEFAULT 1"),
                 ("must_change", "INTEGER NOT NULL DEFAULT 0"),
                 ("last_login", "TEXT"),
                 ("created_at", "TEXT"))


def _missing_user_columns(conn: sqlite3.Connection) -> list[tuple[str, str]]:
    have = {row[1] for row in conn.execute("PRAGMA table_info(users)")}
    return [(n, d) for n, d in _USER_COLUMNS if n not in have]


def _ensure_user_columns(conn: sqlite3.Connection) -> None:
    if not _missing_user_columns(conn):
        return
    saved, conn.isolation_level = conn.isolation_level, None
    try:
        conn.execute("BEGIN IMMEDIATE")
        try:
            for name, decl in _missing_user_columns(conn):  # kilit altında yeniden bakılır
                conn.execute(f"ALTER TABLE users ADD COLUMN {name} {decl}")
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise
    finally:
        conn.isolation_level = saved


def _downgrade_dev_version(conn: sqlite3.Connection) -> None:
    """Geliştirme sırasında kısa süre şema 2 (aynı sütunlar) yazıldı; o dosyalar 1'e iner."""
    if (conn.execute("PRAGMA user_version").fetchone()[0] == 2
            and not _missing_user_columns(conn)):
        conn.execute("PRAGMA user_version = 1")
        conn.commit()


def _reserved_v2(conn) -> None:
    """Şema sürümü 2 AYRILMIŞTIR: geliştirmede kısa süre (yukarıdaki sütunlarla) kullanıldı ve
    _downgrade_dev_version onu 1'e indirir. Sonraki gerçek göç 3 olmalı: listeye önce bu işlevi
    (işlem yapmaz), sonra göçü ekleyin (tests/test_webdb.py denetler)."""


# Sürüm 1: ilk şema. Yeni geçişler listenin sonuna eklenir (sürüm 2 ayrılmış: _reserved_v2).
_MIGRATIONS = [script(_SCHEMA)]

_USER_COLS = "name, locked_until, active, must_change, last_login, created_at"


class LastActiveError(Exception):
    """Son aktif kullanıcı kapatılamaz."""


@dataclass(frozen=True)
class User:
    name: str
    locked_until: str | None
    active: bool = True
    must_change: bool = False
    last_login: str | None = None
    created_at: str | None = None

    @classmethod
    def from_row(cls, row) -> "User":
        name, locked, active, must, last, created = row
        return cls(name, locked, bool(active), bool(must), last, created)


@dataclass(frozen=True)
class AuditRow:
    id: int
    at: str
    user: str
    run_id: int | None
    action: str
    detail: str


def _iso(now: datetime) -> str:
    if now.tzinfo is None:
        raise ValueError("Zaman saat dilimli olmalı (UTC)")
    return now.astimezone(timezone.utc).isoformat()


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


class WebDb:
    def __init__(self, path: Path):
        self.path = Path(path)
        # Oturum özetleri ve parola özetleri: dosya yalnızca sahibine açık (600).
        fd = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            os.fchmod(fd, 0o600)  # var olan dosya da daraltılır
        finally:
            os.close(fd)
        with closing(sqlite3.connect(self.path, timeout=10)) as c:
            _downgrade_dev_version(c)
            migrate(c, _MIGRATIONS, self.path.name)
            _ensure_user_columns(c)

    @contextmanager
    def _tx(self):
        with closing(sqlite3.connect(self.path)) as conn:
            with conn:
                yield conn

    @contextmanager
    def _tx_immediate(self):
        """Yazma kilidi baştan alınan işlem: okuma + yazma arasında yarış olmaz."""
        with closing(sqlite3.connect(self.path, isolation_level=None, timeout=10)) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                yield conn
            except BaseException:
                conn.execute("ROLLBACK")
                raise
            conn.execute("COMMIT")

    # --- kullanıcılar ---

    def add_user(self, name: str, password_hash: str, must_change: bool = False,
                 now: datetime | None = None) -> None:
        created = _iso(now or datetime.now(timezone.utc))
        try:
            with self._tx() as c:
                c.execute("INSERT INTO users (name, password_hash, must_change, created_at)"
                          " VALUES (?, ?, ?, ?)",
                          (name, password_hash, int(must_change), created))
        except sqlite3.IntegrityError:
            raise ValueError(f"Kullanıcı zaten var: {name}") from None

    def set_password(self, name: str, password_hash: str, must_change: bool = False) -> None:
        """Parolayı değiştirir ve kullanıcının açık oturumlarını siler."""
        with self._tx() as c:
            cur = c.execute("UPDATE users SET password_hash = ?, must_change = ? WHERE name = ?",
                            (password_hash, int(must_change), name))
            c.execute("DELETE FROM sessions WHERE user = ?", (name,))
        if cur.rowcount == 0:
            raise KeyError(name)

    def change_own_password(self, name: str, password_hash: str,
                            now: datetime) -> tuple[str, str]:
        """Kullanıcının kendi parola değişimi: tek işlemde parola yazılır, zorunlu değişim
        işareti kalkar, kullanıcının TÜM oturumları silinir ve yeni bir oturum açılır
        (oturum sabitlemeye karşı yeni belirteç). Döner: (oturum belirteci, csrf)."""
        token, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        with self._tx() as c:
            cur = c.execute("UPDATE users SET password_hash = ?, must_change = 0 WHERE name = ?",
                            (password_hash, name))
            if cur.rowcount == 0:
                raise KeyError(name)
            c.execute("DELETE FROM sessions WHERE user = ?", (name,))
            c.execute("INSERT INTO sessions (token_hash, user, csrf, last_seen)"
                      " VALUES (?, ?, ?, ?)", (_token_hash(token), name, csrf, _iso(now)))
        return token, csrf

    def get_user(self, name: str) -> User | None:
        with self._tx() as c:
            row = c.execute(f"SELECT {_USER_COLS} FROM users WHERE name = ?",
                            (name,)).fetchone()
        return User.from_row(row) if row else None

    def set_active(self, name: str, active: bool) -> None:
        """Kapatma, son aktif kullanıcı denetimiyle birlikte yazma kilidi baştan alınmış tek
        işlemde yapılır (eşzamanlı iki kapatma en az bir aktif kullanıcı bırakır); kapatılanın
        oturumları silinir.
        KeyError: kullanıcı yok. LastActiveError: son aktif kullanıcı."""
        with self._tx() as c:
            if active:
                cur = c.execute("UPDATE users SET active = 1 WHERE name = ?", (name,))
                if cur.rowcount == 0:
                    raise KeyError(name)
                return
        with self._tx_immediate() as c:
            cur = c.execute(
                "UPDATE users SET active = 0 WHERE name = ? AND (active = 0 OR"
                " (SELECT COUNT(*) FROM users WHERE active = 1 AND name != ?) > 0)",
                (name, name))
            if cur.rowcount == 0:
                if c.execute("SELECT 1 FROM users WHERE name = ?", (name,)).fetchone() is None:
                    raise KeyError(name)
                raise LastActiveError(name)
            c.execute("DELETE FROM sessions WHERE user = ?", (name,))

    def record_login(self, name: str, now: datetime) -> None:
        with self._tx() as c:
            c.execute("UPDATE users SET last_login = ? WHERE name = ?", (_iso(now), name))

    def get_password_hash(self, name: str) -> str | None:
        with self._tx() as c:
            row = c.execute("SELECT password_hash FROM users WHERE name = ?", (name,)).fetchone()
        return row[0] if row else None

    def list_users(self) -> list[User]:
        with self._tx() as c:
            rows = c.execute(f"SELECT {_USER_COLS} FROM users ORDER BY name").fetchall()
        return [User.from_row(r) for r in rows]

    # --- hatalı giriş ve kilit ---

    def record_failure(self, name: str, now: datetime) -> None:
        """Hata sayacını artırır; MAX_FAILURES'a ulaşınca kilitler ve sayacı sıfırlar."""
        locked_until = _iso(now + LOCK_DURATION)
        with self._tx() as c:
            c.execute("UPDATE users SET failures = failures + 1 WHERE name = ?", (name,))
            c.execute("UPDATE users SET failures = 0, locked_until = ?"
                      " WHERE name = ? AND failures >= ?", (locked_until, name, MAX_FAILURES))

    def clear_failures(self, name: str) -> None:
        with self._tx() as c:
            c.execute("UPDATE users SET failures = 0, locked_until = NULL WHERE name = ?",
                      (name,))

    def is_locked(self, name: str, now: datetime) -> bool:
        with self._tx() as c:
            row = c.execute("SELECT locked_until FROM users WHERE name = ?", (name,)).fetchone()
        if not row or row[0] is None:
            return False
        return datetime.fromisoformat(_iso(now)) < datetime.fromisoformat(row[0])

    # --- oturumlar ---

    def create_session(self, name: str, now: datetime) -> tuple[str, str]:
        """(oturum belirteci, csrf belirteci); veritabanına belirtecin özeti yazılır."""
        token, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        with self._tx() as c:
            c.execute("INSERT INTO sessions (token_hash, user, csrf, last_seen)"
                      " VALUES (?, ?, ?, ?)", (_token_hash(token), name, csrf, _iso(now)))
        return token, csrf

    def get_session(self, token: str, now: datetime,
                    touch: bool = True) -> tuple[str, str] | None:
        """(kullanıcı, csrf); SESSION_IDLE hareketsizlikte silinir ve None. `touch` ise
        erişim son kullanım zamanını günceller (otomatik yoklama oturumu canlı tutmaz)."""
        key, at = _token_hash(token), _iso(now)
        with self._tx() as c:
            row = c.execute("SELECT s.user, s.csrf, s.last_seen, u.active FROM sessions s"
                            " LEFT JOIN users u ON u.name = s.user WHERE s.token_hash = ?",
                            (key,)).fetchone()
            if row is None:
                return None
            user, csrf, last_seen, active = row
            if not active:  # kapalı ya da silinmiş kullanıcının oturumu geçersiz
                c.execute("DELETE FROM sessions WHERE token_hash = ?", (key,))
                return None
            if datetime.fromisoformat(at) - datetime.fromisoformat(last_seen) >= SESSION_IDLE:
                c.execute("DELETE FROM sessions WHERE token_hash = ?", (key,))
                return None
            if touch:
                c.execute("UPDATE sessions SET last_seen = ? WHERE token_hash = ?", (at, key))
        return user, csrf

    def delete_session(self, token: str) -> None:
        with self._tx() as c:
            c.execute("DELETE FROM sessions WHERE token_hash = ?", (_token_hash(token),))

    # --- işlem kaydı ---

    def audit(self, user: str, action: str, run_id: int | None = None, detail: str = "") -> None:
        with self._tx() as c:
            c.execute("INSERT INTO audit (at, user, run_id, action, detail)"
                      " VALUES (?, ?, ?, ?, ?)",
                      (_iso(datetime.now(timezone.utc)), user, run_id, action, detail))

    def audit_rows(self, run_id: int | None = None, limit: int = 200) -> list[AuditRow]:
        """Yeniden eskiye; run_id verilirse yalnızca o çalıştırmanın kayıtları."""
        sql = "SELECT id, at, user, run_id, action, detail FROM audit"
        args: tuple = ()
        if run_id is not None:
            sql += " WHERE run_id = ?"
            args = (run_id,)
        with self._tx() as c:
            rows = c.execute(sql + " ORDER BY id DESC LIMIT ?", (*args, limit)).fetchall()
        return [AuditRow(*r) for r in rows]
