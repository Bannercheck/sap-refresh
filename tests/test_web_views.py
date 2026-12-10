"""Web arayüzü: giriş, güvenlik başlıkları ve görüntüleme sayfaları (TestClient, ağsız)."""

import json
import re
import shutil
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.cli import main
from app.service import Paths, build_engine, open_store
from app.web.auth import hash_password
from app.web.main import create_app
from app.web.webdb import WebDb

ROOT = Path(__file__).resolve().parent.parent
USER, PASSWORD = "ayse", "dogru-parola-123"
LOGIN_ERROR = "Kullanıcı adı ya da parola hatalı"
PHASE_NAMES = ("Ön hazırlık", "Restore bekleniyor", "Post process", "Kontrol", "Tamamlandı")


def no_factory(system):
    raise AssertionError("runner_factory çağrılmamalı")


@pytest.fixture
def paths(tmp_path):
    inv = tmp_path / "inventory"
    inv.mkdir()
    shutil.copy(ROOT / "inventory" / "ORNEK.yaml", inv / "XYZ.yaml")
    cat = tmp_path / "steps"
    shutil.copytree(ROOT / "steps", cat)
    p = Paths(inventory=inv, catalog=cat, data=tmp_path / "data")
    p.data.mkdir()
    WebDb(p.data / "web.db").add_user(USER, hash_password(PASSWORD))
    return p


@pytest.fixture
def run_id(paths):
    """Elle hazırlanmış çalıştırma: bir adım başarılı, biri atlanmış, biri betikli mesajlı."""
    rid = build_engine(paths, "XYZ").start()
    store = open_store(paths)
    store.set_step(rid, "sistem_ayakta", "pre", "ok", "GetProcessList tamam")
    store.set_step(rid, "versiyonlar", "pre", "failed", "<script>alert(1)</script>")
    store.set_step(rid, "spnego", "pre", "skipped", "SPNEGO bu sistemde yok")
    WebDb(paths.data / "web.db").audit(USER, "start", rid, "XYZ")
    return rid


def make_client(paths, secure=False, **kw):
    return TestClient(create_app(paths, runner_factory=no_factory, secure_cookies=secure), **kw)


@pytest.fixture
def client(paths):
    return make_client(paths)


def login_form(client) -> str:
    r = client.get("/login")
    assert r.status_code == 200
    return re.search(r'name="csrf" value="([^"]+)"', r.text).group(1)


def login(client, password=PASSWORD, user=USER):
    csrf = login_form(client)
    return client.post("/login", data={"username": user, "password": password, "csrf": csrf},
                       follow_redirects=False)


@pytest.fixture
def auth(client):
    assert login(client).status_code == 303
    return client


def session_csrf(client) -> str:
    r = client.get("/")
    return re.search(r'"X-CSRF-Token": "([^"]+)"', r.text).group(1)


# --- giriş ve oturum ---

def test_anonymous_html_redirects_to_login(client):
    r = client.get("/", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/login"


@pytest.mark.parametrize("url", ["/runs/1", "/runs/1/steps", "/runs/1/report", "/runs/1/audit",
                                 "/runs/1/diff/ldap", "/plan/XYZ"])
def test_anonymous_pages_redirect(client, url):
    r = client.get(url, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/login"


def test_anonymous_htmx_gets_401_with_hx_redirect(client):
    r = client.get("/runs/1/steps", headers={"HX-Request": "true"}, follow_redirects=False)
    assert r.status_code == 401 and r.headers["hx-redirect"] == "/login"


def test_wrong_password_same_message(client):
    r1 = login(client, password="yanlis-parola-xx")
    r2 = login(client, user="olmayan", password="yanlis-parola-xx")
    for r in (r1, r2):
        assert r.status_code == 401 and LOGIN_ERROR in r.text
        assert "sr_session" not in r.headers.get("set-cookie", "")


def test_locked_after_five_failures_same_message(client):
    for _ in range(5):
        assert LOGIN_ERROR in login(client, password="yanlis-parola-xx").text
    r = login(client)
    assert r.status_code == 401 and LOGIN_ERROR in r.text


def test_locked_account_rejects_right_password_without_session(client, paths):
    for _ in range(5):
        login(client, password="yanlis-parola-xx")
    r = login(client)
    assert r.status_code == 401 and LOGIN_ERROR in r.text
    assert "sr_session" not in r.headers.get("set-cookie", "")
    db = WebDb(paths.data / "web.db")
    assert db.is_locked(USER, datetime.now(timezone.utc))
    assert "login" not in [a.action for a in db.audit_rows()]


def test_login_deletes_previous_session(paths):
    first = make_client(paths)
    assert login(first).status_code == 303
    old = first.cookies.get("sr_session")
    second = make_client(paths)
    csrf = login_form(second)
    second.cookies.set("sr_session", old)
    r = second.post("/login", data={"username": USER, "password": PASSWORD, "csrf": csrf},
                    follow_redirects=False)
    assert r.status_code == 303
    new = next(c for c in r.headers.get_list("set-cookie") if c.startswith("sr_session="))
    assert new.split(";")[0] != f"sr_session={old}"
    assert WebDb(paths.data / "web.db").get_session(old, datetime.now(timezone.utc)) is None
    assert first.get("/", follow_redirects=False).status_code == 303


class Clock:
    def __init__(self):
        self.at = datetime(2026, 12, 8, 9, 0, tzinfo=timezone.utc)

    def __call__(self):
        return self.at


def test_polling_does_not_keep_session_alive(paths, run_id):
    clock = Clock()
    app = create_app(paths, runner_factory=no_factory, secure_cookies=False, now=clock)
    poller, user = TestClient(app), TestClient(app)
    for c in (poller, user):
        assert login(c).status_code == 303
    hx = {"HX-Request": "true"}
    clock.at += timedelta(minutes=20)
    assert poller.get(f"/runs/{run_id}/steps", headers=hx).status_code == 200
    assert user.get(f"/runs/{run_id}").status_code == 200
    clock.at += timedelta(minutes=10)   # girişten 30 dk sonra
    r = poller.get(f"/runs/{run_id}/steps", headers=hx, follow_redirects=False)
    assert r.status_code == 401 and r.headers["hx-redirect"] == "/login"
    assert user.get(f"/runs/{run_id}/steps", headers=hx).status_code == 200


def test_login_sets_session_cookie_flags_and_audits(paths):
    client = make_client(paths, secure=True, base_url="https://testserver")
    r = login(client)
    assert r.status_code == 303 and r.headers["location"] == "/"
    cookie = next(c for c in r.headers.get_list("set-cookie") if c.startswith("sr_session="))
    flags = [f.strip().lower() for f in cookie.split(";")]
    assert "httponly" in flags and "samesite=strict" in flags and "secure" in flags
    assert "path=/" in flags
    assert client.get("/").status_code == 200
    assert [a.action for a in WebDb(paths.data / "web.db").audit_rows()] == ["login"]


def test_insecure_cookies_have_no_secure_flag(paths):
    r = login(make_client(paths))
    cookie = next(c for c in r.headers.get_list("set-cookie") if c.startswith("sr_session="))
    assert "secure" not in [f.strip().lower() for f in cookie.split(";")]


def test_login_csrf_cookie_flags(paths):
    r = make_client(paths, secure=True, base_url="https://testserver").get("/login")
    cookie = next(c for c in r.headers.get_list("set-cookie") if c.startswith("sr_csrf="))
    flags = [f.strip().lower() for f in cookie.split(";")]
    assert "httponly" in flags and "samesite=strict" in flags and "secure" in flags


def test_login_without_csrf_rejected(client):
    login_form(client)
    r = client.post("/login", data={"username": USER, "password": PASSWORD, "csrf": "yanlis"},
                    follow_redirects=False)
    assert r.status_code == 403


def test_logout_without_csrf_is_403(auth):
    assert auth.post("/logout", follow_redirects=False).status_code == 403
    assert auth.post("/logout", data={"csrf": "yanlis"}, follow_redirects=False).status_code == 403
    assert auth.get("/").status_code == 200


def test_logout_with_csrf(auth, paths):
    csrf = session_csrf(auth)
    r = auth.post("/logout", data={"csrf": csrf}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/login"
    assert auth.get("/", follow_redirects=False).status_code == 303
    assert [a.action for a in WebDb(paths.data / "web.db").audit_rows()] == ["logout", "login"]


def test_logout_with_htmx_header(auth):
    csrf = session_csrf(auth)
    r = auth.post("/logout", headers={"X-CSRF-Token": csrf}, follow_redirects=False)
    assert r.status_code == 303


@pytest.mark.parametrize("url", ["/login", "/", "/runs/999", "/static/app.css"])
def test_security_headers(auth, url):
    h = auth.get(url).headers
    assert h["content-security-policy"] == "default-src 'self'; frame-ancestors 'none'"
    assert h["x-content-type-options"] == "nosniff"
    assert h["referrer-policy"] == "same-origin"


def test_security_headers_on_redirect(client):
    r = client.get("/", follow_redirects=False)
    assert r.headers["content-security-policy"] == "default-src 'self'; frame-ancestors 'none'"


def test_no_inline_script_or_style(auth, run_id):
    for url in ("/login", "/", "/runs", f"/runs/{run_id}", f"/runs/{run_id}/report"):
        html = auth.get(url).text
        assert not re.search(r"<script(?![^>]*\bsrc=)", html), url
        assert "<style" not in html and " style=" not in html, url


# --- görüntüleme ---

def test_runs_list(auth, run_id):
    r = auth.get("/runs")
    assert r.status_code == 200
    assert "XYZ" in r.text and "Ön hazırlık" in r.text and f'href="/runs/{run_id}"' in r.text
    assert USER in r.text   # başlatan


def test_run_page_phases_and_titles(auth, run_id):
    r = auth.get(f"/runs/{run_id}")
    assert r.status_code == 200
    for name in PHASE_NAMES:
        assert name in r.text
    assert "Sistem ayakta mı (sapcontrol)" in r.text and "Versiyonlar" in r.text
    current = re.search(r'<li[^>]*aria-current="step"[^>]*>(.*?)</li>', r.text, re.S).group(1)
    assert "Ön hazırlık" in current
    assert "Kapalı adımlar" in r.text and "CORS parametresi" in r.text
    assert f'hx-get="/runs/{run_id}/steps"' in r.text


def test_run_page_step_status_text(auth, run_id):
    text = auth.get(f"/runs/{run_id}").text
    for label in ("Başarılı", "Başarısız", "Atlandı", "Bekliyor"):
        assert label in text


def test_steps_fragment_polls_until_done(auth, run_id, paths):
    r = auth.get(f"/runs/{run_id}/steps", headers={"HX-Request": "true"})
    assert r.status_code == 200 and "<html" not in r.text
    assert 'hx-trigger="every 2s"' in r.text
    open_store(paths).set_run_state(run_id, "DONE")
    r = auth.get(f"/runs/{run_id}/steps")
    assert "hx-trigger" not in r.text and "Tamamlandı" in r.text


def test_unknown_run_404(auth):
    for url in ("/runs/999", "/runs/999/steps", "/runs/999/report", "/runs/999/audit",
                "/runs/999/diff/ldap"):
        r = auth.get(url)
        assert r.status_code == 404 and "bulunamadı" in r.text, url


def test_step_message_escaped(auth, run_id):
    for url in (f"/runs/{run_id}", f"/runs/{run_id}/steps", f"/runs/{run_id}/report"):
        text = auth.get(url).text
        assert "<script>alert(1)</script>" not in text
        assert "&lt;script&gt;alert(1)&lt;/script&gt;" in text


def test_broken_catalog_warning(auth, run_id, paths):
    (paths.catalog / "zz_bozuk.yaml").write_text("steps: [", encoding="utf-8")
    r = auth.get(f"/runs/{run_id}")
    assert r.status_code == 200
    assert re.search(r'role="alert"[^>]*>.*?Katalog yüklenemedi', r.text, re.S)
    assert "sistem_ayakta" in r.text and "Sistem ayakta mı (sapcontrol)" not in r.text


def write_diff(paths, run_id, step, data):
    d = paths.data / "runs" / str(run_id) / "snapshot" / step
    d.mkdir(parents=True, exist_ok=True)
    (d / "diff.json").write_text(json.dumps(data), encoding="utf-8")


def test_diff_page(auth, run_id, paths):
    write_diff(paths, run_id, "ldap", {"LDAPSERVER": {
        "added": [{"SERVERID": "YENI1", "PW": "sha256:" + "a" * 64}],
        "removed": [{"SERVERID": "ESKI1", "PW": "sha256:" + "b" * 64}],
        "changed": [{"key": {"SERVERID": "S1"}, "columns": {"HOST": ["eski.host", "yeni.host"]}}],
    }})
    r = auth.get(f"/runs/{run_id}/diff/ldap")
    assert r.status_code == 200
    for text in ("LDAPSERVER", "Değişen", "Eksik", "Yeni", "S1", "HOST", "eski.host",
                 "yeni.host", "YENI1", "ESKI1", "sha256:" + "a" * 64):
        assert text in r.text


def test_diff_empty_state(auth, run_id):
    r = auth.get(f"/runs/{run_id}/diff/ldap")
    assert r.status_code == 200 and "Fark kaydı yok" in r.text


@pytest.mark.parametrize("step", ["LDAP", "yok_boyle", "..%2Fx"])
def test_diff_invalid_step_404(auth, run_id, step):
    assert auth.get(f"/runs/{run_id}/diff/{step}").status_code == 404


def test_report(auth, run_id, paths):
    write_diff(paths, run_id, "ldap", {"LDAPSERVER": {
        "added": [], "removed": [{"SERVERID": "ESKI1"}], "changed": []}})
    r = auth.get(f"/runs/{run_id}/report")
    assert r.status_code == 200
    assert "Teslim raporu" in r.text and "XYZ" in r.text
    assert "SPNEGO bu sistemde yok" in r.text and "Atlanan adımlar" in r.text
    assert "İşlem kaydı" in r.text and USER in r.text and "Başlatıldı" in r.text
    assert "LDAPSERVER" in r.text and f'href="/runs/{run_id}/diff/ldap"' in r.text


def test_audit_page(auth, run_id):
    r = auth.get(f"/runs/{run_id}/audit")
    assert r.status_code == 200 and "İşlem kaydı" in r.text and "Başlatıldı" in r.text


def test_plan_page(auth):
    r = auth.get("/plan/XYZ")
    assert r.status_code == 200
    assert "sapcontrol -nr 00 -function GetProcessList" in r.text and "R3trans" in r.text
    assert "CORS parametresi" in r.text


def test_plan_unknown_sid_404(auth):
    assert auth.get("/plan/ABC").status_code == 404


def test_static_without_login(client):
    for name in ("app.css", "htmx.min.js", "icons.svg"):
        assert client.get(f"/static/{name}").status_code == 200


# --- serve ---

def test_serve_refuses_insecure_cookies_on_network(tmp_path, capsys):
    rc = main(["--data", str(tmp_path / "data"), "serve", "--host", "0.0.0.0",
               "--insecure-cookies"])
    assert rc == 2 and "--insecure-cookies" in capsys.readouterr().err


def test_serve_starts_uvicorn(tmp_path, monkeypatch):
    import uvicorn
    calls = {}
    monkeypatch.setattr(uvicorn, "run", lambda app, **kw: calls.update(app=app, **kw))
    rc = main(["--data", str(tmp_path / "data"), "serve", "--port", "9000",
               "--insecure-cookies"])
    assert rc == 0 and calls["host"] == "127.0.0.1" and calls["port"] == 9000
    assert calls["app"].state.secure_cookies is False


def test_create_app_state(paths):
    app = create_app(paths, runner_factory=no_factory)
    assert app.state.paths == paths and app.state.runner_factory is no_factory
    assert app.state.webdb.path == paths.data / "web.db"
    assert app.state.store.path == paths.data / "state.db"
    assert app.state.now().utcoffset() == timezone.utc.utcoffset(None)
    assert app.state.secure_cookies is True


def test_create_app_custom_now(paths):
    fixed = datetime(2026, 12, 8, 10, 0, tzinfo=timezone.utc)
    assert create_app(paths, now=lambda: fixed).state.now() is fixed
