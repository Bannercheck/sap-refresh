"""Dashboard adım kartından Aç/Kapat: Katalog'un servis işlevi ve kuralları, dönüş, flash, kilit."""

import re

import pytest

from app import catalog_local as cl
from app.service import build_engine, open_store
from app.web.webdb import WebDb
from tests.test_web_views import USER, auth, client, paths, session_csrf  # noqa: F401


@pytest.fixture
def csrf(auth):  # noqa: F811
    return session_csrf(auth)


def form(csrf, faz="pre", donus="dashboard"):
    return {"csrf": csrf, "donus": donus, "faz": faz}


def card(html, phase, step_id):
    m = re.search(rf'<li class="step-card[^"]*" id="step-{phase}-{step_id}">(.*?)</li>\s*(?:<li class="step-card|</ul>)',
                  html, re.S)
    assert m, f"kart yok: {phase}/{step_id}"
    return m.group(1)


def test_card_has_real_toggle_button(auth):  # noqa: F811
    c = card(auth.get("/").text, "pre", "spnego")
    assert 'method="post" action="/catalog/steps/spnego/disable"' in c
    assert 'name="donus" value="dashboard"' in c and 'name="faz" value="pre"' in c
    assert 'name="csrf"' in c
    assert re.search(r'<button class="btn btn-small step-card-toggle" type="submit">.*?Kapat.*?'
                     r'<span class="visually-hidden">: ', c, re.S)
    # rozet durum gösterir; düğme değildir
    assert re.search(r'<span class="badge badge-ok">.*?Açık', c, re.S)


def test_disable_from_dashboard_returns_to_phase(auth, csrf, paths):  # noqa: F811
    r = auth.post("/catalog/steps/spnego/disable", data=form(csrf), follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/?faz=pre#step-pre-spnego"
    assert cl.read_local(paths.local_catalog).disabled == ("spnego",)
    a = WebDb(paths.data / "web.db").audit_rows()[0]
    assert (a.user, a.action, a.detail) == (USER, "catalog_disable", "spnego")
    page = auth.get("/?faz=pre").text
    assert "Kapatıldı: spnego" in page
    assert re.search(r'<details class="panel step-phase" id="faz-pre" open>', page)
    assert re.search(r'<details class="panel step-phase" id="faz-post">', page)
    c = card(page, "pre", "spnego")
    assert 'action="/catalog/steps/spnego/enable"' in c and "Aç<" in c
    r = auth.post("/catalog/steps/spnego/enable", data=form(csrf), follow_redirects=False)
    assert r.status_code == 303 and cl.read_local(paths.local_catalog).disabled == ()


def test_rule_violation_flashes_reason_on_dashboard(auth, csrf, paths):  # noqa: F811
    r = auth.post("/catalog/steps/rfc_export/disable", data=form(csrf), follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/?faz=pre#step-pre-rfc_export"
    page = auth.get("/?faz=pre").text
    assert "flash-error" in page and "rfc_import" in page
    assert not paths.local_catalog.exists()
    assert not [a for a in WebDb(paths.data / "web.db").audit_rows()
                if a.action.startswith("catalog_")]


def test_warnings_flashed_on_dashboard(auth, csrf, paths):  # noqa: F811
    auth.post("/catalog/steps/stms/disable", data=form(csrf), follow_redirects=False)
    page = auth.get("/").text
    assert "flash-warning" in page and "stms_yapilandirma" in page


def test_not_enableable_step_shows_reason_and_catalog_link(auth):  # noqa: F811
    c = card(auth.get("/").text, "post", "strustsso2_import")
    assert "/enable" not in c and "<button" not in c
    assert "arayüzden açılamaz" in c and 'href="/catalog"' in c


def test_locked_shows_reason_not_button(auth, csrf, paths):  # noqa: F811
    run_id = build_engine(paths, "XYZ").start()
    c = card(auth.get("/").text, "pre", "spnego")
    assert "<form" not in c and "<button" not in c
    assert "kilitli" in c and 'href="/catalog"' in c
    r = auth.post("/catalog/steps/spnego/disable", data=form(csrf), follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/?faz=pre#step-pre-spnego"
    assert "katalog değiştirilemez" in auth.get("/").text
    assert not paths.local_catalog.exists()
    open_store(paths).set_run_state(run_id, "DONE")
    assert "/disable" in card(auth.get("/").text, "pre", "spnego")


@pytest.mark.parametrize("donus,faz,location", [
    ("https://evil.example/", "pre", "/catalog"),
    ("//evil.example", "pre", "/catalog"),
    ("catalog", "pre", "/catalog"),
    ("dashboard", "evil", "/"),
    ("dashboard", "/../x", "/"),
])
def test_no_open_redirect(auth, csrf, donus, faz, location):  # noqa: F811
    r = auth.post("/catalog/steps/spnego/disable", data=form(csrf, faz=faz, donus=donus),
                  follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == location


def test_faz_param_ignored_when_unknown(auth):  # noqa: F811
    page = auth.get("/?faz=evil").text
    assert not re.search(r'<details class="panel step-phase" id="faz-\w+" open>', page)


def test_toggle_from_dashboard_requires_csrf(auth, paths):  # noqa: F811
    r = auth.post("/catalog/steps/spnego/disable", data={"donus": "dashboard", "faz": "pre"},
                  follow_redirects=False)
    assert r.status_code == 403 and not paths.local_catalog.exists()
