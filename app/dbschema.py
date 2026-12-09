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


def _check(current: int, target: int, name: str) -> None:
    if current > target:
        raise SchemaError(f"{name}: veritabanı daha yeni bir sürümle oluşturulmuş "
                          f"(şema {current}, bu sürüm en çok {target}); "
                          "uygulamayı güncelleyin ya da yedekten geri dönün")


def migrate(conn: sqlite3.Connection, migrations: Sequence[Migration], name: str) -> None:
    """Eksik geçişleri sırayla, her birini kendi `BEGIN IMMEDIATE` işleminde çalıştırır.

    Sürüm, yazma kilidi alındıktan sonra işlem içinde yeniden okunur: eşzamanlı iki açılış
    aynı geçişi iki kez uygulamaz (ikincisi kilidi bekler, sonra güncel sürümü görür)."""
    target = len(migrations)
    current = conn.execute("PRAGMA user_version").fetchone()[0]
    _check(current, target, name)
    if current == target:
        return
    saved, conn.isolation_level = conn.isolation_level, None  # BEGIN/COMMIT elle
    try:
        while _apply_next(conn, migrations, target, name):
            pass
    finally:
        conn.isolation_level = saved


def _apply_next(conn, migrations, target: int, name: str) -> bool:
    """Bir sonraki geçişi uygular; yapılacak geçiş kalmadıysa False."""
    try:
        conn.execute("BEGIN IMMEDIATE")
        current = conn.execute("PRAGMA user_version").fetchone()[0]
        _check(current, target, name)
        if current == target:
            conn.execute("COMMIT")
            return False
        migrations[current](conn)
        conn.execute(f"PRAGMA user_version = {current + 1}")
        conn.execute("COMMIT")
        return True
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
