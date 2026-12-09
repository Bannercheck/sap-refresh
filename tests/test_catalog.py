from pathlib import Path

import pytest

from app.engine.catalog import PHASES, TYPES, CatalogError, StepDef, load_catalog


def write(d: Path, name: str, text: str) -> None:
    (d / name).write_text(text, encoding="utf-8")


A = """\
steps:
  - id: a_first
    title: Birinci
    type: export
    phases: [pre]
    params:
      name: a_dat
      tables: [USR02, /BI0/TABLE]
  - id: a_second
    title: İkinci
    type: snapshot
    phases: [pre, check]
    params:
      tables:
        - name: TBTCO
          keys: [JOBNAME, JOBCOUNT]
          mask: [SDLUNAME]
          where: "STATUS = 'S'"
"""

B = """\
steps:
  - id: b_only
    title: Üçüncü
    type: manual
    phases: [post]
    params:
      instructions: Elle yapın.
"""


def test_constants():
    assert PHASES == ("pre", "post", "check")
    assert TYPES == ("snapshot", "export", "import", "manual", "check", "capture")


def test_loads_files_in_name_order_and_in_file_order(tmp_path):
    write(tmp_path, "b.yaml", B)
    write(tmp_path, "a.yaml", A)
    write(tmp_path, "ignored.txt", "steps: [")
    steps = load_catalog(tmp_path)
    assert [s.id for s in steps] == ["a_first", "a_second", "b_only"]
    assert steps[0] == StepDef(
        id="a_first", title="Birinci", type="export", phases=("pre",),
        params={"name": "a_dat", "tables": ["USR02", "/BI0/TABLE"]},
    )
    assert steps[1].phases == ("pre", "check")
    assert steps[1].params["tables"][0]["name"] == "TBTCO"


def test_duplicate_id_across_files_rejected(tmp_path):
    write(tmp_path, "a.yaml", A)
    write(tmp_path, "b.yaml", A.replace("a_second", "x_other"))
    with pytest.raises(CatalogError, match="a_first"):
        load_catalog(tmp_path)


def test_unknown_type_rejected(tmp_path):
    write(tmp_path, "b.yaml", B.replace("type: manual", "type: delete"))
    with pytest.raises(CatalogError, match="delete"):
        load_catalog(tmp_path)


def test_unknown_phase_rejected(tmp_path):
    write(tmp_path, "b.yaml", B.replace("phases: [post]", "phases: [later]"))
    with pytest.raises(CatalogError, match="later"):
        load_catalog(tmp_path)


def test_missing_phases_rejected(tmp_path):
    write(tmp_path, "b.yaml", B.replace("    phases: [post]\n", ""))
    with pytest.raises(CatalogError, match="phases"):
        load_catalog(tmp_path)


def test_empty_phases_rejected(tmp_path):
    write(tmp_path, "b.yaml", B.replace("phases: [post]", "phases: []"))
    with pytest.raises(CatalogError, match="phases"):
        load_catalog(tmp_path)


@pytest.mark.parametrize("bad_id", ["B_only", "b-only", "b only", "", "b.only"])
def test_invalid_id_rejected(tmp_path, bad_id):
    write(tmp_path, "b.yaml", B.replace("id: b_only", f'id: "{bad_id}"'))
    with pytest.raises(CatalogError):
        load_catalog(tmp_path)


@pytest.mark.parametrize(
    "old,new",
    [
        ("tables: [USR02, /BI0/TABLE]", "tables: [usr02]"),
        ("tables: [USR02, /BI0/TABLE]", "tables: [\"USR02; DROP\"]"),
        ("- name: TBTCO", "- name: \"TBTCO'--\""),
        ("keys: [JOBNAME, JOBCOUNT]", "keys: [JOBNAME, \"JOB COUNT\"]"),
        ("mask: [SDLUNAME]", "mask: [sdluname]"),
    ],
)
def test_invalid_table_or_column_name_rejected(tmp_path, old, new):
    assert old in A
    write(tmp_path, "a.yaml", A.replace(old, new))
    with pytest.raises(CatalogError):
        load_catalog(tmp_path)


def test_table_dict_without_name_rejected(tmp_path):
    write(tmp_path, "a.yaml", A.replace("- name: TBTCO", "- nam: TBTCO"))
    with pytest.raises(CatalogError, match="name"):
        load_catalog(tmp_path)


def test_missing_steps_key_rejected(tmp_path):
    write(tmp_path, "a.yaml", "adimlar: []\n")
    with pytest.raises(CatalogError, match="steps"):
        load_catalog(tmp_path)


def test_table_name_with_trailing_newline_rejected(tmp_path):
    write(tmp_path, "a.yaml", A.replace("tables: [USR02, /BI0/TABLE]", 'tables: ["USR02\\n"]'))
    with pytest.raises(CatalogError):
        load_catalog(tmp_path)


def test_column_name_with_trailing_newline_rejected(tmp_path):
    write(tmp_path, "a.yaml", A.replace("mask: [SDLUNAME]", 'mask: ["SDLUNAME\\n"]'))
    with pytest.raises(CatalogError):
        load_catalog(tmp_path)


def test_id_with_trailing_newline_rejected(tmp_path):
    write(tmp_path, "b.yaml", B.replace("id: b_only", 'id: "b_only\\n"'))
    with pytest.raises(CatalogError):
        load_catalog(tmp_path)


# --- F3: türe özgü ve adımlar arası kurallar ---

def one(type_, phases, params):
    import yaml as _y
    return _y.safe_dump({"steps": [{"id": "s1", "title": "T", "type": type_,
                                    "phases": phases, "params": params}]})


def load_one(tmp_path, type_, phases, params):
    write(tmp_path, "x.yaml", one(type_, phases, params))
    return load_catalog(tmp_path)


@pytest.mark.parametrize("params", [{}, {"tables": []}, {"tables": None}])
def test_snapshot_requires_tables(tmp_path, params):
    with pytest.raises(CatalogError, match="tables"):
        load_one(tmp_path, "snapshot", ["pre", "post"], params)


@pytest.mark.parametrize("phases", [["pre", "post", "check"], ["post", "pre"], ["check", "pre"],
                                    ["pre", "pre"]])
def test_snapshot_phases_one_or_two_distinct_in_order(tmp_path, phases):
    with pytest.raises(CatalogError, match="phases"):
        load_one(tmp_path, "snapshot", phases, {"tables": ["USR02"]})


@pytest.mark.parametrize("phases", [["pre"], ["pre", "post"], ["pre", "check"], ["post", "check"]])
def test_snapshot_valid_phases_load(tmp_path, phases):
    assert load_one(tmp_path, "snapshot", phases, {"tables": ["USR02"]})[0].phases == tuple(phases)


def test_snapshot_table_file_name_collision_rejected(tmp_path):
    with pytest.raises(CatalogError, match="_BI0_T"):
        load_one(tmp_path, "snapshot", ["pre", "post"], {"tables": ["/BI0/T", "_BI0_T"]})


def test_snapshot_same_table_twice_rejected(tmp_path):
    with pytest.raises(CatalogError, match="USR02"):
        load_one(tmp_path, "snapshot", ["pre", "post"],
                 {"tables": ["USR02", {"name": "USR02", "keys": ["BNAME"]}]})


@pytest.mark.parametrize("params", [
    {"name": "rfc"}, {"name": "rfc", "tables": []}, {"name": "rfc", "tables": "USR02"},
])
def test_export_requires_tables(tmp_path, params):
    with pytest.raises(CatalogError, match="tables"):
        load_one(tmp_path, "export", ["pre"], params)


@pytest.mark.parametrize("name", [None, "", "RFC", "rf-c", "rfc\n", "../x", 5])
def test_export_requires_valid_name(tmp_path, name):
    params = {"tables": ["USR02"]}
    if name is not None:
        params["name"] = name
    with pytest.raises(CatalogError, match="name"):
        load_one(tmp_path, "export", ["pre"], params)


def _exp_imp(exp_phases, imp_phases, exp_name="rfc", imp_name="rfc"):
    return yaml_dump([
        {"id": "exp", "title": "E", "type": "export", "phases": exp_phases,
         "params": {"name": exp_name, "tables": ["RFCDES"]}},
        {"id": "imp", "title": "I", "type": "import", "phases": imp_phases,
         "params": {"name": imp_name}},
    ])


def yaml_dump(steps):
    import yaml as _y
    return _y.safe_dump({"steps": steps})


def test_import_with_earlier_export_loads(tmp_path):
    write(tmp_path, "x.yaml", _exp_imp(["pre"], ["post"]))
    assert [s.id for s in load_catalog(tmp_path)] == ["exp", "imp"]


def test_import_with_export_in_other_file_loads(tmp_path):
    write(tmp_path, "b.yaml", yaml_dump([{"id": "imp", "title": "I", "type": "import",
                                         "phases": ["post"], "params": {"name": "rfc"}}]))
    write(tmp_path, "a.yaml", yaml_dump([{"id": "exp", "title": "E", "type": "export",
                                         "phases": ["pre"],
                                         "params": {"name": "rfc", "tables": ["RFCDES"]}}]))
    assert len(load_catalog(tmp_path)) == 2


@pytest.mark.parametrize("exp_phases,imp_phases,imp_name", [
    (["pre"], ["post"], "baska"),     # aynı adlı export yok
    (["post"], ["post"], "rfc"),      # export aynı fazda
    (["post"], ["pre"], "rfc"),       # export sonraki fazda
])
def test_import_without_earlier_export_rejected(tmp_path, exp_phases, imp_phases, imp_name):
    write(tmp_path, "x.yaml", _exp_imp(exp_phases, imp_phases, imp_name=imp_name))
    with pytest.raises(CatalogError, match="imp"):
        load_catalog(tmp_path)


@pytest.mark.parametrize("name", [None, "", "RFC", "a b", 3])
def test_import_requires_valid_name(tmp_path, name):
    params = {} if name is None else {"name": name}
    with pytest.raises(CatalogError, match="name"):
        load_one(tmp_path, "import", ["post"], params)


@pytest.mark.parametrize("params", [{}, {"instructions": ""}, {"instructions": "   "},
                                    {"instructions": 5}, {"instructions": ["a"]}])
def test_manual_requires_instructions(tmp_path, params):
    with pytest.raises(CatalogError, match="instructions"):
        load_one(tmp_path, "manual", ["pre"], params)


@pytest.mark.parametrize("params", [{}, {"command": ""}, {"command": "  "}, {"command": 7}])
def test_check_requires_command(tmp_path, params):
    with pytest.raises(CatalogError, match="command"):
        load_one(tmp_path, "check", ["pre"], params)


@pytest.mark.parametrize("value", [True, False, "3", 3.0, None])
def test_check_expect_exit_must_be_int(tmp_path, value):
    with pytest.raises(CatalogError, match="expect_exit"):
        load_one(tmp_path, "check", ["pre"], {"command": "true", "expect_exit": value})


@pytest.mark.parametrize("value", ["(", "[a-", 5])
def test_check_expect_regex_must_compile(tmp_path, value):
    with pytest.raises(CatalogError, match="expect_regex"):
        load_one(tmp_path, "check", ["pre"], {"command": "true", "expect_regex": value})


def test_check_valid_params_load(tmp_path):
    step = load_one(tmp_path, "check", ["pre"],
                    {"command": "sapcontrol", "expect_exit": 3, "expect_regex": "GREEN|YELLOW"})[0]
    assert step.params["expect_exit"] == 3


# --- enabled, capture, show ---

def test_enabled_defaults_true_and_false_step_is_loaded(tmp_path):
    write(tmp_path, "x.yaml", yaml_dump([
        {"id": "acik", "title": "A", "type": "manual", "phases": ["pre"],
         "params": {"instructions": "x"}},
        {"id": "kapali", "title": "K", "type": "manual", "phases": ["pre"], "enabled": False,
         "params": {"instructions": "x"}},
    ]))
    steps = load_catalog(tmp_path)
    assert [(s.id, s.enabled) for s in steps] == [("acik", True), ("kapali", False)]
    assert steps[1].enabled is False


@pytest.mark.parametrize("value", ["hayır", "false", 0, 1, None, []])
def test_enabled_must_be_bool(tmp_path, value):
    write(tmp_path, "x.yaml", yaml_dump([
        {"id": "s1", "title": "T", "type": "manual", "phases": ["pre"], "enabled": value,
         "params": {"instructions": "x"}},
    ]))
    with pytest.raises(CatalogError, match="enabled"):
        load_catalog(tmp_path)


def test_disabled_step_is_still_validated(tmp_path):
    write(tmp_path, "x.yaml", yaml_dump([
        {"id": "s1", "title": "T", "type": "manual", "phases": ["pre"], "enabled": False,
         "params": {}},
    ]))
    with pytest.raises(CatalogError, match="instructions"):
        load_catalog(tmp_path)


def _exp_imp_enabled(exp_enabled, imp_enabled):
    return yaml_dump([
        {"id": "exp", "title": "E", "type": "export", "phases": ["pre"], "enabled": exp_enabled,
         "params": {"name": "rfc", "tables": ["RFCDES"]}},
        {"id": "imp", "title": "I", "type": "import", "phases": ["post"], "enabled": imp_enabled,
         "params": {"name": "rfc"}},
    ])


def test_enabled_import_with_disabled_export_rejected(tmp_path):
    write(tmp_path, "x.yaml", _exp_imp_enabled(False, True))
    with pytest.raises(CatalogError, match="imp"):
        load_catalog(tmp_path)


@pytest.mark.parametrize("exp_enabled", [True, False])
def test_disabled_import_loads(tmp_path, exp_enabled):
    write(tmp_path, "x.yaml", _exp_imp_enabled(exp_enabled, False))
    assert len(load_catalog(tmp_path)) == 2


@pytest.mark.parametrize("params", [{}, {"command": ""}, {"command": "  "}, {"command": 7}])
def test_capture_requires_command(tmp_path, params):
    with pytest.raises(CatalogError, match="command"):
        load_one(tmp_path, "capture", ["pre", "post"], params)


@pytest.mark.parametrize("phases", [["pre", "post", "check"], ["post", "pre"], ["pre", "pre"]])
def test_capture_phases_like_snapshot(tmp_path, phases):
    with pytest.raises(CatalogError, match="phases"):
        load_one(tmp_path, "capture", phases, {"command": "echo"})


@pytest.mark.parametrize("phases", [["pre"], ["pre", "check"], ["post", "check"]])
def test_capture_valid_phases_load(tmp_path, phases):
    step = load_one(tmp_path, "capture", phases, {"command": "echo {sid}", "expect_no_diff": True})[0]
    assert step.type == "capture" and step.phases == tuple(phases)


def _with_show(show, target_type="snapshot"):
    target_params = ({"tables": ["USR02"]} if target_type == "snapshot"
                     else {"command": "echo"} if target_type == "capture"
                     else {"instructions": "x"})
    return yaml_dump([
        {"id": "hedef", "title": "H", "type": target_type, "phases": ["pre"],
         "params": target_params},
        {"id": "elle", "title": "E", "type": "manual", "phases": ["post"],
         "params": {"instructions": "x", "show": show}},
    ])


@pytest.mark.parametrize("target_type", ["snapshot", "capture"])
def test_manual_show_valid_loads(tmp_path, target_type):
    write(tmp_path, "x.yaml", _with_show(["hedef"], target_type))
    assert load_catalog(tmp_path)[1].params["show"] == ["hedef"]


def test_manual_show_unknown_id_rejected(tmp_path):
    write(tmp_path, "x.yaml", _with_show(["yok"]))
    with pytest.raises(CatalogError, match="yok"):
        load_catalog(tmp_path)


def test_manual_show_manual_target_rejected(tmp_path):
    write(tmp_path, "x.yaml", _with_show(["hedef"], "manual"))
    with pytest.raises(CatalogError, match="hedef"):
        load_catalog(tmp_path)


@pytest.mark.parametrize("show", ["hedef", 5, [5], None])
def test_manual_show_must_be_list_of_ids(tmp_path, show):
    write(tmp_path, "x.yaml", _with_show(show))
    with pytest.raises(CatalogError, match="show"):
        load_catalog(tmp_path)
