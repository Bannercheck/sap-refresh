from datetime import datetime, timedelta, timezone

import pytest

from app.web.auth import authenticate, hash_password, verify_password
from app.web.webdb import WebDb

T0 = datetime(2026, 12, 8, 9, 0, tzinfo=timezone.utc)
PW = "dogru-parola-123"


def test_hash_format():
    h = hash_password(PW)
    kind, salt, digest = h.split("$")
    assert kind == "scrypt" and len(bytes.fromhex(salt)) == 16 and bytes.fromhex(digest)
    assert PW not in h


def test_verify():
    h = hash_password(PW)
    assert verify_password(PW, h)
    assert not verify_password("yanlis-parola-1", h)


def test_same_password_two_hashes():
    assert hash_password(PW) != hash_password(PW)


@pytest.mark.parametrize("stored", ["", "scrypt$zz$00", "md5$00$00", "scrypt$00", "x$y$z$w"])
def test_verify_malformed(stored):
    assert not verify_password(PW, stored)


@pytest.fixture
def db(tmp_path):
    d = WebDb(tmp_path / "web.db")
    d.add_user("ayse", hash_password(PW))
    return d


def test_authenticate(db):
    assert authenticate(db, "ayse", PW, T0)
    assert not authenticate(db, "ayse", "yanlis", T0)
    assert not authenticate(db, "yok", PW, T0)


def test_authenticate_locked_even_with_right_password(db):
    for _ in range(5):
        assert not authenticate(db, "ayse", "yanlis", T0)
    assert db.is_locked("ayse", T0)
    assert not authenticate(db, "ayse", PW, T0 + timedelta(minutes=1))
    assert authenticate(db, "ayse", PW, T0 + timedelta(minutes=15))


def test_authenticate_success_resets_failures(db):
    for _ in range(4):
        authenticate(db, "ayse", "yanlis", T0)
    assert authenticate(db, "ayse", PW, T0)
    for _ in range(4):
        authenticate(db, "ayse", "yanlis", T0)
    assert not db.is_locked("ayse", T0)
