"""Sistem envanterinin elle girilmesi: ortak doğrulama, atomik kayıt, açık çalıştırma kuralı, CLI."""

import os
import shutil
import stat
from pathlib import Path

import pytest

from app.cli import main
from app.engine.inventory import check_system_data, load_system
from app.service import Paths, build_engine, load_system_for, open_store
from app.systems import (SystemFormError, add_system, form_from_system, key_path,
                         update_system)

ROOT = Path(__file__).resolve().parent.parent

FORM = {
    "sid": "ABC", "host": "abc-app01", "instance_no": "02", "schema": "SAPHANADB",
    "client": "100", "ssh_user": "abcadm", "hdb_key": "ABCKEY",
    "work_dir": "/usr/sap/ABC/refresh", "neighbors": "C4Q, C4R", "forbidden_sids": "PRD",
}


@pytest.fixture
def paths(tmp_path):
    inv = tmp_path / "inventory"
    inv.mkdir()
    shutil.copy(ROOT / "inventory" / "ORNEK.yaml", inv / "XYZ.yaml")
    return Paths(inventory=inv, catalog=ROOT / "steps", data=tmp_path / "data")


def mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


# --- ortak doğrulama ---

def test_check_system_data_collects_errors_per_field():
    data = {**FORM, "host": "kötü host", "client": "1", "neighbors": [], "forbidden_sids": [],
            "ssh_key": "/k"}
    system, errors = check_system_data(data)
    assert system is None
    assert set(errors) == {"host", "client"}
    assert "host" in errors["host"] and "client" in errors["client"]


def test_check_system_data_same_rules_as_load_system(tmp_path):
    data = {**FORM, "neighbors": [], "forbidden_sids": ["ABC"], "ssh_key": "/k"}
    system, errors = check_system_data(data)
    assert system is None and "yasak" in errors["sid"]


# --- ekleme ---

def test_add_writes_inventory_file_600_and_cli_reads_it(paths):
    system = add_system(paths, FORM)
    path = paths.inventory / "ABC.yaml"
    assert mode(path) == 0o600
    assert load_system(path) == system == load_system_for(paths, "ABC")
    assert system.neighbors == ("C4Q", "C4R") and system.forbidden_sids == ("PRD",)
    assert system.ssh_key == str(key_path(paths, "ABC"))
    assert Path(system.ssh_key) == (paths.data / "keys" / "ABC_ed25519").resolve()
    assert sorted(p.name for p in paths.inventory.iterdir()) == ["ABC.yaml", "XYZ.yaml"]


def test_add_does_not_overwrite_existing_sid(paths):
    before = (paths.inventory / "XYZ.yaml").read_bytes()
    with pytest.raises(SystemFormError) as exc:
        add_system(paths, {**FORM, "sid": "XYZ", "forbidden_sids": ""})
    assert "zaten var" in exc.value.errors["sid"]
    assert (paths.inventory / "XYZ.yaml").read_bytes() == before


def test_add_invalid_fields_reports_each_and_writes_nothing(paths):
    with pytest.raises(SystemFormError) as exc:
        add_system(paths, {**FORM, "host": "a;rm -rf", "instance_no": "", "work_dir": "/tmp/x"})
    assert set(exc.value.errors) == {"host", "instance_no", "work_dir"}
    assert exc.value.errors["instance_no"] == "Bu alan zorunlu"
    assert sorted(p.name for p in paths.inventory.iterdir()) == ["XYZ.yaml"]


def test_form_from_system_roundtrip(paths):
    system = add_system(paths, FORM)
    form = form_from_system(system)
    assert form["neighbors"] == "C4Q, C4R" and form["instance_no"] == "02"
    assert "ssh_key" not in form


# --- düzenleme ---

def test_update_reports_changed_field_names(paths):
    add_system(paths, FORM)
    system, changed = update_system(paths, "ABC", {**FORM, "client": "200", "neighbors": "C4Q"})
    assert system.client == "200"
    assert changed == ["client", "neighbors"]
    assert mode(paths.inventory / "ABC.yaml") == 0o600


def test_update_unknown_sid_raises_lookup(paths):
    with pytest.raises(LookupError):
        update_system(paths, "QQQ", FORM)


def _open_run(paths, sid="XYZ"):
    return build_engine(paths, sid).start()


def test_only_neighbors_editable_while_run_not_done(paths):
    form = {**form_from_system(load_system_for(paths, "XYZ"))}
    _open_run(paths)
    before = (paths.inventory / "XYZ.yaml").read_bytes()
    for change in ({"host": "baska-host"}, {"sid": "XYA"}, {"client": "300"},
                   {"work_dir": "/usr/sap/XYZ/baska"}, {"forbidden_sids": "PRD, QAS"}):
        with pytest.raises(SystemFormError) as exc:
            update_system(paths, "XYZ", {**form, **change})
        (field,) = change
        assert "tamamlanmamış çalıştırma" in exc.value.errors[field]
        assert set(exc.value.errors) == {field}
    assert (paths.inventory / "XYZ.yaml").read_bytes() == before
    system, changed = update_system(paths, "XYZ", {**form, "neighbors": "C4Q"})
    # Açık çalıştırma varken elle yazılmış ssh_key de değişmez.
    assert changed == ["neighbors"]
    assert system.ssh_key == load_system_for(paths, "XYZ").ssh_key != str(key_path(paths, "XYZ"))


def test_update_sid_allowed_after_run_done(paths):
    run_id = _open_run(paths)
    open_store(paths).set_run_state(run_id, "DONE")
    form = form_from_system(load_system_for(paths, "XYZ"))
    system, changed = update_system(paths, "XYZ", {**form, "sid": "XYA"})
    assert system.sid == "XYA" and "sid" in changed
    assert sorted(p.name for p in paths.inventory.iterdir()) == ["XYA.yaml"]


def test_sid_rename_moves_ssh_keys(paths):
    paths.keys.mkdir(parents=True)
    (paths.keys / "XYZ_ed25519").write_text("ozel")
    (paths.keys / "XYZ_ed25519.pub").write_text("acik")
    form = form_from_system(load_system_for(paths, "XYZ"))
    system, _ = update_system(paths, "XYZ", {**form, "sid": "XYA"})
    assert sorted(p.name for p in paths.keys.iterdir()) == ["XYA_ed25519", "XYA_ed25519.pub"]
    assert (paths.keys / "XYA_ed25519").read_text() == "ozel"
    assert system.ssh_key == str(paths.keys / "XYA_ed25519")


def test_sid_rename_refused_if_target_key_exists(paths):
    paths.keys.mkdir(parents=True)
    (paths.keys / "XYZ_ed25519").write_text("ozel")
    (paths.keys / "XYA_ed25519").write_text("baska")
    form = form_from_system(load_system_for(paths, "XYZ"))
    with pytest.raises(SystemFormError) as exc:
        update_system(paths, "XYZ", {**form, "sid": "XYA"})
    assert "XYA_ed25519" in exc.value.errors["sid"]
    assert (paths.inventory / "XYZ.yaml").exists() and not (paths.inventory / "XYA.yaml").exists()
    assert (paths.keys / "XYZ_ed25519").read_text() == "ozel"


def test_update_sid_rename_does_not_overwrite_other(paths):
    add_system(paths, FORM)
    form = form_from_system(load_system_for(paths, "XYZ"))
    with pytest.raises(SystemFormError) as exc:
        update_system(paths, "XYZ", {**form, "sid": "ABC"})
    assert "zaten var" in exc.value.errors["sid"]
    assert load_system_for(paths, "ABC").host == "abc-app01"


# --- CLI ---

def cli_args(paths):
    return ["--inventory", str(paths.inventory), "--catalog", str(paths.catalog),
            "--data", str(paths.data)]


def test_cli_system_list(paths, capsys):
    add_system(paths, FORM)
    assert main([*cli_args(paths), "system", "list"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[0].split()[:2] == ["ABC", "abc-app01"]
    assert lines[1].split()[:2] == ["XYZ", "ornek-host"]


def test_cli_system_add_interactive(paths, capsys, monkeypatch):
    answers = iter([FORM[k] for k in ("sid", "host", "instance_no", "schema", "client",
                                      "ssh_user", "hdb_key", "work_dir", "neighbors",
                                      "forbidden_sids")])
    monkeypatch.setattr("builtins.input", lambda prompt="": next(answers))
    assert main([*cli_args(paths), "system", "add"]) == 0
    assert "Sistem eklendi: ABC" in capsys.readouterr().out
    assert load_system_for(paths, "ABC").client == "100"


def test_cli_system_add_invalid_reports_fields(paths, capsys, monkeypatch):
    values = {**FORM, "host": "kötü host"}
    answers = iter([values[k] for k in ("sid", "host", "instance_no", "schema", "client",
                                        "ssh_user", "hdb_key", "work_dir", "neighbors",
                                        "forbidden_sids")])
    monkeypatch.setattr("builtins.input", lambda prompt="": next(answers))
    assert main([*cli_args(paths), "system", "add"]) == 2
    err = capsys.readouterr().err
    assert "host" in err
    assert not (paths.inventory / "ABC.yaml").exists()


def test_no_temp_files_left(paths):
    add_system(paths, FORM)
    update_system(paths, "ABC", {**FORM, "client": "200"})
    assert sorted(os.listdir(paths.inventory)) == ["ABC.yaml", "XYZ.yaml"]


@pytest.mark.parametrize("fail_at", ["write", "unlink"])
def test_sid_rename_reverts_keys_on_failure(paths, monkeypatch, fail_at):
    import app.systems as systems_mod
    paths.keys.mkdir(parents=True)
    (paths.keys / "XYZ_ed25519").write_text("ozel")
    (paths.keys / "XYZ_ed25519.pub").write_text("acik")
    form = form_from_system(load_system_for(paths, "XYZ"))
    before = (paths.inventory / "XYZ.yaml").read_bytes()

    def boom(*a, **k):
        raise OSError("disk dolu")
    if fail_at == "write":
        monkeypatch.setattr(systems_mod, "_write_new", boom)
    else:
        monkeypatch.setattr(Path, "unlink", lambda self, *a, **k: boom()
                            if self.name == "XYZ.yaml" else os.unlink(self))
    with pytest.raises(OSError):
        update_system(paths, "XYZ", {**form, "sid": "XYA"})
    monkeypatch.undo()
    assert sorted(p.name for p in paths.keys.iterdir()) == ["XYZ_ed25519", "XYZ_ed25519.pub"]
    assert sorted(p.name for p in paths.inventory.iterdir() if not p.name.startswith(".")) \
        == ["XYZ.yaml"]
    assert (paths.inventory / "XYZ.yaml").read_bytes() == before
