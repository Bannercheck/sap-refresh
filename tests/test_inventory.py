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
work_dir: /usr/sap/QAS/refresh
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
        work_dir="/usr/sap/QAS/refresh",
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


@pytest.mark.parametrize("work_dir", ["/tmp", "/tmp/refresh", "/var/tmp/x", "/usr/../tmp/x", "/tmp/"])
def test_work_dir_under_tmp_rejected(tmp_path, work_dir):
    # F5: export .dat restore boyunca tek kopyadır; /tmp yeniden başlatmada silinebilir.
    text = VALID.replace("work_dir: /usr/sap/QAS/refresh", f'work_dir: "{work_dir}"')
    with pytest.raises(InventoryError, match="work_dir"):
        load_system(write(tmp_path, text))


def test_work_dir_like_tmp_but_elsewhere_ok(tmp_path):
    text = VALID.replace("work_dir: /usr/sap/QAS/refresh", "work_dir: /tmpdata/refresh")
    assert load_system(write(tmp_path, text)).work_dir == "/tmpdata/refresh"


# F6: uzak kabuğa / kontrol dosyasına giden alanlar biçim denetiminden geçer.
@pytest.mark.parametrize(
    "field,good,bad",
    [
        ("instance_no", '"00"', ['"0"', '"000"', '"0a"', '"00\\n"', '"00; rm"']),
        ("client", '"100"', ['"10"', '"1000"', '"10a"', '"100\\n"']),
        ("hdb_key", "QASKEY", ['"QAS KEY"', '"QAS;KEY"', '"QAS-KEY"', '""', '"K\\n"']),
        ("schema", "SAPHANADB", ['"saphanadb"', '"SAP HANA"', '"SAP\\"X"', '""', '"S\\n"']),
        ("work_dir", "/usr/sap/QAS/refresh",
         ['"rel/dir"', '"/usr/sap dir"', '"/usr/sap/$X"', '"/usr/sap;rm"', '""', '"/a\\n"']),
        ("host", "qas-app01", ['"qas app"', '"qas_app"', '"h;x"', '""', '"h\\n"']),
        ("ssh_user", "qasadm", ['"QASadm"', '"qas adm"', '"qas-adm"', '""', '"q\\n"']),
        ("ssh_key", "/home/user/.ssh/id_qas", ['""', '"   "']),
    ],
)
def test_field_format_validated(tmp_path, field, good, bad):
    line = next(ln for ln in VALID.splitlines() if ln.startswith(field + ":"))
    assert load_system(write(tmp_path, VALID.replace(line, f"{field}: {good}")))
    for value in bad:
        with pytest.raises(InventoryError, match=field):
            load_system(write(tmp_path, VALID.replace(line, f"{field}: {value}")))
