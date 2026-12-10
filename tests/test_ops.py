"""Sürüm, serve TLS kuralları, yol önceliği, healthz, busy, backup ve şema sürümü."""

import shutil
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import version as version_mod
from app.cli import main
from app.dbschema import SchemaError
from app.engine.store import Store
from app.service import Paths
from app.web.main import create_app
from app.web.webdb import WebDb

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def dirs(tmp_path):
    inv = tmp_path / "inventory"
    inv.mkdir()
    shutil.copy(ROOT / "inventory" / "ORNEK.yaml", inv / "XYZ.yaml")
    return ["--inventory", str(inv), "--catalog", str(ROOT / "steps"),
            "--data", str(tmp_path / "data")]


# --- sürüm ---

def test_version_from_file(tmp_path, monkeypatch):
    (tmp_path / "VERSION").write_text("1.2.3+abc1234\n")
    monkeypatch.setattr(version_mod, "ROOT", tmp_path)
    assert version_mod.get_version() == "1.2.3+abc1234"


def test_version_falls_back_to_pyproject_dev(tmp_path, monkeypatch):
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "x"\nversion = "4.5.6"\n')
    monkeypatch.setattr(version_mod, "ROOT", tmp_path)
    assert version_mod.get_version() == "4.5.6-dev"


def test_version_command(capsys):
    assert main(["version"]) == 0
    assert capsys.readouterr().out.strip() == version_mod.get_version()


# --- serve: TLS ve çerez kuralları ---

@pytest.fixture
def fake_run(monkeypatch):
    calls = []
    import uvicorn
    monkeypatch.setattr(uvicorn, "run", lambda app, **kw: calls.append(kw))
    return calls


@pytest.fixture
def tls(tmp_path):
    cert, key = tmp_path / "cert.pem", tmp_path / "key.pem"
    cert.write_text("x")
    key.write_text("x")
    return ["--tls-cert", str(cert), "--tls-key", str(key)]


def test_serve_localhost_plain(dirs, fake_run):
    assert main([*dirs, "serve", "--insecure-cookies"]) == 0
    assert fake_run[0]["host"] == "127.0.0.1"
    assert "ssl_certfile" not in fake_run[0]


def test_serve_network_requires_tls(dirs, fake_run, capsys):
    assert main([*dirs, "serve", "--host", "0.0.0.0"]) == 2
    assert "TLS" in capsys.readouterr().err
    assert fake_run == []


def test_serve_network_with_tls(dirs, fake_run, tls):
    assert main([*dirs, "serve", "--host", "0.0.0.0", "--port", "8443", *tls]) == 0
    kw = fake_run[0]
    assert kw["host"] == "0.0.0.0" and kw["port"] == 8443
    assert kw["ssl_certfile"] == tls[1] and kw["ssl_keyfile"] == tls[3]


def test_serve_tls_needs_both_files(dirs, fake_run, tls, capsys):
    assert main([*dirs, "serve", "--tls-cert", tls[1]]) == 2
    assert "birlikte" in capsys.readouterr().err
    assert fake_run == []


def test_serve_tls_missing_file(dirs, fake_run, tmp_path, capsys):
    assert main([*dirs, "serve", "--tls-cert", str(tmp_path / "yok.pem"),
                 "--tls-key", str(tmp_path / "yok.key")]) == 2
    assert "bulunamadı" in capsys.readouterr().err


@pytest.mark.parametrize("host", ["0.0.0.0", "10.0.0.5"])
def test_serve_insecure_cookies_only_loopback(dirs, fake_run, tls, host, capsys):
    assert main([*dirs, "serve", "--host", host, "--insecure-cookies", *tls]) == 2
    assert fake_run == []


def test_serve_localhost_name_is_loopback(dirs, fake_run):
    assert main([*dirs, "serve", "--host", "localhost", "--insecure-cookies"]) == 0


# --- yollar: bayrak > ortam > varsayılan ---

def test_paths_from_env(tmp_path, monkeypatch, capsys):
    inv = tmp_path / "inv"
    inv.mkdir()
    shutil.copy(ROOT / "inventory" / "ORNEK.yaml", inv / "XYZ.yaml")
    monkeypatch.setenv("SAP_REFRESH_INVENTORY", str(inv))
    monkeypatch.setenv("SAP_REFRESH_STEPS", str(ROOT / "steps"))
    monkeypatch.setenv("SAP_REFRESH_DATA", str(tmp_path / "veri"))
    monkeypatch.chdir(tmp_path)
    assert main(["start", "--sid", "XYZ"]) == 0
    assert (tmp_path / "veri" / "state.db").exists()


def test_paths_flag_beats_env(tmp_path, monkeypatch, dirs):
    monkeypatch.setenv("SAP_REFRESH_DATA", str(tmp_path / "ortam"))
    monkeypatch.setenv("SAP_REFRESH_INVENTORY", str(tmp_path / "yok"))
    assert main([*dirs, "start", "--sid", "XYZ"]) == 0
    assert (tmp_path / "data" / "state.db").exists()
    assert not (tmp_path / "ortam").exists()


def test_paths_default_unchanged(monkeypatch):
    from app.cli import _parser
    from app.cli_ops import resolve_paths as _paths
    for name in ("SAP_REFRESH_DATA", "SAP_REFRESH_INVENTORY", "SAP_REFRESH_STEPS"):
        monkeypatch.delenv(name, raising=False)
    p = _paths(_parser().parse_args(["version"]))
    assert p == Paths(Path("inventory"), Path("steps"), Path("data"))


# --- healthz ---

@pytest.mark.parametrize("host", ["127.0.0.1", "::1"])
def test_healthz_version_only_for_loopback(tmp_path, host):
    paths = Paths(tmp_path / "inv", tmp_path / "steps", tmp_path / "data")
    client = TestClient(create_app(paths, secure_cookies=False), client=(host, 50000))
    r = client.get("/healthz", follow_redirects=False)
    assert r.status_code == 200
    assert r.json() == {"status": "ok", "version": version_mod.get_version()}


def test_healthz_remote_client_gets_status_only(tmp_path):
    paths = Paths(tmp_path / "inv", tmp_path / "steps", tmp_path / "data")
    app = create_app(paths, secure_cookies=False)
    r = TestClient(app, client=("10.1.2.3", 50000)).get("/healthz")
    assert r.status_code == 200 and r.json() == {"status": "ok"}


def test_login_page_hides_version(tmp_path):
    paths = Paths(tmp_path / "inv", tmp_path / "steps", tmp_path / "data")
    r = TestClient(create_app(paths, secure_cookies=False)).get("/login")
    assert r.status_code == 200 and version_mod.get_version() not in r.text
    assert "sürüm" not in r.text


# --- busy ---

def test_busy(dirs, tmp_path, capsys):
    data = tmp_path / "data"
    assert main([*dirs, "busy"]) == 0
    assert not (data / "state.db").exists()  # yoksa oluşturmaz
    assert main([*dirs, "start", "--sid", "XYZ"]) == 0
    assert main([*dirs, "busy"]) == 0
    store = Store(data / "state.db")
    step = store.steps(1)[0]
    store.set_step(1, step.step_id, step.phase, "running")
    capsys.readouterr()
    assert main([*dirs, "busy"]) == 1
    assert "çalıştırma 1" in capsys.readouterr().out


# --- backup ---

def test_backup(dirs, tmp_path, capsys):
    data = tmp_path / "data"
    assert main([*dirs, "start", "--sid", "XYZ"]) == 0
    WebDb(data / "web.db").add_user("ayse", "h")
    target = tmp_path / "yedek" / "1"
    assert main([*dirs, "backup", str(target)]) == 0
    assert sorted(p.name for p in target.iterdir()) == ["state.db", "web.db"]
    assert target.stat().st_mode & 0o777 == 0o700
    assert (target / "web.db").stat().st_mode & 0o777 == 0o600
    assert [u.name for u in WebDb(target / "web.db").list_users()] == ["ayse"]
    assert Store(target / "state.db").get_run(1).sid == "XYZ"


def test_backup_refuses_non_empty_target(dirs, tmp_path, capsys):
    target = tmp_path / "yedek"
    target.mkdir()
    (target / "state.db").write_text("x")
    assert main([*dirs, "backup", str(target)]) == 2
    assert (target / "state.db").read_text() == "x"


# --- şema sürümü ---

def _user_version(path: Path) -> int:
    with sqlite3.connect(path) as c:
        return c.execute("PRAGMA user_version").fetchone()[0]


def test_new_databases_get_current_version(tmp_path):
    Store(tmp_path / "s.db")
    WebDb(tmp_path / "w.db")
    assert _user_version(tmp_path / "s.db") == 1
    assert _user_version(tmp_path / "w.db") == 2


def test_existing_v0_databases_migrate(tmp_path):
    store = Store(tmp_path / "s.db")
    rid = store.create_run("XYZ", [("a", "pre")])
    WebDb(tmp_path / "w.db").add_user("ayse", "h")
    for name in ("s.db", "w.db"):
        with sqlite3.connect(tmp_path / name) as c:
            c.execute("PRAGMA user_version = 0")
    assert Store(tmp_path / "s.db").get_run(rid).sid == "XYZ"
    assert WebDb(tmp_path / "w.db").get_password_hash("ayse") == "h"
    assert _user_version(tmp_path / "s.db") == 1
    assert _user_version(tmp_path / "w.db") == 2


@pytest.mark.parametrize("cls", [Store, WebDb])
def test_newer_database_refused(tmp_path, cls):
    path = tmp_path / "x.db"
    with sqlite3.connect(path) as c:
        c.execute("PRAGMA user_version = 99")
    with pytest.raises(SchemaError, match="daha yeni bir sürümle oluşturulmuş"):
        cls(path)


def test_migrations_run_in_order(tmp_path):
    from app.dbschema import migrate
    seen = []
    steps = [lambda c: seen.append(1), lambda c: seen.append(2), lambda c: seen.append(3)]
    path = tmp_path / "m.db"
    with sqlite3.connect(path) as c:
        c.execute("PRAGMA user_version = 1")
        migrate(c, steps, "m.db")
    assert seen == [2, 3]
    assert _user_version(path) == 3


def test_cli_reports_newer_database(dirs, tmp_path, capsys):
    data = tmp_path / "data"
    data.mkdir()
    with sqlite3.connect(data / "state.db") as c:
        c.execute("PRAGMA user_version = 99")
    assert main([*dirs, "start", "--sid", "XYZ"]) == 2
    assert "daha yeni bir sürümle" in capsys.readouterr().err


def test_concurrent_open_applies_migration_once(tmp_path):
    """İki bağlantı aynı anda açılırsa geçiş bir kez uygulanır (BEGIN IMMEDIATE + yeniden okuma)."""
    import threading
    import time
    from app.dbschema import migrate
    path = tmp_path / "m.db"
    seen = []
    other_done = threading.Event()

    def other():
        with closing(sqlite3.connect(path, timeout=10)) as c:
            migrate(c, steps, "m.db")
        other_done.set()

    def first(conn):
        seen.append("first")
        if len(seen) == 1:  # yalnızca ilk uygulamada ikinci açılışı başlat
            threading.Thread(target=other, daemon=True).start()
            time.sleep(0.5)  # ikinci açılış sürümü okuyup kilidi beklesin

    steps = [first]
    with closing(sqlite3.connect(path, timeout=10)) as c:
        migrate(c, steps, "m.db")
    assert other_done.wait(10)
    assert seen == ["first"]
    assert _user_version(path) == 1


def test_serve_ignores_proxy_headers(dirs, fake_run, tls):
    assert main([*dirs, "serve", "--host", "0.0.0.0", *tls]) == 0
    assert fake_run[0]["proxy_headers"] is False
