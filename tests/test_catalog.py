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
    params: {}
"""


def test_constants():
    assert PHASES == ("pre", "post", "check")
    assert TYPES == ("snapshot", "export", "import", "manual", "check")


def test_loads_files_in_name_order_and_in_file_order(tmp_path):
    write(tmp_path, "b.yaml", B)
    write(tmp_path, "a.yaml", A)
    write(tmp_path, "ignored.txt", "steps: [")
    steps = load_catalog(tmp_path)
    assert [s.id for s in steps] == ["a_first", "a_second", "b_only"]
    assert steps[0] == StepDef(
        id="a_first", title="Birinci", type="export", phases=("pre",),
        params={"tables": ["USR02", "/BI0/TABLE"]},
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
