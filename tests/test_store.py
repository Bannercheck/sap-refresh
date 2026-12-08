from datetime import datetime

import pytest

from app.engine.store import RUN_STATES, STEP_STATUSES, RunRow, StepRow, Store

STEPS = [("s1", "PRE"), ("s2", "PRE"), ("p1", "POST")]


def test_create_and_read_run(tmp_path):
    st = Store(tmp_path / "s.db")
    rid = st.create_run("QAS", STEPS)
    run = st.get_run(rid)
    assert isinstance(run, RunRow)
    assert (run.id, run.sid, run.state) == (rid, "QAS", "PRE")
    datetime.fromisoformat(run.created_at)
    rows = st.steps(rid)
    assert [(r.step_id, r.phase, r.seq) for r in rows] == [
        ("s1", "PRE", 0), ("s2", "PRE", 1), ("p1", "POST", 2)]
    assert all(isinstance(r, StepRow) for r in rows)
    assert all(r.status == "pending" and r.message == "" for r in rows)
    assert all(r.started_at is None and r.finished_at is None for r in rows)


def test_steps_filter_by_phase(tmp_path):
    st = Store(tmp_path / "s.db")
    rid = st.create_run("QAS", STEPS)
    assert [r.step_id for r in st.steps(rid, "POST")] == ["p1"]
    assert [r.step_id for r in st.steps(rid, "PRE")] == ["s1", "s2"]


def test_get_run_missing_raises_keyerror(tmp_path):
    with pytest.raises(KeyError):
        Store(tmp_path / "s.db").get_run(999)


def test_list_runs_newest_first(tmp_path):
    st = Store(tmp_path / "s.db")
    a = st.create_run("QAS", STEPS)
    b = st.create_run("DEV", STEPS)
    assert [r.id for r in st.list_runs()] == [b, a]


def test_set_run_state_and_invalid(tmp_path):
    st = Store(tmp_path / "s.db")
    rid = st.create_run("QAS", STEPS)
    st.set_run_state(rid, "WAIT_RESTORE")
    assert st.get_run(rid).state == "WAIT_RESTORE"
    with pytest.raises(ValueError):
        st.set_run_state(rid, "BOGUS")
    assert st.get_run(rid).state == "WAIT_RESTORE"


def test_set_run_state_missing_run_raises_keyerror(tmp_path):
    with pytest.raises(KeyError):
        Store(tmp_path / "s.db").set_run_state(42, "POST")


def test_set_step_running_sets_started_at(tmp_path):
    st = Store(tmp_path / "s.db")
    rid = st.create_run("QAS", STEPS)
    st.set_step(rid, "s1", "PRE", "running")
    r = st.steps(rid, "PRE")[0]
    assert r.status == "running"
    assert datetime.fromisoformat(r.started_at).utcoffset().total_seconds() == 0
    assert r.finished_at is None


@pytest.mark.parametrize("status", ["ok", "failed", "skipped", "waiting"])
def test_set_step_terminal_sets_finished_at(tmp_path, status):
    st = Store(tmp_path / "s.db")
    rid = st.create_run("QAS", STEPS)
    st.set_step(rid, "s1", "PRE", "running")
    st.set_step(rid, "s1", "PRE", status, "mesaj")
    r = st.steps(rid, "PRE")[0]
    assert (r.status, r.message) == (status, "mesaj")
    assert r.started_at is not None
    assert datetime.fromisoformat(r.finished_at).utcoffset().total_seconds() == 0


def test_set_step_retry_cycle_resets_timestamps(tmp_path):
    st = Store(tmp_path / "s.db")
    rid = st.create_run("QAS", STEPS)
    st.set_step(rid, "s1", "PRE", "running")
    st.set_step(rid, "s1", "PRE", "failed", "hata")
    st.set_step(rid, "s1", "PRE", "pending")
    r = st.steps(rid, "PRE")[0]
    assert (r.status, r.started_at, r.finished_at) == ("pending", None, None)
    st.set_step(rid, "s1", "PRE", "running")
    r = st.steps(rid, "PRE")[0]
    assert r.status == "running"
    assert r.started_at is not None
    assert r.finished_at is None


def test_set_step_invalid_status(tmp_path):
    st = Store(tmp_path / "s.db")
    rid = st.create_run("QAS", STEPS)
    with pytest.raises(ValueError):
        st.set_step(rid, "s1", "PRE", "done")


def test_set_step_missing_step_raises_keyerror(tmp_path):
    st = Store(tmp_path / "s.db")
    rid = st.create_run("QAS", STEPS)
    with pytest.raises(KeyError):
        st.set_step(rid, "nope", "PRE", "ok")
    with pytest.raises(KeyError):
        st.set_step(rid, "s1", "POST", "ok")


def test_persistence_across_reopen(tmp_path):
    path = tmp_path / "s.db"
    st = Store(path)
    rid = st.create_run("QAS", STEPS)
    st.set_run_state(rid, "POST")
    st.set_step(rid, "p1", "POST", "ok", "tamam")
    st2 = Store(path)
    assert st2.get_run(rid).state == "POST"
    p1 = st2.steps(rid, "POST")[0]
    assert (p1.status, p1.message) == ("ok", "tamam")


def test_constants():
    assert RUN_STATES == ("PRE", "WAIT_RESTORE", "POST", "CHECK", "DONE")
    assert STEP_STATUSES == ("pending", "running", "ok", "failed", "waiting", "skipped")
