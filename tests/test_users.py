"""Kullanıcı yönetimi: göç, parola kuralı, kapatma korumaları, kilit, oturumlar, CLI."""

import sqlite3
import threading
from contextlib import closing
from datetime import datetime, timedelta, timezone

import pytest

from app import users
from app.cli import main
from app.web.auth import authenticate, hash_password, verify_password
from app.web.webdb import SESSION_IDLE, WebDb

T0 = datetime(2026, 12, 8, 9, 0, tzinfo=timezone.utc)
PW = "dogru-parola-123"


@pytest.fixture
def db(tmp_path):
    d = WebDb(tmp_path / "web.db")
    d.add_user("ayse", hash_password(PW), now=T0)
    return d


# --- göç ---

def test_migration_keeps_existing_users_without_forcing_change(tmp_path):
    path = tmp_path / "web.db"
    with closing(sqlite3.connect(path)) as c:
        c.executescript("""
            CREATE TABLE users (name TEXT PRIMARY KEY, password_hash TEXT NOT NULL,
                                failures INTEGER NOT NULL DEFAULT 0, locked_until TEXT);
            CREATE TABLE sessions (token_hash TEXT PRIMARY KEY, user TEXT NOT NULL,
                                   csrf TEXT NOT NULL, last_seen TEXT NOT NULL);
            CREATE TABLE audit (id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT NOT NULL,
                                user TEXT NOT NULL, run_id INTEGER, action TEXT NOT NULL,
                                detail TEXT NOT NULL DEFAULT '');
            INSERT INTO users (name, password_hash) VALUES ('eski', 'h');
            PRAGMA user_version = 1;
        """)
    db = WebDb(path)
    u = db.get_user("eski")
    assert (u.active, u.must_change, u.last_login) == (True, False, None)
    with closing(sqlite3.connect(path)) as c:
        assert c.execute("PRAGMA user_version").fetchone()[0] == 1


def test_new_user_fields(db):
    u = db.get_user("ayse")
    assert u.active and not u.must_change and u.created_at == T0.isoformat()
    assert db.get_user("yok") is None


# --- parola kuralı ---

@pytest.mark.parametrize("name,pw,current,problem", [
    ("ayse", "kisa", None, "en az 12"),
    ("uzunkullanici", "UzunKullanici", None, "kullanıcı adıyla aynı"),
    ("ayse", "gecici-parola-1", "gecici-parola-1", "eski parolayla aynı"),
])
def test_password_problem(name, pw, current, problem):
    assert problem in users.password_problem(name, pw, current)


def test_password_ok():
    assert users.password_problem("ayse", "yeni-parola-123", "eski-parola-123") is None


# --- kapatma, açma, kilit ---

def test_disable_deletes_sessions_and_blocks_login(db):
    db.add_user("ali", hash_password(PW), now=T0)
    token, _ = db.create_session("ali", T0)
    users.set_active(db, "ayse", "ali", False)
    assert db.get_session(token, T0) is None
    assert not authenticate(db, "ali", PW, T0)
    users.set_active(db, "ayse", "ali", True)
    assert authenticate(db, "ali", PW, T0)


def test_disabled_login_does_not_count_failures(db):
    db.add_user("ali", hash_password(PW), now=T0)
    users.set_active(db, "ayse", "ali", False)
    for _ in range(6):
        authenticate(db, "ali", "yanlis", T0)
    assert not db.is_locked("ali", T0)


def test_cannot_disable_self(db):
    db.add_user("ali", hash_password(PW), now=T0)
    with pytest.raises(users.UserError, match="Kendinizi"):
        users.set_active(db, "ayse", "ayse", False)
    assert db.get_user("ayse").active


def test_cannot_disable_last_active(db):
    with pytest.raises(users.UserError, match="son aktif"):
        users.set_active(db, None, "ayse", False)
    assert db.get_user("ayse").active


def test_last_active_guard_is_atomic(tmp_path):
    """Eşzamanlı iki kapatma: en az bir aktif kullanıcı kalır."""
    path = tmp_path / "web.db"
    db = WebDb(path)
    db.add_user("a1", "h", now=T0)
    db.add_user("a2", "h", now=T0)
    results = []
    barrier = threading.Barrier(2)

    def worker(target):
        d = WebDb(path)
        barrier.wait()
        try:
            users.set_active(d, None, target, False)
            results.append("ok")
        except users.UserError:
            results.append("ret")
    threads = [threading.Thread(target=worker, args=(n,)) for n in ("a1", "a2")]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(results) == ["ok", "ret"]
    assert sum(u.active for u in db.list_users()) == 1


def test_unknown_user_errors(db):
    with pytest.raises(users.UserError, match="yok"):
        users.set_active(db, "ayse", "yok", False)
    with pytest.raises(users.UserError, match="yok"):
        users.unlock(db, "yok")


def test_locked_state_and_unlock(db):
    for _ in range(5):
        authenticate(db, "ayse", "yanlis", T0)
    assert users.status(db.get_user("ayse"), T0) == "locked"
    assert users.status(db.get_user("ayse"), T0 + timedelta(minutes=16)) == "active"
    users.unlock(db, "ayse")
    assert users.status(db.get_user("ayse"), T0) == "active"
    assert authenticate(db, "ayse", PW, T0)


def test_status_disabled(db):
    db.add_user("ali", "h", now=T0)
    users.set_active(db, "ayse", "ali", False)
    assert users.status(db.get_user("ali"), T0) == "disabled"


# --- ekleme, sıfırlama, kendi parolası ---

def test_add_user_validates(db):
    with pytest.raises(users.FormError) as e:
        users.add_user(db, "Kötü Ad", "kisa", "baska", T0)
    assert set(e.value.errors) == {"name", "password", "password2"}
    with pytest.raises(users.FormError) as e:
        users.add_user(db, "ayse", "gecici-parola-1", "gecici-parola-1", T0)
    assert "zaten var" in e.value.errors["name"]
    users.add_user(db, "ali", "gecici-parola-1", "gecici-parola-1", T0)
    u = db.get_user("ali")
    assert u.must_change and verify_password("gecici-parola-1", db.get_password_hash("ali"))


def test_reset_password_forces_change_and_ends_sessions(db):
    db.add_user("ali", hash_password(PW), now=T0)
    token, _ = db.create_session("ali", T0)
    users.reset_password(db, "ayse", "ali", "gecici-parola-2", "gecici-parola-2")
    assert db.get_session(token, T0) is None
    assert db.get_user("ali").must_change
    with pytest.raises(users.UserError):
        users.reset_password(db, "ayse", "ayse", "gecici-parola-2", "gecici-parola-2")


def test_change_own_password_rotates_session(db):
    db.set_password("ayse", hash_password(PW), must_change=True)
    keep, _ = db.create_session("ayse", T0)
    other, _ = db.create_session("ayse", T0)
    with pytest.raises(users.FormError) as e:
        users.change_password(db, "ayse", PW, PW, PW, T0)
    assert "eski parolayla aynı" in e.value.errors["new"]
    with pytest.raises(users.FormError) as e:
        users.change_password(db, "ayse", "yanlis-parola-x", "yeni-parola-123",
                              "yeni-parola-123", T0)
    assert "current" in e.value.errors
    token, csrf = users.change_password(db, "ayse", PW, "yeni-parola-123", "yeni-parola-123", T0)
    assert db.get_session(keep, T0) is None and db.get_session(other, T0) is None
    assert db.get_session(token, T0) == ("ayse", csrf)
    assert not db.get_user("ayse").must_change


def test_session_idle_30_minutes(db):
    assert SESSION_IDLE == timedelta(minutes=30)
    token, _ = db.create_session("ayse", T0)
    assert db.get_session(token, T0 + timedelta(minutes=29))
    assert db.get_session(token, T0 + timedelta(minutes=29 + 30)) is None


def test_login_recorded(db):
    db.record_login("ayse", T0)
    assert db.get_user("ayse").last_login == T0.isoformat()


# --- CLI ---

@pytest.fixture
def dirs(tmp_path):
    return ["--data", str(tmp_path / "data")]


def answers(monkeypatch, *values):
    it = iter(values)
    monkeypatch.setattr("app.cli.getpass.getpass", lambda prompt="": next(it))


def cli_db(tmp_path):
    return WebDb(tmp_path / "data" / "web.db")


def no_factory(system):
    raise AssertionError


def test_cli_add_is_recovery_path_without_forced_change(dirs, tmp_path, monkeypatch):
    answers(monkeypatch, "cok-gizli-parola", "cok-gizli-parola")
    assert main([*dirs, "user", "add", "ayse"], runner_factory=no_factory) == 0
    assert not cli_db(tmp_path).get_user("ayse").must_change


def test_cli_rejects_password_equal_to_name(dirs, tmp_path, monkeypatch, capsys):
    answers(monkeypatch, "uzunkullanici", "uzunkullanici")
    assert main([*dirs, "user", "add", "uzunkullanici"], runner_factory=no_factory) == 2
    assert "kullanıcı adıyla aynı" in capsys.readouterr().err


def test_cli_unlock_disable_enable_list(dirs, tmp_path, monkeypatch, capsys):
    answers(monkeypatch, *["cok-gizli-parola"] * 4)
    assert main([*dirs, "user", "add", "ayse"], runner_factory=no_factory) == 0
    assert main([*dirs, "user", "add", "ali"], runner_factory=no_factory) == 0
    db = cli_db(tmp_path)
    now = datetime.now(timezone.utc)
    for _ in range(5):
        db.record_failure("ali", now)
    assert db.is_locked("ali", now)
    capsys.readouterr()
    assert main([*dirs, "user", "unlock", "ali"], runner_factory=no_factory) == 0
    assert not db.is_locked("ali", now)
    assert main([*dirs, "user", "disable", "ali"], runner_factory=no_factory) == 0
    assert not db.get_user("ali").active
    assert main([*dirs, "user", "disable", "ayse"], runner_factory=no_factory) == 2
    assert "son aktif" in capsys.readouterr().err
    assert main([*dirs, "user", "list"], runner_factory=no_factory) == 0
    out = capsys.readouterr().out
    assert "ali  kapalı" in out
    assert main([*dirs, "user", "enable", "ali"], runner_factory=no_factory) == 0
    assert db.get_user("ali").active
    assert main([*dirs, "user", "unlock", "yok"], runner_factory=no_factory) == 2


# --- inceleme düzeltmeleri ---

def test_schema_stays_version_1_and_columns_added(tmp_path):
    """Yeni sütunlar user_version artırılmadan eklenir: eski sürüme dönüş SchemaError vermez."""
    path = tmp_path / "web.db"
    WebDb(path)
    with closing(sqlite3.connect(path)) as c:
        assert c.execute("PRAGMA user_version").fetchone()[0] == 1
        cols = {r[1] for r in c.execute("PRAGMA table_info(users)")}
    assert {"active", "must_change", "last_login", "created_at"} <= cols
    WebDb(path)  # ikinci açılış: idempotent


def test_dev_db_at_version_2_opens(tmp_path):
    path = tmp_path / "web.db"
    WebDb(path).add_user("ayse", "h")
    with closing(sqlite3.connect(path)) as c:
        c.execute("PRAGMA user_version = 2")
        c.commit()
    assert WebDb(path).get_user("ayse").active
    with closing(sqlite3.connect(path)) as c:
        assert c.execute("PRAGMA user_version").fetchone()[0] == 1


def test_old_code_opens_new_db(tmp_path):
    """393bf10 sürümünün webdb.py'si yeni kodla açılmış web.db'yi açar ve giriş yapar."""
    import subprocess
    import sys
    from pathlib import Path
    root = Path(__file__).resolve().parent.parent
    old = tmp_path / "eski"
    for f in ("app/__init__.py", "app/dbschema.py", "app/web/__init__.py", "app/web/webdb.py",
              "app/web/auth.py"):
        r = subprocess.run(["git", "-C", str(root), "show", f"393bf10:{f}"],
                           capture_output=True, text=True)
        if r.returncode != 0:
            pytest.skip("git geçmişinde 393bf10 yok")
        (old / f).parent.mkdir(parents=True, exist_ok=True)
        (old / f).write_text(r.stdout)
    path = tmp_path / "web.db"
    db = WebDb(path)
    db.add_user("ayse", hash_password(PW), now=T0)
    users.add_user(db, "ali", "gecici-parola-1", "gecici-parola-1", T0)
    users.set_active(db, None, "ali", False)
    prog = ("import sys; from datetime import datetime, timezone; "
            "from app.web.webdb import WebDb; from app.web.auth import authenticate; "
            "d = WebDb(sys.argv[1]); now = datetime.now(timezone.utc); "
            "assert authenticate(d, 'ayse', sys.argv[2], now); "
            "d.create_session('ayse', now); "
            "print(sorted(u.name for u in d.list_users()))")
    r = subprocess.run([sys.executable, "-I", "-c", f"import sys; sys.path.insert(0, {str(old)!r}); "
                        + prog, str(path), PW], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == "['ali', 'ayse']"
    assert WebDb(path).get_user("ali").active is False  # yeni kod durumu korur


def test_change_password_while_locked_says_locked(db):
    for _ in range(5):
        authenticate(db, "ayse", "yanlis", T0)
    with pytest.raises(users.FormError) as e:
        users.change_password(db, "ayse", PW, "yeni-parola-123", "yeni-parola-123",
                              T0 + timedelta(minutes=1))
    assert "kilitli" in e.value.errors["current"] and "14 dk" in e.value.errors["current"]


def test_change_password_fifth_failure_says_locked(db):
    for _ in range(4):
        authenticate(db, "ayse", "yanlis", T0)
    with pytest.raises(users.FormError) as e:
        users.change_password(db, "ayse", "yanlis", "yeni-parola-123", "yeni-parola-123", T0)
    assert "kilitli" in e.value.errors["current"]


def test_reset_clears_lock(db):
    db.add_user("ali", hash_password(PW), now=T0)
    now = datetime.now(timezone.utc)
    for _ in range(5):
        authenticate(db, "ali", "yanlis", now)
    assert db.is_locked("ali", now)
    users.reset_password(db, "ayse", "ali", "gecici-parola-2", "gecici-parola-2")
    assert not db.is_locked("ali", now)
    for _ in range(4):
        authenticate(db, "ali", "yanlis", now)
    assert not db.is_locked("ali", now)  # sayaç da sıfırlandı
