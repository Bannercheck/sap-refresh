"""Uçtan uca (HTTP): giriş → başlat → ilerle → manual onaylar → restore onayı → … → Tamamlandı.

Depodaki katalog ve CLI uçtan uca testinin tablo başına çıktı veren FakeRunner'ı kullanılır.
"""

import re
import shutil
import threading
from pathlib import Path

from fastapi.testclient import TestClient

from app.service import Paths, open_store
from app.web.auth import hash_password
from app.web.main import create_app
from app.web.webdb import WebDb
from tests.test_e2e import RAW_PASSWORD, make_runner

ROOT = Path(__file__).resolve().parent.parent
USER, PASSWORD = "ayse", "dogru-parola-123"


def test_full_refresh_over_http(tmp_path):
    inv = tmp_path / "inventory"
    inv.mkdir()
    shutil.copy(ROOT / "inventory" / "ORNEK.yaml", inv / "XYZ.yaml")
    paths = Paths(inventory=inv, catalog=ROOT / "steps", data=tmp_path / "data")
    paths.data.mkdir()
    WebDb(paths.data / "web.db").add_user(USER, hash_password(PASSWORD))
    state: dict = {}
    runner = make_runner(state)
    app = create_app(paths, runner_factory=lambda system: runner, secure_cookies=False)
    client = TestClient(app)
    store = open_store(paths)
    visited: list[str] = []

    def get(url):
        r = client.get(url)
        assert r.status_code == 200, url
        visited.append(r.text)
        return r.text

    login_csrf = re.search(r'name="csrf" value="([^"]+)"', get("/login")).group(1)
    r = client.post("/login", data={"username": USER, "password": PASSWORD, "csrf": login_csrf},
                    follow_redirects=False)
    assert r.status_code == 303
    csrf = re.search(r'"X-CSRF-Token": "([^"]+)"', get("/")).group(1)

    def post(url, **data):
        r = client.post(url, data={"csrf": csrf, **data}, follow_redirects=False)
        assert r.status_code == 303, (url, r.text)
        return r.headers["location"]

    location = post("/runs", sid="XYZ")
    run_id = int(location.rsplit("/", 1)[1])

    def drive():
        while True:
            assert f'action="/runs/{run_id}/advance"' in get(location)
            assert post(f"/runs/{run_id}/advance") == location
            app.state.worker.wait(run_id)
            page = get(location)
            get(f"/runs/{run_id}/steps")
            waiting = [s for s in store.steps(run_id) if s.status == "waiting"]
            if not waiting:
                return store.get_run(run_id).state
            for s in waiting:
                assert f'action="/runs/{run_id}/steps/{s.step_id}/{s.phase}/done"' in page
                post(f"/runs/{run_id}/steps/{s.step_id}/{s.phase}/done", note="yapıldı")

    assert drive() == "WAIT_RESTORE"
    assert post(f"/runs/{run_id}/confirm-restore", sid_confirm="XYZ") == location
    state["restored"] = True
    assert drive() == "DONE"

    page = get(location)
    assert re.search(r'aria-current="step"[^>]*>Tamamlandı', page)
    assert {s.status for s in store.steps(run_id)} == {"ok"}

    report = get(f"/runs/{run_id}/report")
    for s in store.steps(run_id):
        assert s.step_id in report
    get(f"/runs/{run_id}/audit")
    get(f"/runs/{run_id}/diff/dbcon")
    get("/")

    for html in visited:
        assert RAW_PASSWORD not in html
    assert not [t for t in threading.enumerate() if t.name.startswith("advance-")]
