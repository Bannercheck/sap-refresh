"""İşletim komutları (kurulum ve güncelleme betikleri için): version, busy, backup, rfcsdk.

Ayrıca yol önceliği (bayrak > ortam değişkeni > varsayılan) ve `serve` TLS kuralları.
"""

import argparse
import os
import sqlite3
from contextlib import closing
from pathlib import Path

from app import rfcsdk
from app.service import Paths
from app.version import get_version

ENV_DIRS = {"inventory": ("SAP_REFRESH_INVENTORY", "inventory"),
            "catalog": ("SAP_REFRESH_STEPS", "steps"),
            "data": ("SAP_REFRESH_DATA", "data")}
LOOPBACK = ("127.0.0.1", "localhost", "::1")
DATABASES = ("state.db", "web.db")


class OpsError(Exception):
    pass


def resolve_paths(args) -> Paths:
    values = {}
    for attr, (env, default) in ENV_DIRS.items():
        values[attr] = Path(getattr(args, attr, None) or os.environ.get(env) or default)
    return Paths(**values)


def add_commands(sub) -> None:
    sub.add_parser("version", help="sürümü yazdır")
    sub.add_parser("busy", help="süren adım var mı (çıkış 0: boşta, 1: meşgul)")
    sub.add_parser("backup", help="state.db ve web.db'nin tutarlı kopyası").add_argument(
        "target", help="hedef dizin (yoksa oluşturulur, boş olmalı)")
    sub.add_parser("rfcsdk", help="SAP NW RFC SDK durumu (çıkış 0: kurulu, 1: eksik ya da bozuk)")


def add_tls_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--tls-cert", help="TLS sertifikası (PEM)")
    parser.add_argument("--tls-key", help="TLS özel anahtarı (PEM)")


def tls_options(args) -> dict:
    """uvicorn'a geçecek ssl argümanları; kurallara uymazsa OpsError."""
    cert, key = args.tls_cert, args.tls_key
    if bool(cert) != bool(key):
        raise OpsError("--tls-cert ve --tls-key birlikte verilmeli")
    if args.insecure_cookies and args.host not in LOOPBACK:
        raise OpsError(f"--insecure-cookies yalnızca yerel adreste ({', '.join(LOOPBACK)}) "
                       "kullanılır")
    if args.host not in LOOPBACK and not cert:
        raise OpsError(f"--host {args.host} ağa açık: TLS zorunlu (--tls-cert ve --tls-key); "
                       f"TLS'siz yalnızca {', '.join(LOOPBACK)}")
    if not cert:
        return {}
    for path in (cert, key):
        if not Path(path).is_file():
            raise OpsError(f"TLS dosyası bulunamadı: {path}")
    return {"ssl_certfile": cert, "ssl_keyfile": key}


def _busy(paths: Paths) -> int:
    db = Path(paths.data) / "state.db"
    if not db.exists():
        print("boşta")
        return 0
    with closing(sqlite3.connect(f"file:{db}?mode=ro", uri=True)) as c:
        rows = c.execute("SELECT run_id, step_id, phase FROM steps WHERE status = 'running'"
                         " ORDER BY run_id, seq").fetchall()
    if not rows:
        print("boşta")
        return 0
    for run_id, step_id, phase in rows:
        print(f"meşgul: çalıştırma {run_id}, adım {step_id} ({phase}) çalışıyor")
    return 1


def _backup(paths: Paths, target: Path) -> int:
    if target.exists() and any(target.iterdir()):
        raise OpsError(f"Hedef dizin boş değil: {target}")
    target.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(target, 0o700)
    for name in DATABASES:
        src = Path(paths.data) / name
        if not src.exists():
            print(f"atlandı (yok): {name}")
            continue
        dst = target / name
        os.close(os.open(dst, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
        with closing(sqlite3.connect(f"file:{src}?mode=ro", uri=True)) as s, \
                closing(sqlite3.connect(dst)) as d:
            s.backup(d)
        print(f"yedeklendi: {name} -> {dst}")
    return 0


def _rfcsdk() -> int:
    try:
        st = rfcsdk.detect()
    except Exception as exc:  # detect() fırlatmaz; yine de iz dökümü basılmasın
        st = rfcsdk.failure(exc)
    print(f"RFC SDK: {st.name}" + (f" (sürüm {st.surum})" if st.surum else ""))
    print(f"yol: {st.yol}")
    if st.neden:
        print(f"neden: {st.neden}")
    if st.durum != "kurulu":
        print(f"SDK'yı {rfcsdk.DEFAULT_HOME} altına açın (lib/libsapnwrfc.so) ya da yolu "
              "SAPNWRFC_HOME ile verin (kurulumda: install.sh --rfcsdk <yol>)")
    return 0 if st.durum == "kurulu" else 1


def run(args, paths: Paths) -> int | None:
    """Bu modülün komutuysa çıkış kodu, değilse None."""
    if args.command == "version":
        print(get_version())
        return 0
    if args.command == "busy":
        return _busy(paths)
    if args.command == "backup":
        return _backup(paths, Path(args.target))
    if args.command == "rfcsdk":
        return _rfcsdk()
    return None
