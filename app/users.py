"""Web kullanıcıları: parola kuralı (komut satırı ve web aynı işlevi kullanır), ekleme,
parola sıfırlama, kendi parolasını değiştirme, kapatma/açma ve kilit açma.

Parola hiçbir zaman döndürülmez, hata mesajına ya da işlem kaydına yazılmaz.
"""

import math
import re
from datetime import datetime

from app.web.auth import authenticate, hash_password
from app.web.webdb import LastActiveError, User, WebDb

USER_RE = re.compile(r"^[a-z0-9_.-]{2,32}$")
MIN_PASSWORD = 12
NAME_RULE = "küçük harf, rakam, _ . - (2-32 karakter)"
STATUS_NAMES = {"active": "Aktif", "disabled": "Kapalı", "locked": "Kilitli"}


class UserError(Exception):
    """İşlem yapılamaz (kullanıcı yok, kendini kapatma, son aktif kullanıcı)."""


class FormError(Exception):
    """Alan bazında hatalar: {alan: mesaj}."""

    def __init__(self, errors: dict[str, str]):
        super().__init__("; ".join(errors.values()))
        self.errors = errors


def password_problem(name: str, password: str, current: str | None = None) -> str | None:
    """Parola kuralı; uygunsa None. `current`: değiştirilen (geçici ya da eski) parola."""
    if len(password) < MIN_PASSWORD:
        return f"Parola en az {MIN_PASSWORD} karakter olmalı"
    if password.casefold() == name.casefold():
        return "Parola kullanıcı adıyla aynı olamaz"
    if current is not None and password == current:
        return "Yeni parola eski parolayla aynı olamaz"
    return None


def name_problem(name: str) -> str | None:
    if not USER_RE.fullmatch(name):
        return f"Geçersiz kullanıcı adı: {NAME_RULE}"
    return None


def status(user: User, now: datetime) -> str:
    """active | disabled | locked. Kilit: locked_until şimdiden sonra."""
    if not user.active:
        return "disabled"
    if user.locked_until and datetime.fromisoformat(user.locked_until) > now:
        return "locked"
    return "active"


def _passwords(name: str, pw: str, pw2: str, field: str = "password",
               field2: str = "password2", current: str | None = None) -> dict[str, str]:
    errors = {}
    problem = password_problem(name, pw, current)
    if problem:
        errors[field] = problem
    if pw != pw2:
        errors[field2] = "Parolalar eşleşmiyor"
    return errors


def add_user(db: WebDb, name: str, password: str, password2: str, now: datetime) -> None:
    """Web'den ekleme: geçici parola; ilk girişte değiştirmek zorunlu."""
    errors = {}
    problem = name_problem(name)
    if problem:
        errors["name"] = problem
    elif db.get_user(name) is not None:
        errors["name"] = f"Kullanıcı zaten var: {name}"
    errors.update(_passwords(name, password, password2))
    if errors:
        raise FormError(errors)
    try:
        db.add_user(name, hash_password(password), must_change=True, now=now)
    except ValueError:
        raise FormError({"name": f"Kullanıcı zaten var: {name}"}) from None


def _existing(db: WebDb, name: str) -> User:
    user = db.get_user(name)
    if user is None:
        raise UserError(f"Kullanıcı yok: {name}")
    return user


def reset_password(db: WebDb, actor: str, name: str, password: str, password2: str) -> None:
    """Geçici parola verir; kullanıcının oturumları kapanır, kilidi ve hata sayacı
    sıfırlanır, ilk girişte değiştirir."""
    _existing(db, name)
    if actor == name:
        raise UserError("Kendi parolanızı Parolamı değiştir sayfasından değiştirin")
    errors = _passwords(name, password, password2)
    if errors:
        raise FormError(errors)
    db.set_password(name, hash_password(password), must_change=True)
    db.clear_failures(name)  # kilit ve hata sayacı da sıfırlanır


def locked_message(db: WebDb, name: str, now: datetime) -> str | None:
    """Oturumu açık kullanıcıya (giriş sayfasında değil) açık kilit iletisi; kilitsizse None."""
    user = db.get_user(name)
    if not user or not user.locked_until:
        return None
    left = (datetime.fromisoformat(user.locked_until) - now).total_seconds()
    if left <= 0:
        return None
    return (f"Hesap hatalı denemeler nedeniyle kilitli; {math.ceil(left / 60)} dk sonra "
            "yeniden deneyin")


def verify_current(db: WebDb, name: str, password: str, now: datetime) -> str | None:
    """Oturumu açık kullanıcının parolasını doğrular (yanlışı kilit sayacına işler).
    Uygunsa None; değilse gösterilecek ileti (kilitliyse açıkça kilit ve kalan süre)."""
    if authenticate(db, name, password, now):
        return None
    return locked_message(db, name, now) or "Mevcut parola hatalı"


def change_password(db: WebDb, name: str, current: str, new: str, new2: str,
                    now: datetime) -> tuple[str, str]:
    """Kendi parolası: mevcut parola doğrulanır (yanlışsa hesap kilidi sayacına işler).
    Diğer oturumlar kapanır; yeni oturum (belirteç, csrf) döner."""
    errors = _passwords(name, new, new2, "new", "new2", current=current)
    problem = verify_current(db, name, current, now)
    if problem:
        errors = {"current": problem, **errors}
    if errors:
        raise FormError(errors)
    return db.change_own_password(name, hash_password(new), now)


def set_active(db: WebDb, actor: str | None, name: str, active: bool) -> None:
    """Kapat/aç. Kimse kendini kapatamaz; son aktif kullanıcı kapatılamaz."""
    if not active and actor == name:
        raise UserError("Kendinizi kapatamazsınız")
    try:
        db.set_active(name, active)
    except KeyError:
        raise UserError(f"Kullanıcı yok: {name}") from None
    except LastActiveError:
        raise UserError(f"{name} son aktif kullanıcı; kapatılamaz") from None


def unlock(db: WebDb, name: str) -> None:
    _existing(db, name)
    db.clear_failures(name)
