"""Web arayüzü işlemleri: başlat, ilerle (arka plan), onaylar, atla, tekrar dene, CSRF."""

import json
import re
import threading

import pytest
from fastapi.testclient import TestClient

from app.engine.engine import LOCKED
from app.engine.runner import FakeRunner
from app.service import build_engine, open_store
from app.web.main import create_app
from app.web.webdb import WebDb
from app.web.worker import Worker
from tests.test_e2e import make_runner
from tests.test_web_views import USER, login, paths, session_csrf  # noqa: F401 (fixture)

ALERT_RE = re.compile(r'role="alert"[^>]*>(.*?)</div>\s*<main', re.S)


@pytest.fixture(autouse=True)
def no_leftover_threads():
    yield
    left = [t for t in threading.enumerate() if t.name.startswith("advance-")]
    assert not left, f"çalışan iş parçacıkları kaldı: {left}"


class Factory:
    """runner_factory: çağrı sayısını tutar; isteğe bağlı olarak `release` gelene kadar bekletir."""

    def __init__(self, runner=None, gate: bool = False):
        self.calls = 0
        self.runner = runner or make_runner({})
        self.started, self.release = threading.Event(), threading.Event()
        if not gate:
            self.release.set()

    def __call__(self, system):
        self.calls += 1
        self.started.set()
        assert self.release.wait(10)
        return self.runner


@pytest.fixture
def factory():
    f = Factory()
    yield f
    f.release.set()


def make_app(paths, factory):  # noqa: F811
    return create_app(paths, runner_factory=factory, secure_cookies=False)


@pytest.fixture
def app(paths, factory):  # noqa: F811
    a = make_app(paths, factory)
    yield a
    factory.release.set()
    for t in list(threading.enumerate()):
        if t.name.startswith("advance-"):
            t.join(10)


@pytest.fixture
def auth(app):
    client = TestClient(app)
    assert login(client).status_code == 303
    client.csrf = session_csrf(client)
    return client


@pytest.fixture
def db(paths):  # noqa: F811
    return WebDb(paths.data / "web.db")


@pytest.fixture
def run_id(paths, db):  # noqa: F811
    rid = build_engine(paths, "XYZ").start()
    db.audit(USER, "start", rid, "XYZ")
    return rid


def post(client, url, **data):
    return client.post(url, data={"csrf": client.csrf, **data}, follow_redirects=False)


def alert(html: str) -> str:
    return ALERT_RE.search(html).group(1)


def actions(db, run_id):
    return [(a.user, a.action, a.detail) for a in reversed(db.audit_rows(run_id))]


def step(paths, run_id, step_id, phase):  # noqa: F811
    return next(r for r in open_store(paths).steps(run_id, phase) if r.step_id == step_id)


def steps_html(client, run_id):
    return client.get(f"/runs/{run_id}/steps", headers={"HX-Request": "true"}).text


# --- başlat ---

def test_start_creates_run_and_audits(auth, paths, db):  # noqa: F811
    r = post(auth, "/runs", sid="XYZ")
    assert r.status_code == 303
    rid = int(re.fullmatch(r"/runs/(\d+)", r.headers["location"]).group(1))
    assert open_store(paths).get_run(rid).sid == "XYZ"
    assert actions(db, rid) == [(USER, "start", "XYZ")]
    assert auth.get(r.headers["location"]).status_code == 200


def test_runs_page_has_start_form(auth):
    html = auth.get("/runs").text
    assert 'action="/runs"' in html and 'name="sid"' in html and 'value="XYZ"' in html


def test_start_unknown_sid_shows_banner_once(auth, paths):  # noqa: F811
    r = post(auth, "/runs", sid="ABC")
    assert r.status_code == 303 and r.headers["location"] == "/runs"
    first = auth.get("/runs").text
    assert "ABC" in alert(first)
    assert open_store(paths).list_runs() == []
    assert "ABC" not in alert(auth.get("/runs").text)   # tek kullanımlık


def test_start_flash_escaped(auth):
    post(auth, "/runs", sid="<b>x</b>")
    html = auth.get("/runs").text
    assert "<b>x</b>" not in html and "&lt;b&gt;x&lt;/b&gt;" in alert(html)


# --- ilerle ---

def test_advance_runs_in_background(auth, app, paths, db, run_id, factory):  # noqa: F811
    r = post(auth, f"/runs/{run_id}/advance")
    assert r.status_code == 303 and r.headers["location"] == f"/runs/{run_id}"
    app.state.worker.wait(run_id)
    assert step(paths, run_id, "sistem_ayakta", "pre").status == "ok"
    last = actions(db, run_id)[-1]
    assert last[:2] == (USER, "advance") and last[2] == open_store(paths).get_run(run_id).state
    assert factory.calls == 1


def test_worker_thread_named_and_daemon(paths, db, run_id):  # noqa: F811
    f = Factory(gate=True)
    worker = Worker(paths, f, db)
    assert worker.advance(run_id, USER) is True
    assert f.started.wait(10)
    t = next(t for t in threading.enumerate() if t.name == f"advance-{run_id}")
    assert t.daemon and worker.is_running(run_id)
    f.release.set()
    worker.wait(run_id)
    assert not worker.is_running(run_id)


def test_second_advance_while_running_is_rejected(auth, app, paths, db, run_id):  # noqa: F811
    gated = Factory(gate=True)
    app.state.worker = Worker(paths, gated, db)
    assert post(auth, f"/runs/{run_id}/advance").status_code == 303
    assert gated.started.wait(10)

    r = post(auth, f"/runs/{run_id}/advance")
    assert r.status_code == 303
    page = auth.get(f"/runs/{run_id}").text
    assert LOCKED in alert(page)
    assert "Çalışıyor" in page
    partial = steps_html(auth, run_id)
    buttons = re.findall(r"<button[^>]*>", partial)
    assert buttons and all("disabled" in b for b in buttons)
    assert 'hx-trigger="every 2s"' in partial

    # Senkron işlemler de reddedilir; durum değişmez.
    post(auth, f"/runs/{run_id}/steps/sistem_ayakta/pre/skip", reason="neden")
    assert LOCKED in alert(auth.get(f"/runs/{run_id}").text)

    gated.release.set()
    app.state.worker.wait(run_id)
    assert gated.calls == 1
    assert [a for _, a, _ in actions(db, run_id)].count("advance") == 1
    partial = steps_html(auth, run_id)
    assert re.search(r'action="/runs/%d/advance"[^>]*>\s*<input[^>]*>\s*<button type="submit">'
                     % run_id, partial)


def test_advance_runner_exception_is_contained(auth, app, paths, db, run_id):  # noqa: F811
    def boom(command, stdin):
        raise RuntimeError("bağlantı koptu")

    app.state.worker = Worker(paths, lambda system: FakeRunner(boom), db)
    assert post(auth, f"/runs/{run_id}/advance").status_code == 303
    app.state.worker.wait(run_id)
    assert auth.get("/").status_code == 200
    user, action, detail = actions(db, run_id)[-1]
    assert (user, action) == (USER, "advance_error") and "bağlantı koptu" in detail
    page = auth.get(f"/runs/{run_id}").text
    assert "bağlantı koptu" in alert(page)
    # Yoklama yanıtı bant bölgesini de günceller (htmx oob).
    assert re.search(r'id="run-alerts" hx-swap-oob="true"[^>]*>.*bağlantı koptu',
                     steps_html(auth, run_id), re.S)


def test_advance_factory_exception_is_contained(auth, app, paths, db, run_id):  # noqa: F811
    def bad_factory(system):
        raise ValueError("anahtar yok")

    app.state.worker = Worker(paths, bad_factory, db)
    post(auth, f"/runs/{run_id}/advance")
    app.state.worker.wait(run_id)
    assert actions(db, run_id)[-1][1:] == ("advance_error", "anahtar yok")


def test_advance_error_banner_cleared_by_later_success(auth, app, paths, db, run_id):  # noqa: F811
    db.audit(USER, "advance_error", run_id, "eski hata")
    assert "eski hata" in alert(auth.get(f"/runs/{run_id}").text)
    db.audit(USER, "advance", run_id, "PRE")
    assert "eski hata" not in alert(auth.get(f"/runs/{run_id}").text)


def test_engine_locked_banner(auth, app, paths, db, run_id):  # noqa: F811
    db.audit(USER, "advance_error", run_id, LOCKED)
    banner = alert(auth.get(f"/runs/{run_id}").text)
    assert LOCKED in banner and "İlerletme hatası" not in banner


# --- restore onayı ---

def test_confirm_restore_wrong_sid(auth, paths, db, run_id):  # noqa: F811
    open_store(paths).set_run_state(run_id, "WAIT_RESTORE")
    r = post(auth, f"/runs/{run_id}/confirm-restore", sid_confirm="xyz")
    assert r.status_code == 303
    assert open_store(paths).get_run(run_id).state == "WAIT_RESTORE"
    assert "SID eşleşmiyor" in alert(auth.get(f"/runs/{run_id}").text)
    assert actions(db, run_id)[-1][:2] == (USER, "confirm_restore_rejected")


def test_confirm_restore_right_sid(auth, paths, db, run_id):  # noqa: F811
    open_store(paths).set_run_state(run_id, "WAIT_RESTORE")
    page = auth.get(f"/runs/{run_id}").text
    assert 'name="sid_confirm"' in page and "RFC import" in page
    r = post(auth, f"/runs/{run_id}/confirm-restore", sid_confirm="XYZ")
    assert r.status_code == 303 and r.headers["location"] == f"/runs/{run_id}"
    assert open_store(paths).get_run(run_id).state == "POST"
    assert actions(db, run_id)[-1][:2] == (USER, "confirm_restore")


def test_confirm_restore_wrong_state_banner(auth, paths, db, run_id):  # noqa: F811
    post(auth, f"/runs/{run_id}/confirm-restore", sid_confirm="XYZ")
    assert open_store(paths).get_run(run_id).state == "PRE"
    assert "Restore onayı" in alert(auth.get(f"/runs/{run_id}").text)


# --- adım işlemleri ---

def test_skip_requires_reason(auth, paths, db, run_id):  # noqa: F811
    r = post(auth, f"/runs/{run_id}/steps/versiyonlar/pre/skip", reason="   ")
    assert r.status_code == 303
    assert step(paths, run_id, "versiyonlar", "pre").status == "pending"
    assert "gerekçe" in alert(auth.get(f"/runs/{run_id}").text)
    assert "skip" not in [a for _, a, _ in actions(db, run_id)]


def test_skip_with_reason(auth, paths, db, run_id):  # noqa: F811
    page = auth.get(f"/runs/{run_id}").text
    assert re.search(r'name="reason"[^>]*required', page)
    post(auth, f"/runs/{run_id}/steps/versiyonlar/pre/skip", reason="bu sistemde yok")
    row = step(paths, run_id, "versiyonlar", "pre")
    assert (row.status, row.message) == ("skipped", "bu sistemde yok")
    assert actions(db, run_id)[-1][:2] == (USER, "skip")
    assert "bu sistemde yok" in actions(db, run_id)[-1][2]


def test_skip_pending_in_future_phase_rejected(auth, paths, db, run_id):  # noqa: F811
    post(auth, f"/runs/{run_id}/steps/uconcockpit_kontrol/post/skip", reason="erken")
    assert step(paths, run_id, "uconcockpit_kontrol", "post").status == "pending"
    assert "sırası gelmemiş" in alert(auth.get(f"/runs/{run_id}").text)
    assert "skip" not in [a for _, a, _ in actions(db, run_id)]


def test_skip_pending_in_wait_restore_rejected(auth, paths, db, run_id):  # noqa: F811
    open_store(paths).set_run_state(run_id, "WAIT_RESTORE")
    post(auth, f"/runs/{run_id}/steps/uconcockpit_kontrol/post/skip", reason="erken")
    assert step(paths, run_id, "uconcockpit_kontrol", "post").status == "pending"
    assert "sırası gelmemiş" in alert(auth.get(f"/runs/{run_id}").text)
    assert "skip" not in [a for _, a, _ in actions(db, run_id)]


def test_skip_pending_in_current_phase_still_works(auth, paths, db, run_id):  # noqa: F811
    open_store(paths).set_run_state(run_id, "POST")
    post(auth, f"/runs/{run_id}/steps/uconcockpit_kontrol/post/skip", reason="yok")
    assert step(paths, run_id, "uconcockpit_kontrol", "post").status == "skipped"
    assert actions(db, run_id)[-1][:2] == (USER, "skip")


def test_skip_failed_step_outside_current_phase_still_works(auth, paths, run_id):  # noqa: F811
    store = open_store(paths)
    store.set_step(run_id, "versiyonlar", "pre", "failed", "hata")
    store.set_run_state(run_id, "WAIT_RESTORE")
    assert f"/runs/{run_id}/steps/versiyonlar/pre/skip" in auth.get(f"/runs/{run_id}").text
    post(auth, f"/runs/{run_id}/steps/versiyonlar/pre/skip", reason="gerek yok")
    assert step(paths, run_id, "versiyonlar", "pre").status == "skipped"


def test_no_skip_form_for_future_phases(auth, paths, run_id):  # noqa: F811
    page = auth.get(f"/runs/{run_id}").text
    assert f"/runs/{run_id}/steps/versiyonlar/pre/skip" in page
    assert not re.search(rf"/runs/{run_id}/steps/[a-z0-9_]+/(post|check)/skip", page)
    open_store(paths).set_run_state(run_id, "WAIT_RESTORE")
    page = auth.get(f"/runs/{run_id}").text
    assert not re.search(rf"/runs/{run_id}/steps/[a-z0-9_]+/(pre|post|check)/skip", page)


def test_done_on_non_waiting_step(auth, paths, run_id):  # noqa: F811
    post(auth, f"/runs/{run_id}/steps/versiyonlar/pre/done", note="")
    assert step(paths, run_id, "versiyonlar", "pre").status == "pending"
    assert "beklemede değil" in alert(auth.get(f"/runs/{run_id}").text)


def test_done_on_waiting_step(auth, paths, db, run_id):  # noqa: F811
    open_store(paths).set_step(run_id, "spnego", "pre", "waiting", "talimat")
    page = auth.get(f"/runs/{run_id}").text
    assert f'action="/runs/{run_id}/steps/spnego/pre/done"' in page
    post(auth, f"/runs/{run_id}/steps/spnego/pre/done", note="yapıldı")
    row = step(paths, run_id, "spnego", "pre")
    assert (row.status, row.message) == ("ok", "yapıldı")
    assert actions(db, run_id)[-1][:2] == (USER, "done")


def test_retry_failed_step(auth, paths, db, run_id):  # noqa: F811
    open_store(paths).set_step(run_id, "versiyonlar", "pre", "failed", "hata")
    page = auth.get(f"/runs/{run_id}").text
    assert f'action="/runs/{run_id}/steps/versiyonlar/pre/retry"' in page
    post(auth, f"/runs/{run_id}/steps/versiyonlar/pre/retry")
    assert step(paths, run_id, "versiyonlar", "pre").status == "pending"
    assert actions(db, run_id)[-1][:2] == (USER, "retry")


def test_retry_non_failed_banner(auth, paths, run_id):  # noqa: F811
    post(auth, f"/runs/{run_id}/steps/versiyonlar/pre/retry")
    assert "başarısız" in alert(auth.get(f"/runs/{run_id}").text)


def test_button_visibility(auth, paths, run_id):  # noqa: F811
    store = open_store(paths)
    page = auth.get(f"/runs/{run_id}").text
    assert f'action="/runs/{run_id}/advance"' in page
    assert "confirm-restore" not in page
    assert "/retry" not in page and "/done" not in page
    assert f'action="/runs/{run_id}/steps/versiyonlar/pre/skip"' in page   # pending
    store.set_step(run_id, "versiyonlar", "pre", "ok")
    assert "steps/versiyonlar/pre/skip" not in auth.get(f"/runs/{run_id}").text
    store.set_run_state(run_id, "WAIT_RESTORE")
    page = auth.get(f"/runs/{run_id}").text
    assert f'action="/runs/{run_id}/advance"' not in page
    assert f'action="/runs/{run_id}/confirm-restore"' in page
    store.set_run_state(run_id, "DONE")
    page = auth.get(f"/runs/{run_id}").text
    assert "/advance" not in page and "confirm-restore" not in page


def test_manual_waiting_shows_instructions_and_pre_tables(auth, paths, run_id):  # noqa: F811
    pre = paths.data / "runs" / str(run_id) / "snapshot" / "httpurlloc" / "pre"
    pre.mkdir(parents=True)
    (pre / "HTTPURLLOC.json").write_text(json.dumps({
        "columns": ["PROTOCOL", "HOST"],
        "rows": [{"PROTOCOL": "HTTPS", "HOST": "eski-portal.ornek"}]}), encoding="utf-8")
    open_store(paths).set_step(run_id, "uconcockpit_kontrol", "post", "waiting",
                               "UCONCOCKPIT işlem kodunda ayarları Ön hazırlık kaydıyla "
                               "karşılaştırıp düzeltin.")
    page = auth.get(f"/runs/{run_id}").text
    assert "UCONCOCKPIT işlem kodunda" in page
    assert "HTTPURLLOC" in page and "eski-portal.ornek" in page and "PROTOCOL" in page


# --- doğrulama ve güvenlik ---

def action_urls(run_id):
    base = f"/runs/{run_id}"
    return [("/runs", {"sid": "XYZ"}), (f"{base}/advance", {}),
            (f"{base}/confirm-restore", {"sid_confirm": "XYZ"}),
            (f"{base}/steps/spnego/pre/done", {"note": "x"}),
            (f"{base}/steps/versiyonlar/pre/retry", {}),
            (f"{base}/steps/versiyonlar/pre/skip", {"reason": "x"})]


@pytest.mark.parametrize("i", range(6))
@pytest.mark.parametrize("csrf", [None, "yanlis"])
def test_post_without_csrf_is_403(auth, app, paths, db, run_id, factory, i, csrf):  # noqa: F811
    store = open_store(paths)
    store.set_run_state(run_id, "WAIT_RESTORE")
    store.set_step(run_id, "spnego", "pre", "waiting", "t")
    store.set_step(run_id, "versiyonlar", "pre", "failed", "h")
    before = (store.list_runs(), store.steps(run_id), db.audit_rows())
    url, data = action_urls(run_id)[i]
    if csrf:
        data = {**data, "csrf": csrf}
    r = auth.post(url, data=data, follow_redirects=False)
    assert r.status_code == 403
    assert not app.state.worker.is_running(run_id) and factory.calls == 0
    assert (store.list_runs(), store.steps(run_id), db.audit_rows()) == before


def test_post_anonymous_redirects_to_login(app, run_id):
    client = TestClient(app)
    for url, data in action_urls(run_id):
        r = client.post(url, data=data, follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"] == "/login", url


@pytest.mark.parametrize("url", ["/runs/999/advance", "/runs/999/confirm-restore",
                                 "/runs/999/steps/versiyonlar/pre/retry",
                                 "/runs/1/steps/Versiyonlar/pre/retry",
                                 "/runs/1/steps/versiyonlar/PRE/retry",
                                 "/runs/1/steps/versiyonlar/sonra/skip",
                                 "/runs/1/steps/a-b/pre/done"])
def test_invalid_run_step_phase_404(auth, run_id, url, factory):
    r = post(auth, url, reason="x", sid_confirm="XYZ")
    assert r.status_code == 404 and "bulunamadı" in r.text
    assert factory.calls == 0


def test_audit_page_turkish_labels(auth, paths, db, run_id):  # noqa: F811
    db.audit(USER, "confirm_restore_rejected", run_id, "ABC")
    db.audit(USER, "advance_error", run_id, "x")
    for url in (f"/runs/{run_id}/audit", f"/runs/{run_id}/report"):
        html = auth.get(url).text
        for label in ("Başlatıldı", "Restore onayı reddedildi", "İlerletme hatası"):
            assert label in html, (url, label)


def test_flash_is_per_session(app, paths, run_id):  # noqa: F811
    a, b = TestClient(app), TestClient(app)
    for c in (a, b):
        login(c)
        c.csrf = session_csrf(c)
    post(a, f"/runs/{run_id}/steps/versiyonlar/pre/retry")
    assert "başarısız" not in alert(b.get(f"/runs/{run_id}").text)
    assert "başarısız" in alert(a.get(f"/runs/{run_id}").text)


def test_static_app_js(app):
    assert TestClient(app).get("/static/app.js").status_code == 200
