"""Parola özeti (scrypt) ve kimlik doğrulama. Parola hiçbir yerde düz saklanmaz."""

import functools
import hashlib
import hmac
import secrets
from datetime import datetime

from app.web.webdb import WebDb

_N, _R, _P = 2**14, 8, 1
_SALT_BYTES = 16


def _digest(password: str, salt: bytes) -> bytes:
    return hashlib.scrypt(password.encode("utf-8"), salt=salt, n=_N, r=_R, p=_P)


def hash_password(password: str) -> str:
    """"scrypt$<tuz hex>$<özet hex>"; her çağrıda yeni rastgele tuz."""
    salt = secrets.token_bytes(_SALT_BYTES)
    return f"scrypt${salt.hex()}${_digest(password, salt).hex()}"


def verify_password(password: str, stored: str) -> bool:
    """Sabit zamanlı karşılaştırma; bozuk kayıt False."""
    try:
        kind, salt_hex, digest_hex = stored.split("$")
        salt, digest = bytes.fromhex(salt_hex), bytes.fromhex(digest_hex)
    except ValueError:
        return False
    if kind != "scrypt" or not salt or not digest:
        return False
    return hmac.compare_digest(_digest(password, salt), digest)


@functools.cache
def _dummy_hash() -> str:
    return hash_password(secrets.token_urlsafe(16))


def authenticate(db: WebDb, name: str, password: str, now: datetime) -> bool:
    """Doğru parola, açık (aktif) ve kilitsiz hesap → True ve hata sayacı sıfırlanır.
    Kullanıcı yoksa da özet hesaplanır (zamanlama farkı vermemek için). Kapalı hesapta da
    özet hesaplanır, hata sayılmaz; çağıran her ret için aynı genel mesajı gösterir."""
    stored = db.get_password_hash(name)
    if stored is None:
        verify_password(password, _dummy_hash())
        return False
    ok = verify_password(password, stored)
    if db.is_locked(name, now):
        return False
    user = db.get_user(name)
    if user is None or not user.active:
        return False
    if ok:
        db.clear_failures(name)
        return True
    db.record_failure(name, now)
    return False
