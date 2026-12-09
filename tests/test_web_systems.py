"""Web: Sistemler ekranı (liste, ekle, düzenle), CSRF, alan bazında hata, işlem kaydı."""

import html
import re

import pytest

from app.service import build_engine, load_system_for, open_store
from app.web.webdb import WebDb
from tests.test_systems import FORM
from tests.test_web_views import USER, auth, client, paths, session_csrf  # noqa: F401


@pytest.fixture
def csrf(auth):  # noqa: F811
    return session_csrf(auth)


def audit(paths):  # noqa: F811
    return WebDb(paths.data / "web.db").audit_rows()


@pytest.mark.parametrize("url", ["/systems", "/systems/new", "/systems/XYZ"])
def test_anonymous_redirected(client, url):  # noqa: F811
    r = client.get(url, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/login"


def test_nav_has_systems_link(auth):  # noqa: F811
    assert '<a href="/systems">Sistemler</a>' in auth.get("/").text


def test_list_shows_systems(auth):  # noqa: F811
    r = auth.get("/systems")
    assert r.status_code == 200
    assert "XYZ" in r.text and "ornek-host" in r.text
    assert 'href="/systems/XYZ"' in r.text and 'href="/systems/new"' in r.text


def test_new_form_has_labelled_fields(auth):  # noqa: F811
    r = auth.get("/systems/new")
    for name in FORM:
        assert f'<label for="f-{name}">' in r.text
        assert f'id="f-{name}" name="{name}"' in r.text
    assert "ssh_key" not in r.text


def test_add_requires_csrf(auth, paths):  # noqa: F811
    r = auth.post("/systems/new", data=FORM, follow_redirects=False)
    assert r.status_code == 403
    assert not (paths.inventory / "ABC.yaml").exists()


def test_add_success_writes_file_and_audit(auth, csrf, paths):  # noqa: F811
    r = auth.post("/systems/new", data={**FORM, "csrf": csrf}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/systems/ABC"
    assert load_system_for(paths, "ABC").host == "abc-app01"
    a = audit(paths)[0]
    assert (a.user, a.action, a.run_id) == (USER, "system_add", None)
    assert a.detail.startswith("ABC")
    assert "abc-app01" not in a.detail  # değerler değil alan adları
    page = auth.get("/systems/ABC").text
    assert "Sistem eklendi: ABC" in page


def test_add_invalid_shows_errors_next_to_fields_and_keeps_values(auth, csrf, paths):  # noqa: F811
    bad = {**FORM, "host": "kötü host", "client": "1", "csrf": csrf}
    r = auth.post("/systems/new", data=bad, follow_redirects=False)
    assert r.status_code == 422
    text = r.text
    for name in ("host", "client"):
        assert f'aria-invalid="true" aria-describedby="f-{name}-error"' in text
        assert f'id="f-{name}-error"' in text
    assert 'id="f-sid-error"' not in text
    assert 'value="kötü host"' in html.unescape(text) and 'value="C4Q, C4R"' in text
    assert not (paths.inventory / "ABC.yaml").exists()
    assert not [a for a in audit(paths) if a.action == "system_add"]


def test_add_existing_sid_rejected(auth, csrf, paths):  # noqa: F811
    before = (paths.inventory / "XYZ.yaml").read_bytes()
    r = auth.post("/systems/new", data={**FORM, "sid": "XYZ", "forbidden_sids": "",
                                        "csrf": csrf})
    assert r.status_code == 422 and "zaten var" in r.text
    assert (paths.inventory / "XYZ.yaml").read_bytes() == before


def test_edit_page_shows_values(auth):  # noqa: F811
    r = auth.get("/systems/XYZ")
    assert r.status_code == 200
    assert 'value="ornek-host"' in r.text and 'value="C4Q, C4R, C4S, B4Q"' in r.text


def test_edit_unknown_sid_404(auth):  # noqa: F811
    assert auth.get("/systems/QQQ").status_code == 404
    assert auth.get("/systems/bad!").status_code == 404


def test_edit_success_audits_changed_field_names(auth, csrf, paths):  # noqa: F811
    form = {**FORM, "sid": "XYZ", "host": "ornek-host", "forbidden_sids": "PRD",
            "client": "300", "csrf": csrf}
    r = auth.post("/systems/XYZ", data=form, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/systems/XYZ"
    assert load_system_for(paths, "XYZ").client == "300"
    a = audit(paths)[0]
    assert a.action == "system_edit" and a.detail.startswith("XYZ: ")
    assert "client" in a.detail and "300" not in a.detail


def test_edit_sid_blocked_while_run_open(auth, csrf, paths):  # noqa: F811
    build_engine(paths, "XYZ").start()
    before = (paths.inventory / "XYZ.yaml").read_bytes()
    form = {**FORM, "sid": "XYZ", "host": "baska-host", "forbidden_sids": "PRD", "csrf": csrf}
    r = auth.post("/systems/XYZ", data=form)
    assert r.status_code == 422
    assert "tamamlanmamış çalıştırma" in r.text and 'id="f-host-error"' in r.text
    assert (paths.inventory / "XYZ.yaml").read_bytes() == before


def test_only_neighbors_editable_while_run_open(auth, csrf, paths):  # noqa: F811
    run_id = build_engine(paths, "XYZ").start()
    assert open_store(paths).get_run(run_id).state != "DONE"
    form = {k: v for k, v in auth_form(paths).items()}
    r = auth.post("/systems/XYZ", data={**form, "client": "400", "csrf": csrf})
    assert r.status_code == 422 and 'id="f-client-error"' in r.text
    r = auth.post("/systems/XYZ", data={**form, "neighbors": "C4Q", "csrf": csrf},
                  follow_redirects=False)
    assert r.status_code == 303
    assert load_system_for(paths, "XYZ").neighbors == ("C4Q",)


def test_form_readonly_while_run_open(auth, paths):  # noqa: F811
    build_engine(paths, "XYZ").start()
    page = auth.get("/systems/XYZ").text
    assert "yalnızca Komşu sistemler değiştirilebilir" in page
    assert re.search(r'id="f-client"[^>]*readonly', page)
    assert not re.search(r'id="f-neighbors"[^>]*readonly', page)


def test_form_not_readonly_without_open_run(auth):  # noqa: F811
    assert not re.search(r"<input[^>]*readonly", auth.get("/systems/XYZ").text)


def auth_form(paths):  # noqa: F811
    from app.systems import form_from_system
    return form_from_system(load_system_for(paths, "XYZ"))


def test_logged_in_footer_shows_version(auth):  # noqa: F811
    from app.version import get_version
    assert f"sürüm {get_version()}" in auth.get("/systems").text
