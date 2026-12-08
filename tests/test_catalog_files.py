from pathlib import Path

from app.engine.catalog import load_catalog
from app.engine.inventory import load_system

ROOT = Path(__file__).resolve().parent.parent

PILOT_IDS = [
    "sistem_ayakta", "versiyonlar", "ldap", "zbct_systems", "httpurlloc", "stms",
    "rsa1_source_system", "rz12_logon_grup", "al11_dizinler", "dbcon", "rfc_tablolari",
    "rfc_export", "spnego", "strustsso2", "saml2_export", "uconcockpit", "papm",
    "secstore_temizlik", "rfc_import", "saml2_import", "sda_baglanti",
    "uconcockpit_kontrol", "papm_kontrol", "komsu_rfc_testleri",
]
RFC_TABLES = [
    "RFCDES", "RFCDOC", "RFCDESSECU", "RFCATTRIB", "RFCCHECK", "RFCGO",
    "RFCTA", "RFCCMC", "RFCSTXTAB", "RFCSYSACL", "RFCTRUST", "RFCTYPE",
]


def _by_id():
    return {s.id: s for s in load_catalog(ROOT / "steps")}


def test_repo_catalog_loads_with_all_pilot_steps():
    steps = _by_id()
    assert sorted(steps) == sorted(PILOT_IDS)


def test_rfc_export_lists_12_tables_in_order():
    step = _by_id()["rfc_export"]
    assert step.type == "export"
    assert step.params["name"] == "rfc"
    assert step.params["tables"] == RFC_TABLES


def test_rfc_import_uses_same_file_name():
    assert _by_id()["rfc_import"].params["name"] == "rfc"


def test_rfc_tablolari_covers_same_tables_and_expects_no_diff():
    step = _by_id()["rfc_tablolari"]
    assert step.phases == ("pre", "check")
    assert step.params["expect_no_diff"] is True
    names = [t["name"] if isinstance(t, dict) else t for t in step.params["tables"]]
    assert names == RFC_TABLES
    rfcdes = next(t for t in step.params["tables"] if isinstance(t, dict) and t["name"] == "RFCDES")
    assert rfcdes["keys"] == ["RFCDEST"]


def test_dbcon_masks_password():
    table = _by_id()["dbcon"].params["tables"][0]
    assert table["name"] == "DBCON"
    assert table["keys"] == ["CON_NAME"]
    assert table["mask"] == ["PASSWORD"]


def test_secstore_cleanup_precedes_rfc_import_in_post():
    post = [s.id for s in load_catalog(ROOT / "steps") if "post" in s.phases]
    assert post.index("secstore_temizlik") < post.index("rfc_import")


def test_manual_steps_have_instructions():
    for step in _by_id().values():
        if step.type == "manual":
            assert step.params["instructions"].strip(), step.id


def test_example_inventory_loads():
    system = load_system(ROOT / "inventory" / "ORNEK.yaml")
    assert system.sid == "XYZ"
    assert system.host == "ornek-host"
    assert system.forbidden_sids == ("PRD",)


def test_gitignore_excludes_real_inventory_but_keeps_example():
    # F7: gerçek envanter dosyaları depoya girmez.
    lines = (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert "inventory/*.yaml" in lines
    assert "!inventory/ORNEK.yaml" in lines
    assert lines.index("inventory/*.yaml") < lines.index("!inventory/ORNEK.yaml")
