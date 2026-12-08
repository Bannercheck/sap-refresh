from pathlib import Path

import pytest

from app.engine.inventory import InventoryError, System, load_system

VALID = """\
sid: QAS
host: qas-app01
instance_no: "00"
schema: SAPHANADB
client: "100"
ssh_user: qasadm
ssh_key: /home/user/.ssh/id_qas
hdb_key: QASKEY
work_dir: /tmp/refresh
neighbors: [PRD, DEV]
forbidden_sids: [PRD]
"""


def write(tmp_path: Path, text: str) -> Path:
    p = tmp_path / "system.yaml"
    p.write_text(text, encoding="utf-8")
    return p


def test_valid_yaml_fields_match(tmp_path):
    s = load_system(write(tmp_path, VALID))
    assert s == System(
        sid="QAS",
        host="qas-app01",
        instance_no="00",
        schema="SAPHANADB",
        client="100",
        ssh_user="qasadm",
        ssh_key="/home/user/.ssh/id_qas",
        hdb_key="QASKEY",
        work_dir="/tmp/refresh",
        neighbors=("PRD", "DEV"),
        forbidden_sids=("PRD",),
    )
    assert isinstance(s.instance_no, str) and s.instance_no == "00"
    assert isinstance(s.client, str) and s.client == "100"


def test_unquoted_numbers_rejected_rather_than_mangled(tmp_path):
    # YAML 00 -> int 0; sessizce "0" yapmak yerine reddet.
    text = VALID.replace('instance_no: "00"', "instance_no: 00")
    with pytest.raises(InventoryError, match="instance_no"):
        load_system(write(tmp_path, text))


@pytest.mark.parametrize(
    "field",
    ["sid", "host", "instance_no", "schema", "client", "ssh_user",
     "ssh_key", "hdb_key", "work_dir", "neighbors", "forbidden_sids"],
)
def test_missing_field_names_field(tmp_path, field):
    lines = [ln for ln in VALID.splitlines() if not ln.startswith(field + ":")]
    with pytest.raises(InventoryError, match=field):
        load_system(write(tmp_path, "\n".join(lines) + "\n"))


def test_sid_in_forbidden_sids_rejected(tmp_path):
    text = VALID.replace("forbidden_sids: [PRD]", "forbidden_sids: [PRD, QAS]")
    with pytest.raises(InventoryError, match="QAS"):
        load_system(write(tmp_path, text))


@pytest.mark.parametrize("sid", ["qas", "QA", "QASX", "1AS", "Q-S"])
def test_invalid_sid_format_rejected(tmp_path, sid):
    text = VALID.replace("sid: QAS", f'sid: "{sid}"')
    with pytest.raises(InventoryError, match="sid"):
        load_system(write(tmp_path, text))


def test_non_mapping_yaml_rejected(tmp_path):
    with pytest.raises(InventoryError):
        load_system(write(tmp_path, "- a\n- b\n"))


def test_sid_with_trailing_newline_rejected(tmp_path):
    text = VALID.replace("sid: QAS", 'sid: "QAS\\n"')
    with pytest.raises(InventoryError, match="sid"):
        load_system(write(tmp_path, text))
