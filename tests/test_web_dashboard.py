"""Dashboard sayfası (/) ve çalıştırma listesinin /runs'a taşınması."""

import re

import pytest
from fastapi.testclient import TestClient

from app.rfcsdk import SdkStatus
from app.service import build_engine, open_store
from app.web.main import create_app
from app.web.webdb import WebDb
from tests.test_web_views import USER, login, no_factory, paths, run_id  # noqa: F401


class FakeDetector:
    def __init__(self, status):
        self.status, self.calls = status, 0

    def get(self):
        self.calls += 1
        return self.status


MISSING = SdkStatus("eksik", "/usr/local/sap/nwrfcsdk", "", "lib/libsapnwrfc.so bulunamadı")


def make(paths, detector=None):  # noqa: F811
    app = create_app(paths, runner_factory=no_factory, secure_cookies=False,
                     rfcsdk_detector=detector or FakeDetector(MISSING))
    return TestClient(app)


@pytest.fixture
def auth(paths):  # noqa: F811
    client = make(paths)
    assert login(client).status_code == 303
    return client


def csrf_of(client):
    return re.search(r'"X-CSRF-Token": "([^"]+)"', client.get("/").text).group(1)


@pytest.mark.parametrize("url", ["/", "/runs"])
def test_login_required(paths, url):  # noqa: F811
    r = make(paths).get(url, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/login"


def test_login_lands_on_dashboard(paths):  # noqa: F811
    client = make(paths)
    r = login(client)
    assert r.headers["location"] == "/"
    html = client.get("/").text
    assert "<h1>Dashboard</h1>" in html


def test_nav_has_dashboard_and_runs_with_current_marker(auth):
    html = auth.get("/").text
    nav = re.search(r'<nav class="site-nav".*?</nav>', html, re.S).group(0)
    assert re.findall(r'<a href="([^"]+)"', nav) == ["/", "/runs", "/systems", "/catalog",
                                                         "/admin/users"]
    assert '<a href="/" aria-current="page">Dashboard</a>' in nav
    assert '<a href="/runs">Çalıştırmalar</a>' in nav
    nav = re.search(r'<nav class="site-nav".*?</nav>', auth.get("/runs").text, re.S).group(0)
    assert '<a href="/runs" aria-current="page">Çalıştırmalar</a>' in nav


def test_runs_list_moved_to_runs(auth, run_id):  # noqa: F811
    r = auth.get("/runs")
    assert r.status_code == 200 and "<h1>Çalıştırmalar</h1>" in r.text
    assert f'href="/runs/{run_id}"' in r.text and USER in r.text
    assert 'action="/runs"' in r.text


def test_failed_start_returns_to_runs(auth, paths):  # noqa: F811
    r = auth.post("/runs", data={"sid": "ABC", "csrf": csrf_of(auth)}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/runs"
    assert "ABC" in auth.get("/runs").text


def test_empty_dashboard(auth):
    html = auth.get("/").text
    assert "Süren çalıştırma yok" in html and 'href="/runs"' in html
    assert "Henüz çalışmadı" in html
    assert "RFC SDK" in html and "Eksik" in html and "/usr/local/sap/nwrfcsdk" in html
    assert re.search(r'class="stat-value[^"]*">0<', html)


def test_dashboard_with_open_run(auth, paths, run_id):  # noqa: F811
    html = auth.get("/").text
    assert f'href="/runs/{run_id}"' in html and "Çalıştırmaya git" in html
    assert "<progress" in html and "Versiyonlar" in html   # başarısız adım: dikkat listesi
    assert "Ön hazırlık" in html and "Post process" in html and "Kontrol" in html
    assert "Başarısız" in html
    assert "şu an başarısız adım" in html            # Hata kartı: geçmiş değil, bugünkü durum
    assert "şu an başarısız</span>" in html          # adım kartı göstergesi


def test_dashboard_installed_sdk_and_cache_used(paths):  # noqa: F811
    det = FakeDetector(SdkStatus("kurulu", "/opt/sdk", "7.50.11", ""))
    client = make(paths, det)
    login(client)
    html = client.get("/").text
    assert "Kurulu" in html and "7.50.11" in html
    assert det.calls == 1


def test_dashboard_escapes_and_no_inline(auth, paths, run_id):  # noqa: F811
    WebDb(paths.data / "web.db").audit(USER, "start", run_id, "<script>alert(1)</script>")
    html = auth.get("/").text
    assert "<script>alert(1)</script>" not in html and "&lt;script&gt;" in html
    assert not re.search(r"<script(?![^>]*\bsrc=)", html)
    assert "<style" not in html and " style=" not in html


def test_back_links_point_to_runs(auth):
    html = auth.get("/runs/999").text
    assert 'href="/runs"' in html and "Çalıştırmalara dön" in html
    assert 'href="/runs"' in auth.get("/plan/XYZ").text


def test_done_run_on_dashboard(auth, paths):  # noqa: F811
    rid = build_engine(paths, "XYZ").start()
    open_store(paths).set_run_state(rid, "DONE")
    html = auth.get("/").text
    assert "Süren çalıştırma yok" in html and "Tamamlandı" in html


def phase_details(html):
    return re.findall(r'<details class="[^"]*step-phase[^"]*"([^>]*)>\s*<summary[^>]*>(.*?)</summary>',
                      html, re.S)


def test_phases_are_details_closed_without_runs(auth):
    found = phase_details(auth.get("/").text)
    assert len(found) == 3 and all("open" not in attrs for attrs, _ in found)
    for _, summary in found:
        assert "adım" in summary and "açık" in summary and "kapalı" in summary
        assert "şu an başarısız" not in summary


def test_phase_with_failed_step_opens(auth, run_id):  # noqa: F811
    # run_id: Ön hazırlıkta bir adım başarısız
    found = phase_details(auth.get("/").text)
    (pre_attrs, pre_sum), (post_attrs, _), (check_attrs, _) = found
    assert "open" in pre_attrs and "Ön hazırlık" in pre_sum
    assert re.search(r'<span class="badge badge-failed">.*?>1</span> şu an başarısız', pre_sum, re.S)
    assert "open" not in post_attrs and "open" not in check_attrs


class RaisingDetector:
    def get(self):
        raise PermissionError(13, "Permission denied", "/usr/local/sap/nwrfcsdk/lib/libsapnwrfc.so")


def test_dashboard_200_when_detector_raises(paths):  # noqa: F811
    client = make(paths, RaisingDetector())
    login(client)
    r = client.get("/")
    assert r.status_code == 200
    assert "RFC SDK" in r.text and "Bozuk" in r.text and "Permission denied" in r.text


def test_dashboard_200_with_real_cached_detector_on_locked_sdk(paths, tmp_path, monkeypatch):  # noqa: F811
    from app import rfcsdk
    from tests.test_rfcsdk import lock, sdk_dir
    home = sdk_dir(tmp_path / "sap" / "nwrfcsdk")
    unlock = lock(tmp_path, monkeypatch, tmp_path / "sap")
    try:
        monkeypatch.setattr(rfcsdk, "DEFAULT_HOME", home)
        monkeypatch.delenv("SAPNWRFC_HOME", raising=False)
        client = make(paths, rfcsdk.CachedDetector())
        login(client)
        r = client.get("/")
        assert r.status_code == 200
        assert "Bozuk" in r.text and "SDK klasörüne erişilemiyor (izin)" in r.text
    finally:
        unlock()
