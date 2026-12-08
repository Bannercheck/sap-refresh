import json
import shutil
from pathlib import Path

import pytest

from app.engine.engine import Engine
from app.service import (STATE_NAMES, NoConnection, Paths, ServiceError, build_engine,
                         list_sids, load_catalog_safe, load_system_for, open_store, read_diff,
                         read_pre)

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def paths(tmp_path):
    inv = tmp_path / "inventory"
    inv.mkdir()
    shutil.copy(ROOT / "inventory" / "ORNEK.yaml", inv / "XYZ.yaml")
    shutil.copy(ROOT / "inventory" / "ORNEK.yaml", inv / "ORNEK.yaml")
    cat = tmp_path / "steps"
    shutil.copytree(ROOT / "steps", cat)
    return Paths(inventory=inv, catalog=cat, data=tmp_path / "data")


def test_state_names():
    assert STATE_NAMES == {"PRE": "Ön hazırlık", "WAIT_RESTORE": "Restore bekleniyor",
                           "POST": "Post process", "CHECK": "Kontrol", "DONE": "Tamamlandı"}


def test_list_sids_skips_example_and_invalid_names(paths):
    for name in ("abc.yaml", "AB.yaml", "ABCD.yaml", "A_B.yaml", "C4Q.yaml", "DEF.yml"):
        (paths.inventory / name).write_text("x", encoding="utf-8")
    assert list_sids(paths) == ["C4Q", "XYZ"]


def test_list_sids_missing_dir(tmp_path):
    assert list_sids(Paths(tmp_path / "yok", tmp_path, tmp_path)) == []


def test_load_system_for_ok(paths):
    assert load_system_for(paths, "XYZ").sid == "XYZ"


@pytest.mark.parametrize("sid", ["ABC", "../x", "xyz"])
def test_load_system_for_missing_or_invalid(paths, sid):
    with pytest.raises(ServiceError):
        load_system_for(paths, sid)


def test_load_system_for_sid_mismatch(paths):
    shutil.copy(paths.inventory / "XYZ.yaml", paths.inventory / "ABC.yaml")
    with pytest.raises(ServiceError, match="beklenen ABC"):
        load_system_for(paths, "ABC")


def test_load_system_for_invalid_file(paths):
    (paths.inventory / "ABC.yaml").write_text("[", encoding="utf-8")
    with pytest.raises(ServiceError):
        load_system_for(paths, "ABC")


def test_load_catalog_safe_ok(paths):
    catalog, error = load_catalog_safe(paths)
    assert error is None and catalog


def test_load_catalog_safe_broken(paths):
    (paths.catalog / "zz_bozuk.yaml").write_text("steps: [", encoding="utf-8")
    catalog, error = load_catalog_safe(paths)
    assert catalog == [] and "zz_bozuk.yaml" in error


def test_open_store_creates_data_dir(paths):
    store = open_store(paths)
    assert store.path == paths.data / "state.db" and store.path.exists()


def test_build_engine_uses_no_connection(paths):
    engine = build_engine(paths, "XYZ")
    assert isinstance(engine, Engine) and isinstance(engine.runner, NoConnection)
    assert engine.system.sid == "XYZ" and engine.data_dir == paths.data
    with pytest.raises(ServiceError):
        engine.runner.run("ls")


def test_build_engine_broken_catalog(paths):
    (paths.catalog / "zz_bozuk.yaml").write_text("steps: [", encoding="utf-8")
    with pytest.raises(ServiceError):
        build_engine(paths, "XYZ")


def snap_dir(paths, step):
    return paths.data / "runs" / "1" / "snapshot" / step


def test_read_diff_missing(paths):
    assert read_diff(paths, 1, "ldap") is None


def test_read_diff_ok(paths):
    d = {"T": {"added": [{"A": 1}], "removed": [],
               "changed": [{"key": {"K": 1}, "columns": {"A": [1, 2]}}]}}
    snap_dir(paths, "ldap").mkdir(parents=True)
    (snap_dir(paths, "ldap") / "diff.json").write_text(json.dumps(d), encoding="utf-8")
    assert read_diff(paths, 1, "ldap") == d


@pytest.mark.parametrize("text", ["{bozuk", "[1, 2]", '{"T": {"added": []}}', '{"T": 5}',
                                  '{"T": {"added": [], "removed": [], "changed": [5]}}'])
def test_read_diff_corrupt(paths, text):
    snap_dir(paths, "ldap").mkdir(parents=True)
    (snap_dir(paths, "ldap") / "diff.json").write_text(text, encoding="utf-8")
    with pytest.raises(ServiceError, match="Fark kaydı okunamadı"):
        read_diff(paths, 1, "ldap")


@pytest.mark.parametrize("step", ["../ldap", "LDAP", ""])
def test_read_invalid_step(paths, step):
    with pytest.raises(ServiceError, match="Geçersiz adım"):
        read_diff(paths, 1, step)
    with pytest.raises(ServiceError, match="Geçersiz adım"):
        read_pre(paths, 1, step)


def test_read_pre_missing(paths):
    assert read_pre(paths, 1, "ldap") == {}


def test_read_pre_snapshot_and_capture(paths):
    snap = {"columns": ["A", "B"], "rows": [{"A": "1", "B": "sha256:abc"}]}
    pre = snap_dir(paths, "ldap") / "pre"
    pre.mkdir(parents=True)
    (pre / "LDAPSERVER.json").write_text(json.dumps(snap), encoding="utf-8")
    (pre / "_SAP_T.json").write_text(json.dumps(snap), encoding="utf-8")
    cap = {"columns": ["LINE"], "rows": [{"LINE": "x"}]}
    (snap_dir(paths, "cors") / "pre").mkdir(parents=True)
    (snap_dir(paths, "cors") / "pre" / "OUTPUT.json").write_text(json.dumps(cap), encoding="utf-8")
    assert read_pre(paths, 1, "ldap") == {"LDAPSERVER": snap, "_SAP_T": snap}
    assert read_pre(paths, 1, "cors") == {"OUTPUT": cap}


def test_read_pre_corrupt(paths):
    pre = snap_dir(paths, "ldap") / "pre"
    pre.mkdir(parents=True)
    (pre / "T.json").write_text('{"columns": []}', encoding="utf-8")
    with pytest.raises(ServiceError):
        read_pre(paths, 1, "ldap")
