"""SQLite şema sürümü (`PRAGMA user_version`) ve sıralı geçişler.

`migrations[i]` veritabanını i sürümünden i+1 sürümüne taşır. Sürüm 0 (eski, sürümsüz
veritabanı ya da yeni dosya) için ilk geçiş `CREATE TABLE IF NOT EXISTS` kullandığından var
olan tablolar korunur.
"""

import sqlite3
from typing import Callable, Sequence

Migration = Callable[[sqlite3.Connection], None]


class SchemaError(Exception):
    pass


def migrate(conn: sqlite3.Connection, migrations: Sequence[Migration], name: str) -> None:
    """Eksik geçişleri sırayla, her birini kendi işleminde çalıştırır."""
    current = conn.execute("PRAGMA user_version").fetchone()[0]
    target = len(migrations)
    if current > target:
        raise SchemaError(f"{name}: veritabanı daha yeni bir sürümle oluşturulmuş "
                          f"(şema {current}, bu sürüm en çok {target}); "
                          "uygulamayı güncelleyin ya da yedekten geri dönün")
    saved, conn.isolation_level = conn.isolation_level, None  # BEGIN/COMMIT elle
    try:
        _apply(conn, migrations, current, target)
    finally:
        conn.isolation_level = saved


def _apply(conn, migrations, current: int, target: int) -> None:
    for version in range(current, target):
        try:
            conn.execute("BEGIN")
            migrations[version](conn)
            conn.execute(f"PRAGMA user_version = {version + 1}")
            conn.execute("COMMIT")
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise


def script(sql: str) -> Migration:
    """executescript işlemi kendiliğinden tamamlar; ifadeleri tek tek çalıştırır."""
    statements = [s.strip() for s in sql.split(";") if s.strip()]

    def run(conn: sqlite3.Connection) -> None:
        for statement in statements:
            conn.execute(statement)
    return run
