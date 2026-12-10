import sqlite3
import stat
from contextlib import closing
from datetime import datetime, timedelta, timezone

import pytest

from app.web.webdb import AuditRow, WebDb

T0 = datetime(2026, 12, 8, 9, 0, tzinfo=timezone.utc)


@pytest.fixture
def db(tmp_path):
    return WebDb(tmp_path / "web.db")


def test_add_and_list_users(db):
    db.add_user("ayse", "h1")
    db.add_user("ali", "h2")
    assert [(u.name, u.locked_until) for u in db.list_users()] == [("ali", None), ("ayse", None)]
    assert db.get_password_hash("ayse") == "h1"
    assert db.get_password_hash("yok") is None


def test_add_duplicate_raises(db):
    db.add_user("ayse", "h1")
    with pytest.raises(ValueError):
        db.add_user("ayse", "h2")


def test_set_password(db):
    db.add_user("ayse", "h1")
    db.set_password("ayse", "h2")
    assert db.get_password_hash("ayse") == "h2"
    with pytest.raises(KeyError):
        db.set_password("yok", "h")


def test_set_password_deletes_user_sessions(db):
    db.add_user("ayse", "h1")
    db.add_user("ali", "h2")
    t1, _ = db.create_session("ayse", T0)
    t2, _ = db.create_session("ayse", T0)
    other, csrf = db.create_session("ali", T0)
    db.set_password("ayse", "h3")
    assert db.get_session(t1, T0) is None and db.get_session(t2, T0) is None
    assert db.get_session(other, T0) == ("ali", csrf)


def test_db_file_mode_600(tmp_path):
    path = tmp_path / "yeni" / "web.db"
    path.parent.mkdir()
    WebDb(path)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_existing_db_file_mode_tightened(tmp_path):
    path = tmp_path / "web.db"
    path.touch(mode=0o644)
    path.chmod(0o644)
    WebDb(path)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_get_session_without_touch(db):
    db.add_user("ayse", "h")
    token, csrf = db.create_session("ayse", T0)
    assert db.get_session(token, T0 + timedelta(minutes=29), touch=False) == ("ayse", csrf)
    assert db.get_session(token, T0 + timedelta(minutes=30), touch=False) is None


def test_lockout_after_five_failures(db):
    db.add_user("ayse", "h")
    for _ in range(4):
        db.record_failure("ayse", T0)
    assert not db.is_locked("ayse", T0)
    db.record_failure("ayse", T0)
    assert db.is_locked("ayse", T0)
    assert db.is_locked("ayse", T0 + timedelta(minutes=14, seconds=59))
    assert not db.is_locked("ayse", T0 + timedelta(minutes=15))
    assert db.list_users()[0].locked_until == (T0 + timedelta(minutes=15)).isoformat()


def test_clear_failures_resets_counter(db):
    db.add_user("ayse", "h")
    for _ in range(4):
        db.record_failure("ayse", T0)
    db.clear_failures("ayse")
    for _ in range(4):
        db.record_failure("ayse", T0)
    assert not db.is_locked("ayse", T0)


def test_unknown_user_not_locked(db):
    db.record_failure("yok", T0)
    assert not db.is_locked("yok", T0)


def test_naive_time_rejected(db):
    db.add_user("ayse", "h")
    with pytest.raises(ValueError):
        db.record_failure("ayse", datetime(2026, 12, 8))


def test_session_lifecycle(db, tmp_path):
    db.add_user("ayse", "h")
    token, csrf = db.create_session("ayse", T0)
    assert token != csrf and len(token) >= 40
    assert db.get_session(token, T0 + timedelta(minutes=25)) == ("ayse", csrf)
    # erişim son kullanımı günceller: 25 + 25 dk sonra hâlâ geçerli
    assert db.get_session(token, T0 + timedelta(minutes=50)) == ("ayse", csrf)
    assert db.get_session(token, T0 + timedelta(minutes=80)) is None
    assert db.get_session(token, T0 + timedelta(minutes=50)) is None   # süresi dolan silinir
    assert db.get_session("baska", T0) is None


def test_session_delete(db):
    db.add_user("ayse", "h")
    token, _ = db.create_session("ayse", T0)
    db.delete_session(token)
    assert db.get_session(token, T0) is None


def test_raw_token_not_stored(db, tmp_path):
    db.add_user("ayse", "h")
    token, _ = db.create_session("ayse", T0)
    raw = (tmp_path / "web.db").read_bytes()
    assert token.encode() not in raw
    with closing(sqlite3.connect(tmp_path / "web.db")) as conn:
        dump = "\n".join(conn.iterdump())
    assert token not in dump


def test_audit_order_and_filter(db):
    db.audit("ayse", "start", run_id=1)
    db.audit("ali", "login")
    db.audit("ayse", "skip", run_id=1, detail="gerekçe")
    db.audit("ali", "start", run_id=2)
    rows = db.audit_rows()
    assert [r.action for r in rows] == ["start", "skip", "login", "start"]
    assert [r.run_id for r in rows] == [2, 1, None, 1]
    run1 = db.audit_rows(run_id=1)
    assert [(r.user, r.action, r.detail) for r in run1] == [("ayse", "skip", "gerekçe"),
                                                           ("ayse", "start", "")]
    assert isinstance(run1[0], AuditRow)
    assert datetime.fromisoformat(run1[0].at).tzinfo is not None
    assert len(db.audit_rows(limit=2)) == 2


def test_schema_version_2_reserved():
    """Şema 2 geliştirmede kullanıldı (aynı sütunlar); sonraki gerçek göç 3 olmalı."""
    from app.web import webdb
    assert len(webdb._MIGRATIONS) == 1 or webdb._MIGRATIONS[1] is webdb._reserved_v2
    webdb._reserved_v2(None)  # işlem yapmaz
