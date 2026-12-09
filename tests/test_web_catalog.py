"""Web: Katalog ekranı (liste, Aç/Kapat, elle adım ekle/düzenle/sil, kilit, CSRF, işlem kaydı)."""

import html
import re

import pytest

from app import catalog_local as cl
from app.service import build_engine, open_store
from app.web.webdb import WebDb
from tests.test_web_views import USER, auth, client, paths, session_csrf  # noqa: F401

FORM = {"title": "Lisans kontrolü", "phase": "post", "after": "scc4",
        "instructions": "SLICENSE ile lisansı kontrol edin."}


@pytest.fixture
def csrf(auth):  # noqa: F811
    return session_csrf(auth)


def audit(paths):  # noqa: F811
    return WebDb(paths.data / "web.db").audit_rows()


def local(paths):  # noqa: F811
    return cl.read_local(paths.local_catalog)


@pytest.mark.parametrize("url", ["/catalog", "/catalog/local/yerel_x"])
def test_anonymous_redirected(client, url):  # noqa: F811
    r = client.get(url, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/login"


def test_anonymous_post_redirected(client, paths):  # noqa: F811
    r = client.post("/catalog/steps/spnego/disable", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/login"
    assert not paths.local_catalog.exists()


def test_nav_has_catalog_link(auth):  # noqa: F811
    assert '<a href="/catalog">Katalog</a>' in auth.get("/").text


def test_page_lists_steps_grouped_by_phase(auth):  # noqa: F811
    r = auth.get("/catalog")
    assert r.status_code == 200
    text = r.text
    for heading in ("Ön hazırlık", "Post process", "Kontrol"):
        assert f">{heading}</h2>" in text
    # çok fazlı adım her fazında görünür, tek Kapat düğmesi durumu paylaşır
    assert text.count('action="/catalog/steps/sistem_ayakta/disable"') == 2
    assert "Sürüm" in text and "Açık" in text and "Kapalı" in text
    assert "Tablo görüntüsü" in text and "Elle yapılacak" in text
    # sürümde kapalı export/import: düğme yok, neden var
    assert 'action="/catalog/steps/strustsso2_export/enable"' not in text
    assert "arayüzden açılamaz" in text
    assert 'action="/catalog/steps/strustsso2_tablolari/enable"' in text
    for name in ("title", "phase", "after", "instructions"):
        assert f'<label for="f-{name}">' in text


def test_toggle_requires_csrf(auth, paths):  # noqa: F811
    r = auth.post("/catalog/steps/spnego/disable", follow_redirects=False)
    assert r.status_code == 403
    assert not paths.local_catalog.exists()


def test_disable_enable_audited(auth, csrf, paths):  # noqa: F811
    r = auth.post("/catalog/steps/spnego/disable", data={"csrf": csrf}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/catalog"
    assert local(paths).disabled == ("spnego",)
    a = audit(paths)[0]
    assert (a.user, a.action, a.run_id, a.detail) == (USER, "catalog_disable", None, "spnego")
    page = auth.get("/catalog").text
    assert "Kapatıldı: spnego" in page
    assert 'action="/catalog/steps/spnego/enable"' in page
    r = auth.post("/catalog/steps/spnego/enable", data={"csrf": csrf}, follow_redirects=False)
    assert r.status_code == 303 and local(paths).disabled == ()
    assert audit(paths)[0].action == "catalog_enable"


def test_enable_release_disabled_import_rejected(auth, csrf, paths):  # noqa: F811
    r = auth.post("/catalog/steps/strustsso2_import/enable", data={"csrf": csrf})
    assert r.status_code == 422 and "açılamaz" in r.text
    assert not paths.local_catalog.exists()


def test_disable_export_while_import_on_rejected(auth, csrf, paths):  # noqa: F811
    r = auth.post("/catalog/steps/rfc_export/disable", data={"csrf": csrf})
    assert r.status_code == 422 and "rfc_import" in r.text
    assert not paths.local_catalog.exists()
    assert not [a for a in audit(paths) if a.action.startswith("catalog_")]


def test_disable_shown_step_warns(auth, csrf, paths):  # noqa: F811
    r = auth.post("/catalog/steps/stms/disable", data={"csrf": csrf})
    assert r.status_code == 200 and "stms_yapilandirma" in r.text
    assert local(paths).disabled == ("stms",)


def test_unknown_step_404(auth, csrf):  # noqa: F811
    assert auth.post("/catalog/steps/artik_yok/disable", data={"csrf": csrf}).status_code == 404
    assert auth.post("/catalog/steps/X-Y/disable", data={"csrf": csrf}).status_code == 404


def test_add_local_step(auth, csrf, paths):  # noqa: F811
    r = auth.post("/catalog/local", data={**FORM, "csrf": csrf}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/catalog"
    (s,) = local(paths).steps
    assert (s.id, s.title, s.phase, s.after) == ("yerel_lisans_kontrolu", FORM["title"],
                                                  "post", "scc4")
    a = audit(paths)[0]
    assert (a.action, a.detail) == ("catalog_add", "yerel_lisans_kontrolu")
    assert "SLICENSE" not in a.detail
    page = auth.get("/catalog").text
    assert "Yerel" in page and 'href="/catalog/local/yerel_lisans_kontrolu"' in page
    # sıra: scc4'ün hemen arkasında
    code = '<code class="step-id">{}</code>'
    i, j = page.index(code.format("scc4")), page.index(code.format("yerel_lisans_kontrolu"))
    assert i < j and "secstore_temizlik" not in page[i:j]


def test_add_invalid_shows_field_errors(auth, csrf, paths):  # noqa: F811
    bad = {**FORM, "title": "ab", "after": "spnego", "csrf": csrf}
    r = auth.post("/catalog/local", data=bad)
    assert r.status_code == 422
    for name in ("title", "after"):
        assert f'aria-invalid="true" aria-describedby="f-{name}-error"' in r.text
    assert 'id="f-instructions-error"' not in r.text
    assert "SLICENSE ile lisansı kontrol edin." in html.unescape(r.text)
    assert 'value="ab"' in r.text
    assert not paths.local_catalog.exists()


def test_add_requires_csrf(auth, paths):  # noqa: F811
    assert auth.post("/catalog/local", data=FORM).status_code == 403
    assert not paths.local_catalog.exists()


def test_edit_and_delete_local_step(auth, csrf, paths):  # noqa: F811
    auth.post("/catalog/local", data={**FORM, "csrf": csrf})
    sid = local(paths).steps[0].id
    page = auth.get(f"/catalog/local/{sid}").text
    assert 'value="Lisans kontrolü"' in page and f'action="/catalog/local/{sid}/delete"' in page
    r = auth.post(f"/catalog/local/{sid}", data={**FORM, "title": "Yeni ad", "after": "",
                                                  "csrf": csrf}, follow_redirects=False)
    assert r.status_code == 303
    assert local(paths).steps[0].title == "Yeni ad" and local(paths).steps[0].id == sid
    assert audit(paths)[0].action == "catalog_edit"
    r = auth.post(f"/catalog/local/{sid}", data={**FORM, "title": "x", "csrf": csrf})
    assert r.status_code == 422 and 'id="f-title-error"' in r.text
    r = auth.post(f"/catalog/local/{sid}/delete", data={"csrf": csrf}, follow_redirects=False)
    assert r.status_code == 303 and local(paths).steps == ()
    assert (audit(paths)[0].action, audit(paths)[0].detail) == ("catalog_delete", sid)


def test_edit_unknown_local_step_404(auth, csrf):  # noqa: F811
    assert auth.get("/catalog/local/scc4").status_code == 404
    assert auth.post("/catalog/local/yok/delete", data={"csrf": csrf}).status_code == 404


def test_stale_entries_listed_and_cleared(auth, csrf, paths):  # noqa: F811
    cl.write_local(paths.local_catalog, cl.LocalData(disabled=("artik_yok", "spnego")))
    page = auth.get("/catalog").text
    assert "artik_yok" in page and "artık yok" in page
    r = auth.post("/catalog/stale/clear", data={"csrf": csrf}, follow_redirects=False)
    assert r.status_code == 303 and local(paths).disabled == ("spnego",)
    a = audit(paths)[0]
    assert (a.action, a.detail) == ("catalog_clear", "artik_yok")


def test_locked_while_any_run_open(auth, csrf, paths):  # noqa: F811
    run_id = build_engine(paths, "XYZ").start()
    page = auth.get("/catalog").text
    assert "katalog değiştirilemez" in page and f'href="/runs/{run_id}"' in page
    assert "/disable" not in page and 'action="/catalog/local"' not in page
    for url, data in (("/catalog/steps/spnego/disable", {}), ("/catalog/local", FORM),
                      ("/catalog/stale/clear", {})):
        r = auth.post(url, data={**data, "csrf": csrf})
        assert r.status_code == 409 and "katalog değiştirilemez" in r.text
    assert not paths.local_catalog.exists()
    open_store(paths).set_run_state(run_id, "DONE")
    assert "/disable" in auth.get("/catalog").text


def test_run_page_disabled_section_uses_merged_catalog(auth, csrf, paths):  # noqa: F811
    auth.post("/catalog/steps/spnego/disable", data={"csrf": csrf})
    auth.post("/catalog/steps/strustsso2_tablolari/enable", data={"csrf": csrf})
    run_id = build_engine(paths, "XYZ").start()
    page = auth.get(f"/runs/{run_id}").text
    section = page[page.index('id="disabled-heading"'):]
    assert "spnego" in section and "strustsso2_tablolari" not in section
    assert "strustsso2_export" in section


def test_local_step_waiting_on_run_page(auth, csrf, paths):  # noqa: F811
    from tests.test_e2e import make_runner
    auth.post("/catalog/local", data={**FORM, "phase": "pre", "after": "sistem_ayakta",
                                      "csrf": csrf})
    engine = build_engine(paths, "XYZ", make_runner({}))
    run_id = engine.start()
    engine.advance(run_id)
    page = auth.get(f"/runs/{run_id}").text
    m = re.search(r'<li[^>]*step-waiting[^>]*>.*?</li>', page, re.S)
    assert m and "Lisans kontrolü" in m.group(0) and "SLICENSE ile lisansı" in m.group(0)
