"""Web: sistem sayfasındaki bağlantı kurulumu (parmak izi, SSH anahtarı, HANA anahtarı, sınama)
yerel sahte SSH sunucusuna karşı; parola yanıtta, işlem kaydında ve log'da görünmez."""

import html
import logging
import re
import shutil

import pytest
from fastapi.testclient import TestClient

from app.connect import Connector
from app.service import Paths
from app.web.auth import hash_password
from app.web.main import create_app
from app.web.webdb import WebDb
from tests.sshfake import PASSWORD, FakeServer
from tests.test_web_views import PASSWORD as WEB_PASSWORD
from tests.test_web_views import ROOT, USER, login, session_csrf

HANA_SECRET = "Hana-Gizli-77"


@pytest.fixture
def server(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    s = FakeServer(home).start()
    yield s
    s.stop()


@pytest.fixture
def paths(tmp_path):
    inv = tmp_path / "inventory"
    inv.mkdir()
    text = (ROOT / "inventory" / "ORNEK.yaml").read_text(encoding="utf-8")
    (inv / "XYZ.yaml").write_text(text.replace("host: ornek-host", "host: 127.0.0.1"),
                                  encoding="utf-8")
    cat = tmp_path / "steps"
    shutil.copytree(ROOT / "steps", cat)
    p = Paths(inventory=inv, catalog=cat, data=tmp_path / "data")
    p.data.mkdir()
    WebDb(p.data / "web.db").add_user(USER, hash_password(WEB_PASSWORD))
    return p


@pytest.fixture
def app(paths, server):
    connector = Connector(known_hosts=paths.known_hosts, keys_dir=paths.keys,
                          port=server.port, timeout=10)
    return create_app(paths, secure_cookies=False, connector=connector)


@pytest.fixture
def auth(app):
    client = TestClient(app)
    assert login(client).status_code == 303
    client.csrf = session_csrf(client)
    return client


def post(client, url, **data):
    return client.post(url, data={**data, "csrf": client.csrf}, follow_redirects=False)


def audit(paths):
    return WebDb(paths.data / "web.db").audit_rows()


def text_of(r) -> str:
    return html.unescape(r.text)


def trust(auth, server):
    r = post(auth, "/systems/XYZ/fingerprint")
    assert server.fingerprint in text_of(r)
    r = post(auth, "/systems/XYZ/fingerprint/confirm", fingerprint=server.fingerprint)
    assert r.status_code == 303


def install_key(auth):
    r = post(auth, "/systems/XYZ/ssh-key", password=PASSWORD)
    assert r.status_code == 200 and "SSH anahtarı kuruldu" in r.text
    return r


@pytest.mark.parametrize("url", ["/systems/XYZ/fingerprint", "/systems/XYZ/fingerprint/confirm",
                                 "/systems/XYZ/ssh-key", "/systems/XYZ/hana-key",
                                 "/systems/XYZ/test"])
def test_anonymous_post_redirected(app, url):
    r = TestClient(app).post(url, data={}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/login"


@pytest.mark.parametrize("url", ["/systems/XYZ/fingerprint", "/systems/XYZ/ssh-key",
                                 "/systems/XYZ/test"])
def test_post_requires_csrf(auth, url):
    assert auth.post(url, data={"password": PASSWORD}).status_code == 403


def test_edit_page_shows_connection_section(auth):
    r = auth.get("/systems/XYZ")
    assert "Bağlantı kurulumu" in r.text and "Parmak izini getir" in r.text
    assert 'type="password"' in r.text and 'autocomplete="off"' in r.text
    assert "Parmak izi onaylanmadı" in r.text


def test_fetch_shows_fingerprint_without_writing(auth, server, paths):
    r = post(auth, "/systems/XYZ/fingerprint")
    assert r.status_code == 200
    assert server.fingerprint in text_of(r) and "Onayla" in r.text
    assert not paths.known_hosts.exists()


def test_confirm_writes_known_hosts_and_audit(auth, server, paths):
    trust(auth, server)
    assert paths.known_hosts.exists()
    a = audit(paths)[0]
    assert a.action == "known_host_add" and server.fingerprint in a.detail
    page = text_of(auth.get("/systems/XYZ"))
    assert "Parmak izi onaylı" in page and server.fingerprint in page


def test_confirm_with_other_fingerprint_rejected(auth, server, paths):
    r = post(auth, "/systems/XYZ/fingerprint/confirm", fingerprint="SHA256:sahte")
    assert "farklı" in r.text and not paths.known_hosts.exists()


def test_ssh_key_refused_before_fingerprint(auth, server, paths):
    r = post(auth, "/systems/XYZ/ssh-key", password=PASSWORD)
    assert "parmak izi" in r.text and server.password_logins == 0
    assert not server.authorized_keys.exists()
    assert PASSWORD not in r.text


def test_ssh_key_install_success(auth, server, paths):
    trust(auth, server)
    r = install_key(auth)
    assert PASSWORD not in r.text
    assert len(server.authorized_keys.read_text().splitlines()) == 1
    a = audit(paths)[0]
    assert (a.action, a.detail) == ("ssh_key_install", "XYZ")
    install_key(auth)
    assert len(server.authorized_keys.read_text().splitlines()) == 1


def test_wrong_password_not_leaked(auth, server, paths, caplog):
    trust(auth, server)
    caplog.set_level(logging.DEBUG)
    secret = "Yanlis-Parola-555"
    r = post(auth, "/systems/XYZ/ssh-key", password=secret)
    assert r.status_code == 200 and "kimlik doğrulama başarısız" in r.text
    assert secret not in r.text
    assert all(secret not in (a.detail + a.action) for a in audit(paths))
    assert secret not in caplog.text
    assert not [a for a in audit(paths) if a.action == "ssh_key_install"]


def test_hana_key_success_password_only_on_stdin(auth, server, paths, caplog):
    trust(auth, server)
    install_key(auth)
    caplog.set_level(logging.DEBUG)
    r = post(auth, "/systems/XYZ/hana-key", db_user="SYSTEM", hostport="127.0.0.1:30015",
             password=HANA_SECRET)
    assert r.status_code == 200 and "HANA anahtarı kuruldu" in r.text
    assert HANA_SECRET not in r.text and HANA_SECRET not in caplog.text
    assert not any(HANA_SECRET in c for c in server.commands)
    assert server.stdin[-1].strip() == HANA_SECRET
    a = audit(paths)[0]
    assert a.action == "hdb_key_install" and HANA_SECRET not in a.detail
    assert 'value="SYSTEM"' in r.text  # parolasız alanlar korunur


def test_hana_key_failure_shows_manual_command(auth, server, paths):
    trust(auth, server)
    install_key(auth)
    server.hdbuserstore_exit = 1
    r = post(auth, "/systems/XYZ/hana-key", db_user="SYSTEM", hostport="hana01:30015",
             password=HANA_SECRET)
    assert "hdbuserstore SET ORNEKKEY hana01:30015 SYSTEM" in r.text
    assert HANA_SECRET not in r.text
    assert not [a for a in audit(paths) if a.action == "hdb_key_install"]


@pytest.mark.parametrize("db_user,hostport,field", [
    ("SYSTEM;id", "h:30015", "db_user"), ("SYSTEM", "h:30015;id", "hostport"),
    ("", "h:30015", "db_user"),
])
def test_hana_injection_rejected_next_to_field(auth, server, db_user, hostport, field):
    trust(auth, server)
    r = post(auth, "/systems/XYZ/hana-key", db_user=db_user, hostport=hostport,
             password=HANA_SECRET)
    assert r.status_code == 422
    assert re.search(rf'id="f-{field}-error"', r.text)
    assert not any("hdbuserstore" in c for c in server.commands)
    assert HANA_SECRET not in r.text


def test_connection_test_lines(auth, server):
    trust(auth, server)
    install_key(auth)
    r = post(auth, "/systems/XYZ/test")
    assert r.status_code == 200
    assert "sapcontrol" in r.text and "tüm süreçler çalışıyor" in r.text
    assert "SELECT 1 FROM DUMMY tamam" in r.text


def test_connection_test_without_trust_errors(auth, server):
    r = post(auth, "/systems/XYZ/test")
    assert "parmak izi" in r.text and server.commands == []
