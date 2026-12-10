"""Web: Yönetim > Kullanıcılar, Parolamı değiştir, ilk girişte zorunlu değişim, kapalı kullanıcı."""

import re
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from app.web.auth import hash_password
from app.web.main import create_app
from app.web.webdb import WebDb
from tests.test_web_views import (LOGIN_ERROR, PASSWORD, USER, Clock, auth, client,  # noqa: F401
                                  login, make_client, no_factory, paths, session_csrf)

TEMP = "gecici-parola-1"
NEW = "yepyeni-parola-9"


def wdb(paths):  # noqa: F811
    return WebDb(paths.data / "web.db")


@pytest.fixture
def csrf(auth):  # noqa: F811
    return session_csrf(auth)


def page_csrf(client, url):  # noqa: F811
    return re.search(r'"X-CSRF-Token": "([^"]+)"', client.get(url).text).group(1)


def add(auth, csrf, name="ali", pw=TEMP, pw2=None):  # noqa: F811
    return auth.post("/admin/users", data={"csrf": csrf, "name": name, "password": pw,
                                           "password2": pw if pw2 is None else pw2},
                     follow_redirects=False)


@pytest.mark.parametrize("url", ["/admin/users", "/admin/users/ayse", "/password"])
def test_anonymous_redirected(client, url):  # noqa: F811
    r = client.get(url, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/login"


def test_nav_has_admin(auth):  # noqa: F811
    text = auth.get("/").text
    assert '<a href="/admin/users">Yönetim</a>' in text
    assert 'href="/password"' in text


def test_users_page_lists(auth, paths):  # noqa: F811
    r = auth.get("/admin/users")
    assert r.status_code == 200
    assert 'aria-current="page">Yönetim<' in r.text
    assert ">Kullanıcılar<" in r.text and USER in r.text and "Aktif" in r.text
    for name in ("name", "password", "password2"):
        assert f'<label for="f-{name}">' in r.text


def test_add_requires_csrf(auth, paths):  # noqa: F811
    r = auth.post("/admin/users", data={"name": "ali", "password": TEMP, "password2": TEMP},
                  follow_redirects=False)
    assert r.status_code == 403 and wdb(paths).get_user("ali") is None


def test_add_user_audited_no_password_logged(auth, csrf, paths):  # noqa: F811
    r = add(auth, csrf)
    assert r.status_code == 303 and r.headers["location"] == "/admin/users"
    u = wdb(paths).get_user("ali")
    assert u.must_change and u.active
    a = wdb(paths).audit_rows()[0]
    assert (a.user, a.action, a.detail) == (USER, "user_add", "ali")
    page = auth.get("/admin/users").text
    assert "Kullanıcı eklendi: ali" in page and "Parola değiştirmeli" in page
    assert TEMP not in page
    for row in wdb(paths).audit_rows():
        assert TEMP not in row.detail


def test_add_user_errors_422(auth, csrf, paths):  # noqa: F811
    r = add(auth, csrf, name="Kötü Ad", pw="kisa", pw2="baska")
    assert r.status_code == 422
    assert 'aria-invalid="true"' in r.text and "en az 12" in r.text
    assert 'value="Kötü Ad"' in r.text and "kisa" not in r.text.split("<main")[1].replace(
        "en az", "")
    r = add(auth, csrf, name="ayse")
    assert r.status_code == 422 and "zaten var" in r.text


def test_first_login_forces_password_change(auth, csrf, paths):  # noqa: F811
    add(auth, csrf)
    c = make_client(paths)
    r = login(c, password=TEMP, user="ali")
    assert r.status_code == 303 and r.headers["location"] == "/password"
    for url in ("/", "/runs", "/admin/users", "/systems"):
        r = c.get(url, follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"] == "/password", url
    r = c.get("/", headers={"HX-Request": "true"}, follow_redirects=False)
    assert r.status_code == 403 and r.headers["hx-redirect"] == "/password"
    pc = page_csrf(c, "/password")
    r = c.post("/runs", data={"csrf": pc, "sid": "XYZ"}, follow_redirects=False)
    assert r.status_code == 403
    page = c.get("/password").text
    assert "Yeni parola belirleyin" in page and '<nav class="site-nav"' not in page
    # geçici parolayla aynı yeni parola reddedilir
    r = c.post("/password", data={"csrf": pc, "current": TEMP, "new": TEMP, "new2": TEMP},
               follow_redirects=False)
    assert r.status_code == 422 and "eski parolayla aynı" in r.text
    old_cookie = c.cookies.get("sr_session")
    r = c.post("/password", data={"csrf": pc, "current": TEMP, "new": NEW, "new2": NEW},
               follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/"
    assert c.cookies.get("sr_session") != old_cookie
    assert c.get("/", follow_redirects=False).status_code == 200
    assert not wdb(paths).get_user("ali").must_change
    assert wdb(paths).audit_rows()[0].action == "password_change"


def test_logout_allowed_while_must_change(auth, csrf, paths):  # noqa: F811
    add(auth, csrf)
    c = make_client(paths)
    login(c, password=TEMP, user="ali")
    pc = page_csrf(c, "/password")
    r = c.post("/logout", data={"csrf": pc}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/login"


def test_change_password_wrong_current_counts_failure(auth, csrf, paths):  # noqa: F811
    for _ in range(5):
        r = auth.post("/password", data={"csrf": csrf, "current": "yanlis-parola",
                                         "new": NEW, "new2": NEW}, follow_redirects=False)
        assert r.status_code == 422
    assert "Hesap hatalı denemeler nedeniyle kilitli; 15 dk sonra" in r.text
    from datetime import datetime, timezone
    assert wdb(paths).is_locked(USER, datetime.now(timezone.utc))


def test_change_password_ends_other_sessions(auth, csrf, paths):  # noqa: F811
    other = make_client(paths)
    login(other)
    assert other.get("/", follow_redirects=False).status_code == 200
    r = auth.post("/password", data={"csrf": csrf, "current": PASSWORD, "new": NEW, "new2": NEW},
                  follow_redirects=False)
    assert r.status_code == 303
    assert other.get("/", follow_redirects=False).status_code == 303
    assert auth.get("/", follow_redirects=False).status_code == 200


def test_disable_enable_unlock_reset(auth, csrf, paths):  # noqa: F811
    add(auth, csrf)
    other = make_client(paths)
    login(other, password=TEMP, user="ali")
    r = auth.post("/admin/users/ali/disable", data={"csrf": csrf}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/admin/users/ali"
    assert not wdb(paths).get_user("ali").active
    assert other.get("/password", follow_redirects=False).status_code == 303  # oturum kapandı
    assert login(other, password=TEMP, user="ali").status_code == 401
    assert LOGIN_ERROR in login(other, password=TEMP, user="ali").text
    assert "Kapalı" in auth.get("/admin/users").text
    auth.post("/admin/users/ali/enable", data={"csrf": csrf})
    assert wdb(paths).get_user("ali").active
    from datetime import datetime, timezone
    now = datetime.now(timezone.utc)
    for _ in range(5):
        wdb(paths).record_failure("ali", now)
    assert "Kilitli" in auth.get("/admin/users").text
    auth.post("/admin/users/ali/unlock", data={"csrf": csrf})
    assert not wdb(paths).is_locked("ali", now)
    r = auth.post("/admin/users/ali/reset", data={"csrf": csrf, "password": "baska-gecici-1",
                                                  "password2": "baska-gecici-1"},
                  follow_redirects=False)
    assert r.status_code == 303 and wdb(paths).get_user("ali").must_change
    actions = [a.action for a in wdb(paths).audit_rows()][:4]
    assert actions == ["user_reset", "user_unlock", "user_enable", "user_disable"]
    assert all(a.detail == "ali" for a in wdb(paths).audit_rows()[:4])


def test_disable_self_and_last_rejected(auth, csrf, paths):  # noqa: F811
    r = auth.post(f"/admin/users/{USER}/disable", data={"csrf": csrf}, follow_redirects=False)
    assert r.status_code == 409 and "Kendinizi kapatamazsınız" in r.text
    assert wdb(paths).get_user(USER).active


def test_reset_errors_and_unknown(auth, csrf, paths):  # noqa: F811
    add(auth, csrf)
    r = auth.post("/admin/users/ali/reset", data={"csrf": csrf, "password": "kisa",
                                                  "password2": "kisa"})
    assert r.status_code == 422 and "en az 12" in r.text
    assert auth.get("/admin/users/yok").status_code == 404
    assert auth.post("/admin/users/yok/disable", data={"csrf": csrf}).status_code == 404
    assert auth.post("/admin/users/ali/zzz", data={"csrf": csrf}).status_code in (404, 405)


def test_disabled_and_locked_and_unknown_same_message(paths):  # noqa: F811
    db = wdb(paths)
    db.add_user("kapali", hash_password(PASSWORD))
    from app import users
    users.set_active(db, None, "kapali", False)
    texts = []
    for name, pw in (("kapali", PASSWORD), ("yok", PASSWORD), (USER, "yanlis-parola")):
        r = login(make_client(paths), password=pw, user=name)
        assert r.status_code == 401
        texts.append(re.search(r'flash-error">.*?<span>(.*?)</span>', r.text, re.S).group(1))
    assert len(set(texts)) == 1 and texts[0] == LOGIN_ERROR


def test_session_idle_30_min_and_polling(paths):  # noqa: F811
    clock = Clock()
    app = create_app(paths, runner_factory=no_factory, secure_cookies=False, now=clock)
    c = TestClient(app)
    assert login(c).status_code == 303
    clock.at += timedelta(minutes=29)
    assert c.get("/", follow_redirects=False).status_code == 200
    clock.at += timedelta(minutes=30)
    assert c.get("/", follow_redirects=False).status_code == 303


def test_last_login_shown(auth, paths):  # noqa: F811
    assert wdb(paths).get_user(USER).last_login is not None


def test_expired_session_notice_on_login(paths):  # noqa: F811
    clock = Clock()
    app = create_app(paths, runner_factory=no_factory, secure_cookies=False, now=clock)
    c = TestClient(app)
    assert "Oturum süresi doldu" not in c.get("/login").text
    assert login(c).status_code == 303
    clock.at += timedelta(minutes=31)
    r = c.get("/runs", headers={"HX-Request": "true"}, follow_redirects=False)
    assert r.status_code == 401 and r.headers["hx-redirect"] == "/login"
    page = c.get("/login").text
    assert "Oturum süresi doldu; süren işlem arka planda devam ediyor olabilir" in page
    assert "Oturum süresi doldu" not in c.get("/login").text  # tek seferlik


def test_no_expired_notice_without_cookie_or_after_logout(auth, csrf):  # noqa: F811
    r = auth.post("/logout", data={"csrf": csrf})
    assert "Oturum süresi doldu" not in r.text
