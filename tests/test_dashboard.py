"""Dashboard verisi (app/dashboard.py) ve Store'un salt okunur özet sorguları."""

import shutil
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from app import dashboard
from app.engine.store import Store
from app.rfcsdk import SdkStatus
from app.service import Paths, build_engine, load_catalog_full, open_store
from app.web.webdb import WebDb

ROOT = Path(__file__).resolve().parent.parent
SDK = SdkStatus("eksik", "/usr/local/sap/nwrfcsdk", "", "lib/libsapnwrfc.so bulunamadı")


@pytest.fixture
def paths(tmp_path):
    inv = tmp_path / "inventory"
    inv.mkdir()
    for sid in ("XYZ", "ABC"):
        text = (ROOT / "inventory" / "ORNEK.yaml").read_text().replace("XYZ", sid)
        (inv / f"{sid}.yaml").write_text(text)
    cat = tmp_path / "steps"
    shutil.copytree(ROOT / "steps", cat)
    p = Paths(inventory=inv, catalog=cat, data=tmp_path / "data")
    p.data.mkdir()
    return p


def collect(paths):
    return dashboard.collect(paths, open_store(paths), WebDb(paths.data / "web.db"), SDK)


def set_times(paths, run_id, step_id, phase, started, finished):
    with closing(sqlite3.connect(paths.data / "state.db")) as c, c:
        c.execute("UPDATE steps SET started_at = ?, finished_at = ? WHERE run_id = ? AND"
                  " step_id = ? AND phase = ?", (started, finished, run_id, step_id, phase))


def group(d, phase):
    return next(g for g in d["phases"] if g.phase == phase)


def manual_id(paths) -> str:
    return next(s.id for s in load_catalog_full(paths) if s.type == "manual" and s.enabled
                and "pre" in s.phases)


def auto_id(paths) -> str:
    return next(s.id for s in load_catalog_full(paths) if s.type != "manual" and s.enabled
                and "pre" in s.phases)


# --- Store ---

def test_store_summary_empty(tmp_path):
    store = Store(tmp_path / "state.db")
    assert store.step_summary() == {}
    assert store.open_run_steps() == []


def test_store_summary_counts_last_and_average(tmp_path):
    store = Store(tmp_path / "state.db")
    r1 = store.create_run("XYZ", [("a", "pre"), ("b", "pre")])
    r2 = store.create_run("XYZ", [("a", "pre"), ("b", "pre")])
    store.set_step(r1, "a", "pre", "ok")
    store.set_step(r1, "b", "pre", "failed")
    store.set_step(r2, "a", "pre", "skipped")
    with closing(sqlite3.connect(tmp_path / "state.db")) as c, c:
        c.execute("UPDATE steps SET started_at = '2026-01-01T10:00:00+00:00',"
                  " finished_at = '2026-01-01T10:00:30+00:00' WHERE run_id = ? AND step_id = 'a'",
                  (r1,))
    s = store.step_summary()
    a = s[("a", "pre")]
    assert (a.runs, a.ok, a.failed, a.skipped) == (2, 1, 0, 1)
    assert a.last_status == "skipped" and a.last_run_id == r2 and a.last_at
    assert a.avg_seconds == pytest.approx(30)
    b = s[("b", "pre")]
    assert (b.runs, b.failed, b.last_status, b.last_run_id) == (1, 1, "failed", r1)
    assert b.avg_seconds is None
    store.set_run_state(r1, "DONE")
    assert {(r.run_id, r.step_id) for r in store.open_run_steps()} == {(r2, "a"), (r2, "b")}


def test_store_average_uses_only_ok_rows(tmp_path):
    store = Store(tmp_path / "state.db")
    r1 = store.create_run("XYZ", [("a", "pre")])
    r2 = store.create_run("XYZ", [("a", "pre")])
    store.set_step(r1, "a", "pre", "ok")
    store.set_step(r2, "a", "pre", "failed")
    with closing(sqlite3.connect(tmp_path / "state.db")) as c, c:
        c.execute("UPDATE steps SET started_at = '2026-01-01T10:00:00+00:00',"
                  " finished_at = '2026-01-01T10:00:10+00:00' WHERE run_id = ?", (r1,))
        c.execute("UPDATE steps SET started_at = '2026-01-01T10:00:00+00:00',"
                  " finished_at = '2026-01-01T11:00:00+00:00' WHERE run_id = ?", (r2,))
    assert store.step_summary()[("a", "pre")].avg_seconds == pytest.approx(10, abs=0.01)


# --- dashboard ---

def test_empty_dashboard(paths):
    d = collect(paths)
    c = d["counts"]
    assert (c.done, c.total, c.open, c.auto, c.manual, c.failed, c.systems) == (0, 0, 0, 0, 0, 0, 2)
    assert d["open_runs"] == [] and d["audit"] == []
    assert [s["sid"] for s in d["systems"]] == ["ABC", "XYZ"]
    assert all(s["run"] is None for s in d["systems"])
    cards = [card for g in d["phases"] for card in g.cards]
    assert cards and all(card.stats is None for card in cards)
    assert [g.phase for g in d["phases"]] == ["pre", "post", "check"]
    assert not any(g.acik_gelsin for g in d["phases"])   # hiç çalıştırma yok: hepsi kapalı
    assert d["catalog"]["error"] is None
    assert d["catalog"]["on"] + d["catalog"]["off"] == len(load_catalog_full(paths))
    assert d["sdk"] is SDK


def test_counts_and_open_run(paths):
    store = open_store(paths)
    man, auto = manual_id(paths), auto_id(paths)
    done = build_engine(paths, "ABC").start()
    store.set_step(done, auto, "pre", "ok")
    store.set_step(done, man, "pre", "ok")
    store.set_run_state(done, "DONE")
    run = build_engine(paths, "XYZ").start()
    store.set_step(run, auto, "pre", "failed", "hata")
    store.set_step(run, man, "pre", "waiting")
    WebDb(paths.data / "web.db").audit("ayse", "start", run, "XYZ")

    d = collect(paths)
    c = d["counts"]
    assert (c.done, c.total, c.open, c.auto, c.manual, c.failed) == (1, 2, 1, 1, 1, 1)
    [card] = d["open_runs"]
    total = len(store.steps(run))
    assert card["run"].id == run and card["total"] == total and card["finished"] == 0
    assert card["state_index"] == 0
    titles = {s.id: s.title for s in load_catalog_full(paths)}
    assert sorted((a["title"], a["status"]) for a in card["attention"]) == sorted([
        (titles[auto], "failed"), (titles[man], "waiting")])
    sysmap = {s["sid"]: s["run"] for s in d["systems"]}
    assert sysmap["XYZ"].id == run and sysmap["ABC"].id == done
    assert [a.action for a in d["audit"]] == ["start"]


def test_open_runs_newest_first_and_progress(paths):
    store = open_store(paths)
    auto = auto_id(paths)
    r1 = build_engine(paths, "XYZ").start()
    r2 = build_engine(paths, "ABC").start()
    store.set_step(r2, auto, "pre", "ok")
    store.set_run_state(r2, "POST")
    d = collect(paths)
    assert [c["run"].id for c in d["open_runs"]] == [r2, r1]
    assert d["open_runs"][0]["finished"] == 1 and d["open_runs"][0]["state_index"] == 2


def test_step_card_stats_and_segments(paths):
    store = open_store(paths)
    auto = auto_id(paths)
    for status in ("ok", "ok", "failed", "skipped"):
        rid = build_engine(paths, "XYZ").start()
        store.set_step(rid, auto, "pre", status)
        set_times(paths, rid, auto, "pre", "2026-01-01T10:00:00+00:00",
                  "2026-01-01T10:01:30+00:00")
        store.set_run_state(rid, "DONE")
    d = collect(paths)
    card = next(c for c in group(d, "pre").cards if c.step.id == auto)
    assert (card.stats.runs, card.stats.ok, card.stats.failed, card.stats.skipped) == (4, 2, 1, 1)
    assert card.stats.last_status == "skipped"
    assert card.avg == "1 dk 30 sn"
    assert [(s.status, s.count, s.width) for s in card.segments] == [
        ("ok", 2, 50), ("failed", 1, 25), ("skipped", 1, 25)]


def test_manual_step_card_has_no_average(paths):
    store = open_store(paths)
    man = manual_id(paths)
    rid = build_engine(paths, "XYZ").start()
    store.set_step(rid, man, "pre", "ok")
    set_times(paths, rid, man, "pre", "2026-01-01T10:00:00+00:00", "2026-01-01T12:00:00+00:00")
    card = next(c for c in group(collect(paths), "pre").cards if c.step.id == man)
    assert card.stats.ok == 1 and card.avg == ""


def test_removed_step_counted_but_no_card(paths):
    store = open_store(paths)
    rid = store.create_run("XYZ", [("eski_silinmis", "post")])
    store.set_step(rid, "eski_silinmis", "post", "ok")
    store.set_run_state(rid, "DONE")
    d = collect(paths)
    assert d["counts"].auto == 1
    assert all(c.step.id != "eski_silinmis" for g in d["phases"] for c in g.cards)


def test_no_per_run_queries(paths, monkeypatch):
    for _ in range(3):
        build_engine(paths, "XYZ").start()

    def boom(*a, **kw):
        raise AssertionError("çalıştırma başına sorgu yapılmamalı")
    monkeypatch.setattr(Store, "steps", boom)
    monkeypatch.setattr(Store, "get_run", boom)
    monkeypatch.setattr(WebDb, "audit_rows", lambda self, run_id=None, limit=200: (
        boom() if run_id is not None else []))
    assert len(collect(paths)["open_runs"]) == 3


def test_broken_catalog_still_renders_counts(paths):
    (paths.catalog / "bozuk.yaml").write_text("id: [\n")
    store = open_store(paths)
    rid = store.create_run("XYZ", [("x", "pre")])
    store.set_step(rid, "x", "pre", "ok")
    d = collect(paths)
    assert d["catalog"]["error"] and d["counts"].auto == 1
    assert all(not g.cards for g in d["phases"])


@pytest.mark.parametrize("counts,widths", [
    ((1, 1, 1), [35, 35, 30]),   # en büyük kalan yöntemi; 5'lik basamaklar, toplam 100
    ((1, 0, 0), [100]),
    ((7, 2, 0), [80, 20]),
    ((0, 0, 0), []),
])
def test_segment_widths(counts, widths):
    segs = dashboard.segments(dict(zip(("ok", "failed", "skipped"), counts)))
    assert [s.width for s in segs] == widths
    assert all(w % 5 == 0 for w in widths) and sum(widths) in (0, 100)


@pytest.mark.parametrize("seconds,text", [
    (None, ""), (0.4, "1 sn altında"), (5, "5 sn"), (90, "1 dk 30 sn"), (3600, "1 sa"),
    (3725, "1 sa 2 dk"), (120, "2 dk"),
])
def test_duration_text(seconds, text):
    assert dashboard.duration(seconds) == text


# --- faz özetleri (açılır-kapanır fazlar) ---

def test_phase_summary_counts_and_open_flag(paths):
    store = open_store(paths)
    catalog = load_catalog_full(paths)
    auto, man = auto_id(paths), manual_id(paths)
    done = build_engine(paths, "XYZ").start()
    store.set_step(done, auto, "pre", "ok")
    store.set_run_state(done, "DONE")
    d = collect(paths)
    for g in d["phases"]:
        steps = [s for s in catalog if g.phase in s.phases]
        assert g.total == len(steps) == len(g.cards)
        assert (g.on, g.off) == (sum(s.enabled for s in steps), sum(not s.enabled for s in steps))
        assert g.failed == 0 and not g.acik_gelsin   # yalnızca tamamlanmış geçmiş: kapalı
    run = build_engine(paths, "ABC").start()
    store.set_step(run, auto, "pre", "failed")
    d = collect(paths)
    assert group(d, "pre").failed == 1 and group(d, "pre").acik_gelsin
    assert not group(d, "post").acik_gelsin and not group(d, "check").acik_gelsin
    store.set_step(run, auto, "pre", "skipped", "neden")
    store.set_step(run, man, "pre", "waiting")
    d = collect(paths)
    assert group(d, "pre").failed == 0 and group(d, "pre").acik_gelsin   # bekleyen adım
    store.set_step(run, man, "pre", "ok")
    post = next(s.id for s in catalog if s.enabled and "post" in s.phases)
    store.set_step(run, post, "post", "running")
    d = collect(paths)
    assert not group(d, "pre").acik_gelsin and group(d, "post").acik_gelsin
