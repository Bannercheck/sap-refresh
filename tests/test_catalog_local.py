"""Yerel katalog katmanı (<data>/katalog_yerel.yaml): birleştirme, düzenleme, kilit, dosya, CLI."""

import shutil
import stat
from pathlib import Path

import pytest
import yaml

from app import catalog_local as cl
from app.cli import main
from app.engine.catalog import PHASES, load_catalog
from app.service import (CatalogLocked, Paths, ServiceError, build_engine, edit_local_catalog,
                         load_catalog_full, load_catalog_safe, open_store)
from tests.test_e2e import make_runner

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def paths(tmp_path):
    inv = tmp_path / "inventory"
    inv.mkdir()
    shutil.copy(ROOT / "inventory" / "ORNEK.yaml", inv / "XYZ.yaml")
    cat = tmp_path / "steps"
    shutil.copytree(ROOT / "steps", cat)
    return Paths(inventory=inv, catalog=cat, data=tmp_path / "data")


@pytest.fixture
def base():
    return load_catalog(ROOT / "steps")


def local(**kw) -> cl.LocalData:
    steps = tuple(cl.LocalStep(**s) for s in kw.pop("steps", []))
    return cl.LocalData(disabled=tuple(kw.pop("disabled", ())),
                        enabled=tuple(kw.pop("enabled", ())), steps=steps)


def step(id_, phase="post", after=None, title="Yerel adım", instructions="Bunu yapın"):
    return {"id": id_, "title": title, "phase": phase, "instructions": instructions,
            "after": after}


def order(steps, phase):
    return [s.id for s in steps if s.enabled and phase in s.phases]


def by_id(steps):
    return {s.id: s for s in steps}


# --- birleştirme ---

def test_empty_local_is_identity(base):
    merged = cl.merge(base, cl.EMPTY)
    assert merged.steps == base and merged.stale == []
    assert set(merged.sources.values()) == {"release"}


def test_disable_and_enable(base):
    merged = cl.merge(base, local(disabled=["spnego"], enabled=["strustsso2_tablolari"]))
    s = by_id(merged.steps)
    assert not s["spnego"].enabled and s["strustsso2_tablolari"].enabled
    assert "spnego" not in order(merged.steps, "pre")


def test_enabled_list_ignored_for_export_import(base):
    merged = cl.merge(base, local(enabled=["strustsso2_export", "strustsso2_import"]))
    s = by_id(merged.steps)
    assert not s["strustsso2_export"].enabled and not s["strustsso2_import"].enabled
    assert {x.id for x in merged.stale} == {"strustsso2_export", "strustsso2_import"}


def test_local_steps_order_after(base):
    data = local(steps=[step("yerel_a", "post", "scc4"), step("yerel_b", "post", None),
                        step("yerel_c", "post", "scc4"), step("yerel_d", "post", "yerel_a"),
                        step("yerel_e", "pre", "sistem_ayakta")])
    merged = cl.merge(base, data)
    post = order(merged.steps, "post")
    i = post.index("scc4")
    assert post[i + 1:i + 4] == ["yerel_a", "yerel_d", "yerel_c"]
    assert post[-1] == "yerel_b"
    assert order(merged.steps, "pre")[:2] == ["sistem_ayakta", "yerel_e"]
    e = by_id(merged.steps)["yerel_e"]
    assert (e.type, e.phases, e.params) == ("manual", ("pre",), {"instructions": "Bunu yapın"})
    assert merged.sources["yerel_a"] == "local" and merged.sources["scc4"] == "release"


@pytest.mark.parametrize("after", ["artik_yok", "spnego", "sistem_ayakta_degil", "scc4"])
def test_local_step_falls_to_phase_end(base, after):
    # artik_yok: silinmiş; spnego: kapatılmış; scc4: başka fazda (adım pre fazında)
    data = local(disabled=["spnego"], steps=[step("yerel_a", "pre", after)])
    assert order(cl.merge(base, data).steps, "pre")[-1] == "yerel_a"


def test_unknown_ids_are_stale_not_errors(base):
    merged = cl.merge(base, local(disabled=["artik_yok"], enabled=["o_da_yok"]))
    assert [(x.id, x.kind) for x in merged.stale] == [("artik_yok", "disabled"),
                                                      ("o_da_yok", "enabled")]
    assert [s.id for s in merged.steps] == [s.id for s in base]


def test_local_step_colliding_with_release_is_stale(base):
    merged = cl.merge(base, local(steps=[step("scc4")]))
    assert by_id(merged.steps)["scc4"].type == "manual"
    assert merged.sources["scc4"] == "release"
    assert [x.id for x in merged.stale] == ["scc4"]


def test_local_step_can_be_disabled(base):
    merged = cl.merge(base, local(disabled=["yerel_a"], steps=[step("yerel_a")]))
    assert not by_id(merged.steps)["yerel_a"].enabled and merged.stale == []


# --- açma/kapatma kuralları ---

def test_enable_release_disabled_export_import_rejected(base):
    for sid in ("strustsso2_export", "strustsso2_import"):
        with pytest.raises(cl.CatalogEditError, match="açılamaz"):
            cl.set_enabled(base, cl.EMPTY, sid, True)


def test_enable_release_disabled_snapshot_allowed(base):
    data, warnings = cl.set_enabled(base, cl.EMPTY, "strustsso2_tablolari", True)
    assert data.enabled == ("strustsso2_tablolari",) and warnings == []
    data, _ = cl.set_enabled(base, data, "strustsso2_tablolari", False)
    assert data.enabled == () and data.disabled == ()


def test_disable_export_while_import_on_rejected(base):
    with pytest.raises(cl.CatalogEditError, match="rfc_import"):
        cl.set_enabled(base, cl.EMPTY, "rfc_export", False)
    data, _ = cl.set_enabled(base, cl.EMPTY, "rfc_import", False)
    data, _ = cl.set_enabled(base, data, "rfc_export", False)
    assert set(data.disabled) == {"rfc_import", "rfc_export"}
    with pytest.raises(cl.CatalogEditError, match="rfc_export"):
        cl.set_enabled(base, data, "rfc_import", True)   # export kapalıyken import açılmaz
    data, _ = cl.set_enabled(base, data, "rfc_export", True)
    data, _ = cl.set_enabled(base, data, "rfc_import", True)
    assert data.disabled == ()


def test_disable_shown_step_warns(base):
    data, warnings = cl.set_enabled(base, cl.EMPTY, "stms", False)
    assert data.disabled == ("stms",)
    assert any("stms_yapilandirma" in w for w in warnings)


def test_disable_secstore_warns(base):
    _, warnings = cl.set_enabled(base, cl.EMPTY, "secstore_temizlik", False)
    assert any("rfc_import" in w for w in warnings)


def test_toggle_unknown_step(base):
    with pytest.raises(LookupError):
        cl.set_enabled(base, cl.EMPTY, "artik_yok", False)


# --- yerel adım formu ---

FORM = {"title": "Lisans kontrolü (SLICENSE)", "phase": "post",
        "instructions": "SLICENSE ile lisansı kontrol edin.", "after": "scc4"}


def test_add_step_generates_unique_slug_id(base):
    data, s1 = cl.add_step(base, cl.EMPTY, FORM)
    data, s2 = cl.add_step(base, data, FORM)
    assert s1.id == "yerel_lisans_kontrolu_slicense" and s2.id == s1.id + "_2"
    assert (s1.title, s1.phase, s1.after) == (FORM["title"], "post", "scc4")


def test_add_step_id_avoids_ids_in_lists(base):
    data = local(disabled=["yerel_lisans_kontrolu_slicense"])
    _, s = cl.add_step(base, data, FORM)
    assert s.id == "yerel_lisans_kontrolu_slicense_2"


@pytest.mark.parametrize("field,value", [
    ("title", "ab"), ("title", "x" * 81), ("title", "   "),
    ("instructions", ""), ("instructions", "x" * 2001),
    ("phase", "restore"), ("after", "artik_yok"), ("after", "spnego")])
def test_add_step_validation(base, field, value):
    with pytest.raises(cl.CatalogFormError) as exc:
        cl.add_step(base, cl.EMPTY, {**FORM, field: value})
    assert set(exc.value.errors) == {field}


def test_add_step_after_empty_means_phase_end(base):
    _, s = cl.add_step(base, cl.EMPTY, {**FORM, "after": ""})
    assert s.after is None


def test_update_and_delete_step(base):
    data, s = cl.add_step(base, cl.EMPTY, FORM)
    data, s2 = cl.add_step(base, data, {**FORM, "title": "İkinci", "after": s.id})
    data = cl.update_step(base, data, s.id, {**FORM, "title": "Yeni başlık", "phase": "check",
                                             "after": ""})
    got = {x.id: x for x in data.steps}[s.id]
    assert (got.id, got.title, got.phase, got.after) == (s.id, "Yeni başlık", "check", None)
    with pytest.raises(cl.CatalogFormError):
        cl.update_step(base, data, s.id, {**FORM, "after": s2.id, "phase": "post"})  # döngü
    data, _ = cl.set_enabled(base, data, s.id, False)
    data = cl.delete_step(data, s.id)
    assert [x.id for x in data.steps] == [s2.id] and data.disabled == ()
    assert data.steps[0].after is None
    with pytest.raises(LookupError):
        cl.delete_step(data, "scc4")


def test_clear_stale(base):
    data = local(disabled=["artik_yok", "spnego"], enabled=["o_da_yok"])
    data = cl.clear_stale(base, data)
    assert data.disabled == ("spnego",) and data.enabled == ()


# --- dosya ---

def test_read_missing_file_is_empty(tmp_path):
    assert cl.read_local(tmp_path / "yok.yaml") == cl.EMPTY


def test_write_atomic_600_and_roundtrip(tmp_path):
    path = tmp_path / "katalog_yerel.yaml"
    data = local(disabled=["spnego"], steps=[step("yerel_a", after="scc4")])
    cl.write_local(path, data)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert cl.read_local(path) == data
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert raw["disabled"] == ["spnego"] and raw["steps"][0]["after"] == "scc4"
    assert [p.name for p in tmp_path.iterdir()] == ["katalog_yerel.yaml"]


@pytest.mark.parametrize("text", ["disabled: [", "disabled: 3", "steps: [{id: 'X Y'}]",
                                  "- a"])
def test_read_invalid_file(tmp_path, text):
    path = tmp_path / "katalog_yerel.yaml"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(cl.CatalogError, match="katalog_yerel.yaml"):
        cl.read_local(path)


# --- servis: tek birleştirme yolu, kilit ---

def test_paths_local_catalog(paths):
    assert paths.local_catalog == Path(paths.data).resolve() / "katalog_yerel.yaml"


def test_service_uses_merged_catalog(paths):
    paths.data.mkdir()
    cl.write_local(paths.local_catalog, local(disabled=["spnego"],
                                              steps=[step("yerel_a", "pre", "sistem_ayakta")]))
    catalog, error = load_catalog_safe(paths)
    assert error is None and not by_id(catalog)["spnego"].enabled
    assert by_id(load_catalog_full(paths))["yerel_a"].type == "manual"
    run_id = build_engine(paths, "XYZ").start()
    ids = [r.step_id for r in open_store(paths).steps(run_id, "pre")]
    assert ids[:2] == ["sistem_ayakta", "yerel_a"] and "spnego" not in ids


def test_service_broken_local_file(paths):
    paths.data.mkdir()
    paths.local_catalog.write_text("disabled: [", encoding="utf-8")
    catalog, error = load_catalog_safe(paths)
    assert catalog == [] and "katalog_yerel.yaml" in error
    with pytest.raises(ServiceError):
        build_engine(paths, "XYZ")


def test_edit_local_catalog_writes_file(paths):
    result = edit_local_catalog(paths, lambda b, d: cl.set_enabled(b, d, "spnego", False))
    assert result == []
    assert cl.read_local(paths.local_catalog).disabled == ("spnego",)


def test_edit_locked_while_run_open(paths):
    run_id = build_engine(paths, "XYZ").start()
    with pytest.raises(CatalogLocked) as exc:
        edit_local_catalog(paths, lambda b, d: cl.set_enabled(b, d, "spnego", False))
    assert [r.id for r in exc.value.runs] == [run_id]
    assert not paths.local_catalog.exists()
    open_store(paths).set_run_state(run_id, "DONE")
    edit_local_catalog(paths, lambda b, d: cl.set_enabled(b, d, "spnego", False))
    assert paths.local_catalog.exists()


# --- uçtan uca: yerel adım onay bekler ---

def test_run_with_local_step_waits_for_confirmation(paths):
    edit_local_catalog(paths, lambda b, d: (cl.add_step(b, d, {
        "title": "Yerel hazırlık", "phase": "pre", "instructions": "Ekibe haber verin.",
        "after": "sistem_ayakta"})[0], None))
    engine = build_engine(paths, "XYZ", make_runner({}))
    run_id = engine.start()
    assert engine.advance(run_id) == "PRE"
    rows = {r.step_id: r.status for r in open_store(paths).steps(run_id, "pre")}
    assert rows["sistem_ayakta"] == "ok" and rows["yerel_yerel_hazirlik"] == "waiting"


# --- CLI ---

def cli_dirs(paths):
    return ["--inventory", str(paths.inventory), "--catalog", str(paths.catalog),
            "--data", str(paths.data)]


def test_cli_catalog_list(paths, capsys):
    paths.data.mkdir()
    cl.write_local(paths.local_catalog, local(disabled=["spnego"], steps=[step("yerel_a")]))
    assert main([*cli_dirs(paths), "catalog", "list"]) == 0
    lines = {line.split()[0]: line for line in capsys.readouterr().out.splitlines()}
    assert "Kapalı" in lines["spnego"] and "Sürüm" in lines["spnego"]
    assert "Açık" in lines["yerel_a"] and "Yerel" in lines["yerel_a"]
    assert "pre,post" in lines["sistem_ayakta"]


def test_cli_plan_uses_merged_catalog(paths, capsys):
    paths.data.mkdir()
    cl.write_local(paths.local_catalog, local(disabled=["spnego"],
                                              steps=[step("yerel_a", "pre")]))
    assert main([*cli_dirs(paths), "plan", "--sid", "XYZ"]) == 0
    out = capsys.readouterr().out.splitlines()
    assert any(line.split()[:2] == ["pre", "yerel_a"] for line in out)
    assert any(line.startswith("kapalı  spnego") for line in out)


def test_phases_constant_unchanged():
    assert PHASES == ("pre", "post", "check")
