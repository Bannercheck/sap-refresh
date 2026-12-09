"""Uçtan uca: depodaki katalog, CLI ve tablo başına sabit hdbsql çıktısı veren FakeRunner."""

import re
import shutil
from pathlib import Path

import pytest

from app.cli import main
from app.engine.runner import CommandResult, FakeRunner
from app.engine.store import Store

ROOT = Path(__file__).resolve().parent.parent
RAW_PASSWORD = "GizliParola123"

TABLE_OUTPUT = {
    "CVERS": 'COMPONENT,RELEASE\n"SAP_BASIS","758"\n',
    "DBCON": f'CON_NAME,DBMS,PASSWORD\n"BW_DB","HDB","{RAW_PASSWORD}"\n',
    "RFCDES": 'RFCDEST,RFCTYPE,RFCOPTIONS\n"C4R_RFC","3","H=ornek-host"\n',
}
GENERIC_OUTPUT = 'NAME,VALUE\n"A","1"\n'
RFCDES_AFTER_RESTORE = 'RFCDEST,RFCTYPE,RFCOPTIONS\n"C4R_RFC","3","H=baska-host"\n'

TABLE_RE = re.compile(r'FROM "[^"]+"\."([^"]+)"')


def make_runner(state):
    def respond(command, stdin):
        if command == "echo $SAPSYSTEMNAME":
            return CommandResult(0, "XYZ\n")
        if command.startswith("sappfpar"):
            return CommandResult(0, "1\n")
        if command.startswith("sapcontrol"):
            return CommandResult(3, "GREEN")
        if command.startswith("hdbsql"):
            table = TABLE_RE.search(command).group(1)
            if table == "RFCDES" and state.get("rfcdes_changed") and state.get("restored"):
                return CommandResult(0, RFCDES_AFTER_RESTORE)
            return CommandResult(0, TABLE_OUTPUT.get(table, GENERIC_OUTPUT))
        return CommandResult(0)  # mkdir, cat, test -s, R3trans
    return FakeRunner(respond)


@pytest.fixture
def env(tmp_path):
    inv = tmp_path / "inventory"
    inv.mkdir()
    shutil.copy(ROOT / "inventory" / "ORNEK.yaml", inv / "XYZ.yaml")
    data = tmp_path / "data"
    state: dict = {}
    runner = make_runner(state)
    args = ["--inventory", str(inv), "--catalog", str(ROOT / "steps"), "--data", str(data)]

    def cli(*argv):
        return main([*args, *argv], runner_factory=lambda system: runner)

    return cli, data, state, runner


def drive(cli, store, run_id):
    """advance çağırır; bekleyen manual adımları onaylar; ilerleme durana kadar sürer."""
    while True:
        assert cli("advance", str(run_id)) == 0
        waiting = [r for r in store.steps(run_id) if r.status == "waiting"]
        if not waiting:
            return store.get_run(run_id).state
        for row in waiting:
            assert cli("done", str(run_id), row.step_id, row.phase, "--note", "yapıldı") == 0


def start(cli, capsys):
    assert cli("start", "--sid", "XYZ") == 0
    return int(re.search(r"\d+", capsys.readouterr().out).group())


def test_full_refresh_reaches_done(env, capsys):
    cli, data, state, runner = env
    run_id = start(cli, capsys)
    store = Store(data / "state.db")

    assert drive(cli, store, run_id) == "WAIT_RESTORE"
    assert cli("confirm-restore", str(run_id)) == 0
    state["restored"] = True
    assert drive(cli, store, run_id) == "DONE"

    statuses = {(r.step_id, r.phase): r.status for r in store.steps(run_id)}
    assert statuses[("rfc_tablolari", "check")] == "ok"
    assert set(statuses.values()) == {"ok"}

    dbcon = (data / "runs" / str(run_id) / "snapshot" / "dbcon" / "pre" / "DBCON.json")
    text = dbcon.read_text(encoding="utf-8")
    assert RAW_PASSWORD not in text
    assert "sha256:" in text

    # R3trans import'tan önce SID doğrulandı
    commands = [c for c, _ in runner.calls]
    assert commands.index("echo $SAPSYSTEMNAME") < max(
        i for i, c in enumerate(commands) if c.startswith("R3trans") and "_imp" in c)

    capsys.readouterr()
    assert cli("status", str(run_id)) == 0
    assert capsys.readouterr().out.splitlines()[0].endswith("Tamamlandı")
    assert cli("diff", str(run_id), "dbcon") == 0
    assert "DBCON" in capsys.readouterr().out


def test_rfcdes_changed_after_restore_fails_check(env, capsys):
    cli, data, state, _ = env
    state["rfcdes_changed"] = True
    run_id = start(cli, capsys)
    store = Store(data / "state.db")

    assert drive(cli, store, run_id) == "WAIT_RESTORE"
    assert cli("confirm-restore", str(run_id)) == 0
    state["restored"] = True
    assert drive(cli, store, run_id) == "CHECK"

    statuses = {(r.step_id, r.phase): r.status for r in store.steps(run_id)}
    assert statuses[("rfc_tablolari", "check")] == "failed"

    capsys.readouterr()
    assert cli("diff", str(run_id), "rfc_tablolari") == 0
    out = capsys.readouterr().out
    assert "RFCDES" in out
    assert "baska-host" in out
