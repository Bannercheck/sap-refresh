import shutil
from pathlib import Path

import pytest

from app.cli import main

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def dirs(tmp_path):
    inv = tmp_path / "inventory"
    inv.mkdir()
    shutil.copy(ROOT / "inventory" / "ORNEK.yaml", inv / "XYZ.yaml")
    return ["--inventory", str(inv), "--catalog", str(ROOT / "steps"),
            "--data", str(tmp_path / "data")]


def no_factory(system):
    raise AssertionError("runner_factory çağrılmamalı")


def test_plan_prints_commands_without_connecting(dirs, capsys):
    assert main([*dirs, "plan", "--sid", "XYZ"], runner_factory=no_factory) == 0
    out = capsys.readouterr().out
    assert any("R3trans" in line for line in out.splitlines())
    assert "sapcontrol -nr 00 -function GetProcessList" in out


def test_plan_lists_disabled_steps_after_commands(dirs, capsys):
    assert main([*dirs, "plan", "--sid", "XYZ"], runner_factory=no_factory) == 0
    lines = capsys.readouterr().out.splitlines()
    disabled = [line for line in lines if line.startswith("kapalı")]
    assert "kapalı  cors_parametre  CORS parametresi" in disabled
    assert {line.split()[1] for line in disabled} == {
        "cors_parametre", "strustsso2_tablolari", "strustsso2_export", "strustsso2_import"}
    first = lines.index(disabled[0])
    assert all(line.startswith("kapalı") for line in lines[first:])
    assert not any("sappfpar" in line for line in lines)


def test_unknown_sid_exits_2(dirs, capsys):
    assert main([*dirs, "plan", "--sid", "ABC"], runner_factory=no_factory) == 2
    assert "ABC" in capsys.readouterr().err


def test_invalid_sid_exits_2(dirs, capsys):
    assert main([*dirs, "start", "--sid", "../x"], runner_factory=no_factory) == 2


def test_skip_without_reason_exits_2(dirs, capsys):
    assert main([*dirs, "start", "--sid", "XYZ"], runner_factory=no_factory) == 0
    assert main([*dirs, "skip", "1", "spnego", "pre"], runner_factory=no_factory) == 2
    assert "gerekçe" in capsys.readouterr().err


def test_unknown_run_exits_2(dirs, capsys):
    assert main([*dirs, "status", "99"], runner_factory=no_factory) == 2
    assert "99" in capsys.readouterr().err


def test_status_shows_turkish_state(dirs, capsys):
    main([*dirs, "start", "--sid", "XYZ"], runner_factory=no_factory)
    capsys.readouterr()
    assert main([*dirs, "status", "1"], runner_factory=no_factory) == 0
    out = capsys.readouterr().out
    assert out.splitlines()[0].endswith("Ön hazırlık")
    assert "rfc_export" in out


def test_diff_missing_file_exits_2(dirs, capsys):
    assert main([*dirs, "diff", "1", "ldap"], runner_factory=no_factory) == 2
    assert capsys.readouterr().err.strip()


# --- F8: status/diff katalogdan bağımsız; diff girdisi ve dosyası doğrulanır ---

def broken_catalog_dirs(dirs, tmp_path):
    cat = tmp_path / "steps"
    shutil.copytree(ROOT / "steps", cat)
    i = dirs.index("--catalog")
    return [*dirs[:i + 1], str(cat), *dirs[i + 2:]], cat


def write_diff(tmp_path, step, text):
    path = tmp_path / "data" / "runs" / "1" / "snapshot" / step / "diff.json"
    path.parent.mkdir(parents=True)
    path.write_text(text, encoding="utf-8")
    return path


def test_status_works_with_broken_catalog(dirs, tmp_path, capsys):
    args, cat = broken_catalog_dirs(dirs, tmp_path)
    assert main([*args, "start", "--sid", "XYZ"], runner_factory=no_factory) == 0
    (cat / "zz_bozuk.yaml").write_text("steps: [", encoding="utf-8")
    capsys.readouterr()
    assert main([*args, "status", "1"], runner_factory=no_factory) == 0
    out = capsys.readouterr().out
    assert out.splitlines()[0].endswith("Ön hazırlık")
    assert "rfc_export" in out


def test_diff_works_with_broken_catalog(dirs, tmp_path, capsys):
    args, cat = broken_catalog_dirs(dirs, tmp_path)
    (cat / "zz_bozuk.yaml").write_text("steps: [", encoding="utf-8")
    write_diff(tmp_path, "ldap", '{"LDAPSERVER": {"added": [], "removed": [], "changed": []}}')
    assert main([*args, "diff", "1", "ldap"], runner_factory=no_factory) == 0
    assert "LDAPSERVER: 0 değişen" in capsys.readouterr().out


@pytest.mark.parametrize("step", ["../ldap", "LDAP", "a/b", "..", "ldap\n", ""])
def test_diff_invalid_step_exits_2(dirs, tmp_path, capsys, step):
    write_diff(tmp_path, "ldap", '{}')
    assert main([*dirs, "diff", "1", step], runner_factory=no_factory) == 2
    assert "Geçersiz adım" in capsys.readouterr().err


@pytest.mark.parametrize("text", ["{bozuk", "[1, 2]", '{"T": {"added": []}}', '{"T": 5}'])
def test_diff_corrupt_file_exits_2(dirs, tmp_path, capsys, text):
    write_diff(tmp_path, "ldap", text)
    assert main([*dirs, "diff", "1", "ldap"], runner_factory=no_factory) == 2
    err = capsys.readouterr().err
    assert err.startswith("Hata: Fark kaydı okunamadı")


def test_diff_unreadable_file_exits_2(dirs, tmp_path, capsys):
    path = write_diff(tmp_path, "ldap", "{}")
    path.unlink()
    path.mkdir()                       # okunamayan yol: dizin -> OSError
    assert main([*dirs, "diff", "1", "ldap"], runner_factory=no_factory) == 2
    assert capsys.readouterr().err.startswith("Hata: Fark kaydı okunamadı")


# --- kullanıcı komutları ---

def answers(monkeypatch, *values):
    it = iter(values)
    monkeypatch.setattr("app.cli.getpass.getpass", lambda prompt="": next(it))


def web_db(tmp_path):
    from app.web.webdb import WebDb
    return WebDb(tmp_path / "data" / "web.db")


def test_user_add(dirs, tmp_path, monkeypatch, capsys):
    from app.web.auth import verify_password
    answers(monkeypatch, "cok-gizli-parola", "cok-gizli-parola")
    assert main([*dirs, "user", "add", "ayse"], runner_factory=no_factory) == 0
    out, err = capsys.readouterr()
    assert "cok-gizli-parola" not in out + err
    assert verify_password("cok-gizli-parola", web_db(tmp_path).get_password_hash("ayse"))


def test_user_add_short_password_exits_2(dirs, tmp_path, monkeypatch, capsys):
    answers(monkeypatch, "kisa-parola", "kisa-parola")
    assert main([*dirs, "user", "add", "ayse"], runner_factory=no_factory) == 2
    out, err = capsys.readouterr()
    assert "12" in err and "kisa-parola" not in out + err
    assert web_db(tmp_path).list_users() == []


def test_user_add_mismatch_exits_2(dirs, tmp_path, monkeypatch, capsys):
    answers(monkeypatch, "cok-gizli-parola", "cok-gizli-parolx")
    assert main([*dirs, "user", "add", "ayse"], runner_factory=no_factory) == 2
    out, err = capsys.readouterr()
    assert "eşleşmiyor" in err and "cok-gizli" not in out + err
    assert web_db(tmp_path).list_users() == []


def test_user_add_duplicate_and_invalid_name(dirs, monkeypatch, capsys):
    answers(monkeypatch, *["cok-gizli-parola"] * 4)
    assert main([*dirs, "user", "add", "ayse"], runner_factory=no_factory) == 0
    assert main([*dirs, "user", "add", "ayse"], runner_factory=no_factory) == 2
    for bad in ("Ayse", "a", "a/b", "x" * 33):
        assert main([*dirs, "user", "add", bad], runner_factory=no_factory) == 2


def test_user_passwd_and_list(dirs, tmp_path, monkeypatch, capsys):
    from app.web.auth import verify_password
    answers(monkeypatch, *["cok-gizli-parola"] * 2, *["yepyeni-parola-1"] * 2)
    assert main([*dirs, "user", "passwd", "ayse"], runner_factory=no_factory) == 2
    assert main([*dirs, "user", "add", "ayse"], runner_factory=no_factory) == 0
    assert main([*dirs, "user", "passwd", "ayse"], runner_factory=no_factory) == 0
    assert verify_password("yepyeni-parola-1", web_db(tmp_path).get_password_hash("ayse"))
    capsys.readouterr()
    assert main([*dirs, "user", "list"], runner_factory=no_factory) == 0
    assert capsys.readouterr().out.split() == ["ayse"]
