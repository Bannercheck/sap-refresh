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
