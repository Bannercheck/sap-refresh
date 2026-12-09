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
    "cors_parametre", "cors_enabled_kontrol",
    "batch_job_durdur", "sap_star_login", "scot_mail", "scc4", "bdls", "stms_yapilandirma",
    "batch_job_serbest",
]
NEW_DISABLED_IDS = ["strustsso2_tablolari", "strustsso2_export",
                    "strustsso2_import"]
SSO2_TABLES = ["SSF_PSE_H", "SSF_PSE_D", "TWPSSO2ACL", "SNCSYSACL"]
RFC_TABLES = [
    "RFCDES", "RFCDOC", "RFCDESSECU", "RFCATTRIB", "RFCCHECK", "RFCGO",
    "RFCTA", "RFCCMC", "RFCSTXTAB", "RFCSYSACL", "RFCTRUST", "RFCTYPE",
]


def _by_id():
    return {s.id: s for s in load_catalog(ROOT / "steps")}


def test_repo_catalog_loads_with_all_pilot_steps():
    steps = _by_id()
    assert sorted(steps) == sorted(PILOT_IDS + NEW_DISABLED_IDS)
    assert all(steps[i].enabled for i in PILOT_IDS)


def test_new_steps_are_disabled():
    steps = _by_id()
    for step_id in NEW_DISABLED_IDS:
        assert steps[step_id].enabled is False, step_id


def test_cors_parametre_is_capture():
    step = _by_id()["cors_parametre"]
    assert step.type == "capture"
    assert step.phases == ("pre", "check")
    assert step.enabled is True
    assert step.params["expect_no_diff"] is True
    assert step.params["command"] == (
        "sappfpar pf=/usr/sap/{sid}/SYS/profile/DEFAULT.PFL icf/cors_enabled")


def test_cors_enabled_kontrol_expects_value_1():
    import re
    step = _by_id()["cors_enabled_kontrol"]
    assert step.type == "check" and step.phases == ("check",)
    assert step.title == "CORS parametresi 1 mi (icf/cors_enabled)"
    assert step.params["command"] == _by_id()["cors_parametre"].params["command"]
    rx = step.params["expect_regex"]
    assert re.search(rx, "1\n") and re.search(rx, "1   \n")
    for out in ("0\n", "10\n", "", "icf/cors_enabled = 0\n"):
        assert re.search(rx, out) is None, out


def test_strustsso2_steps():
    steps = _by_id()
    snap = steps["strustsso2_tablolari"]
    assert snap.type == "snapshot" and snap.phases == ("pre", "check")
    assert snap.params["expect_no_diff"] is True
    assert [t["name"] if isinstance(t, dict) else t for t in snap.params["tables"]] == SSO2_TABLES
    exp = steps["strustsso2_export"]
    assert exp.type == "export" and exp.phases == ("pre",)
    assert exp.params == {"name": "strustsso2", "tables": SSO2_TABLES}
    imp = steps["strustsso2_import"]
    assert imp.type == "import" and imp.phases == ("post",)
    assert imp.params == {"name": "strustsso2"}
    post = [s.id for s in load_catalog(ROOT / "steps") if "post" in s.phases]
    assert post.index("rfc_import") < post.index("strustsso2_import")


def test_manual_steps_show_snapshots():
    steps = _by_id()
    assert steps["uconcockpit_kontrol"].params["show"] == ["httpurlloc"]
    assert steps["komsu_rfc_testleri"].params["show"] == ["rfc_tablolari"]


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


def test_first_post_manual_steps_come_before_imports():
    post = [s.id for s in load_catalog(ROOT / "steps") if "post" in s.phases]
    for early in ("batch_job_durdur", "sap_star_login", "scot_mail", "scc4"):
        assert post.index(early) < post.index("rfc_import")
    assert post.index("scc4") < post.index("bdls")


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
