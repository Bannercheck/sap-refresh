"""Web: Yönetim > Güncelleme (paket yükleme, istek dosyası, sonuç). Root tarafı
scripts/package_e2e.sh'de sınanır."""

import hashlib
import json
import os
import re
import stat

import pytest
from fastapi.testclient import TestClient

from app import update_request as upd
from app.service import build_engine
from app.web.main import create_app
from app.web.webdb import WebDb
from tests.test_web_views import PASSWORD, USER, login, no_factory, paths  # noqa: F401

PKG = b"\x1f\x8b" + os.urandom(5000)
SHA = hashlib.sha256(PKG).hexdigest()
REQ_RE = re.compile(r'^\{"format":1,"id":"[0-9a-f]{32}","package":"([0-9a-f]{64})\.tar\.gz",'
                    r'"sha256":"([0-9a-f]{64})","user":"[a-z0-9_.-]{2,32}",'
                    r'"time":"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ"\}\n$')


@pytest.fixture
def conf(tmp_path):
    c = tmp_path / "sap-refresh.conf"
    c.write_text(': "${SAP_REFRESH_PREFIX:=/opt/sap-refresh}"\n'
                 ': "${SAP_REFRESH_WEB_UPDATE:=1}"\n')
    return c


@pytest.fixture
def prefix(tmp_path):
    p = tmp_path / "opt"
    (p / "releases" / "0.0.9").mkdir(parents=True)
    os.symlink("releases/0.0.9", p / "previous")
    return p


def mk(paths, conf=None, prefix=None):  # noqa: F811
    app = create_app(paths, runner_factory=no_factory, secure_cookies=False,
                     update_conf=conf, install_prefix=prefix)
    c = TestClient(app)
    assert login(c).status_code == 303
    return c


@pytest.fixture
def auth(paths, conf, prefix):  # noqa: F811
    return mk(paths, conf, prefix)


def csrf_of(c):
    return re.search(r'"X-CSRF-Token": "([^"]+)"', c.get("/admin/update").text).group(1)


def upload(c, sha=SHA, password=PASSWORD, data=PKG, csrf=None, files_first=False):
    fields = {"csrf": csrf_of(c) if csrf is None else csrf, "sha256": sha, "password": password}
    if files_first:
        # dosya alanlardan önce: elle gövde
        boundary = "sinir123"
        body = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"package\"; "
                f"filename=\"a.tar.gz\"\r\nContent-Type: application/gzip\r\n\r\n").encode()
        body += data + b"\r\n"
        for k, v in fields.items():
            body += (f"--{boundary}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n"
                     f"{v}\r\n").encode()
        body += f"--{boundary}--\r\n".encode()
        return c.post("/admin/update", content=body, follow_redirects=False,
                      headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
    return c.post("/admin/update", data=fields, files={"package": ("../../x.tar.gz", data)},
                  follow_redirects=False)


def udir(paths):  # noqa: F811
    return paths.data / "updates"


def files(paths):  # noqa: F811
    d = udir(paths)
    return sorted(p.name for p in d.iterdir()) if d.exists() else []


def audit(paths):  # noqa: F811
    return WebDb(paths.data / "web.db").audit_rows()


def test_nav_tab_and_page_available(auth):
    r = auth.get("/admin/update")
    assert r.status_code == 200
    t = r.text
    assert 'href="/admin/update" aria-current="page"' in t
    assert "Kurulu sürüm" in t and "0.0.9" in t
    for name in ("package", "sha256", "password"):
        assert f'<label for="f-{name}">' in t
    assert 'enctype="multipart/form-data"' in t
    assert "giriş yapabilen her kullanıcı" in t
    # alanlar dosyadan önce gelmeli (sunucu bunu şart koşar)
    assert t.index('name="sha256"') < t.index('name="package"')
    assert t.index('name="password"') < t.index('name="package"')


def test_unavailable_shows_command(paths):  # noqa: F811
    c = mk(paths)
    t = c.get("/admin/update").text
    assert "sap-refresh-update" in t and 'name="package"' not in t
    assert "Arayüzden güncelleme bu kurulumda kapalı" in t and "install.sh --web-update" in t
    assert "Kurulu sürüm" in t
    r = c.post("/admin/update", data={"csrf": csrf_of(c)}, files={"package": ("a", PKG)})
    assert r.status_code == 409 and files(paths) == []


def test_upload_writes_package_and_request(auth, paths):  # noqa: F811
    r = upload(auth, sha=SHA.upper())
    assert r.status_code == 303 and r.headers["location"] == "/admin/update"
    d = udir(paths)
    assert stat.S_IMODE(d.stat().st_mode) == 0o700
    assert files(paths) == [f"{SHA}.tar.gz", "request.json"]
    pkg = d / f"{SHA}.tar.gz"
    assert pkg.read_bytes() == PKG and stat.S_IMODE(pkg.stat().st_mode) == 0o600
    text = (d / "request.json").read_text()
    m = REQ_RE.fullmatch(text)
    assert m and m.group(1) == m.group(2) == SHA
    assert json.loads(text)["user"] == USER
    assert stat.S_IMODE((d / "request.json").stat().st_mode) == 0o600
    a = audit(paths)[0]
    assert (a.user, a.action, a.detail) == (USER, "update_request", SHA)
    assert PASSWORD not in "".join(x.detail for x in audit(paths))
    page = auth.get("/admin/update").text
    assert "Bekleyen istek" in page and 'name="package"' not in page
    # bekleyen istek varken ikincisi reddedilir
    r = upload(auth)
    assert r.status_code == 409 and "Bekleyen" in r.text


def test_sha_mismatch_deletes(auth, paths):  # noqa: F811
    r = upload(auth, sha="0" * 64)
    assert r.status_code == 422 and "uyuşmuyor" in r.text
    assert files(paths) == []


def test_bad_sha_format_rejected_before_writing(auth, paths):  # noqa: F811
    r = upload(auth, sha="abc")
    assert r.status_code == 422 and "64" in r.text and files(paths) == []


def test_size_limit_during_stream(auth, paths):  # noqa: F811
    auth.app.state.update_max_size = 1000
    r = upload(auth)
    assert r.status_code == 413 and "çok büyük" in r.text
    assert files(paths) == []


def test_wrong_password_counts_failure(auth, paths):  # noqa: F811
    r = upload(auth, password="yanlis-parola")
    assert r.status_code == 422 and "Parola hatalı" in r.text and files(paths) == []
    import sqlite3
    with sqlite3.connect(paths.data / "web.db") as c:
        assert c.execute("SELECT failures FROM users WHERE name = ?", (USER,)).fetchone()[0] == 1


def test_csrf_required(auth, paths):  # noqa: F811
    r = upload(auth, csrf="yanlis")
    assert r.status_code == 403 and files(paths) == []


def test_file_before_fields_rejected(auth, paths):  # noqa: F811
    r = upload(auth, files_first=True)
    assert r.status_code == 403 and files(paths) == []  # CSRF dosyadan önce gelmedi


def test_open_run_rejects(auth, paths):  # noqa: F811
    build_engine(paths, "XYZ").start()
    page = auth.get("/admin/update").text
    assert "Süren çalıştırma" in page
    r = upload(auth)
    assert r.status_code == 409 and files(paths) == []


def test_result_audited_once_and_shown(auth, paths):  # noqa: F811
    d = upd.updates_dir(paths.data)
    (d / "result.json").write_text(json.dumps({
        "format": 1, "id": "a" * 32, "status": "geri_donuldu", "user": USER, "sha256": SHA,
        "old_version": "0.1.0", "version": "0.1.0", "finished": "2026-12-10T10:00:00Z",
        "log": ["==> güncelleme: 0.1.0 -> 0.2.0", "<script>x</script>"]}))
    t = auth.get("/admin/update").text
    assert "Geri dönüldü" in t and "&lt;script&gt;x&lt;/script&gt;" in t
    auth.get("/admin/update")
    rows = [a for a in audit(paths) if a.action.startswith("update_")]
    assert [(a.action, a.detail) for a in rows] == [("update_reverted", "0.1.0 -> 0.1.0")]
    assert files(paths) == ["last_result.json"]


def test_bad_result_ignored(auth, paths):  # noqa: F811
    d = upd.updates_dir(paths.data)
    (d / "result.json").write_text('{"status": "hack"}')
    assert auth.get("/admin/update").status_code == 200
    assert not [a for a in audit(paths) if a.action.startswith("update_")]


def test_updates_dir_symlink_refused(tmp_path):
    (tmp_path / "x").mkdir()
    os.symlink(tmp_path / "x", tmp_path / "updates")
    with pytest.raises(upd.UploadError):
        upd.updates_dir(tmp_path)


def test_request_line_strict():
    from datetime import datetime, timezone
    line = upd._request_line("b" * 32, SHA, "ayse", datetime(2026, 1, 2, 3, 4, 5,
                                                              tzinfo=timezone.utc))
    assert REQ_RE.fullmatch(line)


# --- inceleme düzeltmeleri ---

def test_startup_cleans_partial_files(paths, conf, prefix):  # noqa: F811
    d = upd.updates_dir(paths.data)
    for name in (".upload-abc", ".request-abc", ".result-abc"):
        (d / name).write_text("x")
    (d / "last_result.json").write_text("{}")
    mk(paths, conf, prefix)
    assert files(paths) == ["last_result.json"]


def test_link_error_cleans_package(auth, paths, monkeypatch):  # noqa: F811
    def boom(*a, **k):
        raise PermissionError("yok")
    monkeypatch.setattr(upd.os, "link", boom)
    r = upload(auth)
    assert r.status_code == 500 and "yazılamadı" in r.text
    assert files(paths) == []


def test_malformed_multipart_400(auth, paths):  # noqa: F811
    csrf = csrf_of(auth)
    body = (f'--b\r\nContent-Disposition: form-data; name="csrf"\r\n\r\n{csrf}\r\n'
            '--b\r\nBad Header Line\r\n\r\nx\r\n--b--\r\n').encode()
    r = auth.post("/admin/update", content=body,
                  headers={"Content-Type": "multipart/form-data; boundary=b"})
    assert r.status_code == 400 and "Form biçimi bozuk" in r.text
    assert files(paths) == []


def test_receive_time_limit(tmp_path):
    import asyncio

    async def slow():
        yield (b'--b\r\nContent-Disposition: form-data; name="package"; filename="a"\r\n\r\n'
               b"abc")
        await asyncio.sleep(5)
        yield b"\r\n--b--\r\n"

    async def ok(fields):
        return None

    async def run():
        return await upd.receive(slow(), "multipart/form-data; boundary=b", tmp_path, ok,
                                 time_limit=0.2)
    with pytest.raises(upd.UploadError) as e:
        asyncio.run(run())
    assert e.value.status == 408 and list(tmp_path.iterdir()) == []
