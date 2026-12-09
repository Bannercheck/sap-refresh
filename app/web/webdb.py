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
SESSION_IDLE = timedelta(hours=8)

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

# Sürüm 1: ilk şema. Yeni geçişler listenin sonuna eklenir.
_MIGRATIONS = [script(_SCHEMA)]


@dataclass(frozen=True)
class User:
    name: str
    locked_until: str | None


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
        with closing(sqlite3.connect(self.path)) as c:
            migrate(c, _MIGRATIONS, self.path.name)

    @contextmanager
    def _tx(self):
        with closing(sqlite3.connect(self.path)) as conn:
            with conn:
                yield conn

    # --- kullanıcılar ---

    def add_user(self, name: str, password_hash: str) -> None:
        try:
            with self._tx() as c:
                c.execute("INSERT INTO users (name, password_hash) VALUES (?, ?)",
                          (name, password_hash))
        except sqlite3.IntegrityError:
            raise ValueError(f"Kullanıcı zaten var: {name}") from None

    def set_password(self, name: str, password_hash: str) -> None:
        """Parolayı değiştirir ve kullanıcının açık oturumlarını siler."""
        with self._tx() as c:
            cur = c.execute("UPDATE users SET password_hash = ? WHERE name = ?",
                            (password_hash, name))
            c.execute("DELETE FROM sessions WHERE user = ?", (name,))
        if cur.rowcount == 0:
            raise KeyError(name)

    def get_password_hash(self, name: str) -> str | None:
        with self._tx() as c:
            row = c.execute("SELECT password_hash FROM users WHERE name = ?", (name,)).fetchone()
        return row[0] if row else None

    def list_users(self) -> list[User]:
        with self._tx() as c:
            rows = c.execute("SELECT name, locked_until FROM users ORDER BY name").fetchall()
        return [User(*r) for r in rows]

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
            row = c.execute("SELECT user, csrf, last_seen FROM sessions WHERE token_hash = ?",
                            (key,)).fetchone()
            if row is None:
                return None
            user, csrf, last_seen = row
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
