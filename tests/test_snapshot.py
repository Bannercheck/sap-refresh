import json

from app.engine.catalog import StepDef
from app.engine.handler import Ctx
from app.engine.inventory import System
from app.engine.runner import CommandResult, FakeRunner
from app.steps.hdbsql import build_query_command
from app.steps.snapshot import SnapshotHandler


def make_system():
    return System(
        sid="C4Q", host="h", instance_no="00", schema="SAPHANADB", client="100",
        ssh_user="c4qadm", ssh_key="/k", hdb_key="K", work_dir="/tmp/w",
        neighbors=(), forbidden_sids=("C4P",),
    )


def make_step(tables, expect_no_diff=None, phases=("pre", "post")):
    params = {"tables": tables}
    if expect_no_diff is not None:
        params["expect_no_diff"] = expect_no_diff
    return StepDef(id="usr", title="Kullanıcılar", type="snapshot",
                   phases=tuple(phases), params=params)


def table_runner(outputs):
    """outputs: tablo adı -> CommandResult"""
    def responder(command, stdin):
        for name, res in outputs.items():
            if f'."{name}"' in command:
                return res
        raise AssertionError(command)
    return FakeRunner(responder)


def ctx(tmp_path, step, phase, runner):
    return Ctx(system=make_system(), runner=runner, run_dir=tmp_path, run_id=1,
               phase=phase, step=step)


USR_PRE = CommandResult(0, 'BNAME,PASSCODE,CLASS\n"ALI","h1","A"\n"VELI","h2","B"\n')
USR_POST = CommandResult(0, 'BNAME,PASSCODE,CLASS\n"ALI","h1","X"\n"AYSE","h3","C"\n')
TABLES = [{"name": "USR02", "keys": ["BNAME"], "mask": ["PASSCODE"]}, "/ABC/T"]
ABC = CommandResult(0, 'A\n"1"\n')


def test_writes_is_false():
    assert SnapshotHandler().writes is False


def test_pre_and_post_files_and_diff(tmp_path):
    step = make_step(TABLES)
    h = SnapshotHandler()
    r = h.run(ctx(tmp_path, step, "pre", table_runner({"USR02": USR_PRE, "/ABC/T": ABC})))
    assert r.status == "ok", r.message
    base = tmp_path / "snapshot" / "usr"
    pre = json.loads((base / "pre" / "USR02.json").read_text(encoding="utf-8"))
    assert pre["columns"] == ["BNAME", "PASSCODE", "CLASS"]
    assert pre["rows"][0]["PASSCODE"].startswith("sha256:")
    assert "h1" not in (base / "pre" / "USR02.json").read_text(encoding="utf-8")
    assert (base / "pre" / "_ABC_T.json").exists()
    assert not (base / "post").exists()
    assert not (base / "diff.json").exists()

    r = h.run(ctx(tmp_path, step, "post", table_runner({"USR02": USR_POST, "/ABC/T": ABC})))
    assert r.status == "ok", r.message
    assert (base / "post" / "USR02.json").exists()
    assert (base / "post" / "_ABC_T.json").exists()
    diff = json.loads((base / "diff.json").read_text(encoding="utf-8"))
    assert set(diff) == {"USR02", "/ABC/T"}
    assert diff["USR02"]["changed"] == [{"key": {"BNAME": "ALI"}, "columns": {"CLASS": ["A", "X"]}}]
    assert [row["BNAME"] for row in diff["USR02"]["removed"]] == ["VELI"]
    assert [row["BNAME"] for row in diff["USR02"]["added"]] == ["AYSE"]
    assert diff["/ABC/T"] == {"added": [], "removed": [], "changed": []}
    assert "h2" not in (base / "diff.json").read_text(encoding="utf-8")
    assert r.message == "USR02: 1 değişti, 1 eksik, 1 yeni; /ABC/T: 0 değişti, 0 eksik, 0 yeni"


def test_hdbsql_error_fails_with_table_name(tmp_path):
    # Review Focus 1
    step = make_step(["ZYOK"])
    runner = table_runner({"ZYOK": CommandResult(1, "", "invalid table name")})
    r = SnapshotHandler().run(ctx(tmp_path, step, "pre", runner))
    assert r.status == "failed"
    assert "ZYOK" in r.message and "invalid table name" in r.message


def test_unknown_mask_column_fails_and_writes_nothing(tmp_path):
    # Review Focus 5
    step = make_step([{"name": "USR02", "keys": ["BNAME"], "mask": ["PASWORD"]}])
    r = SnapshotHandler().run(ctx(tmp_path, step, "pre", table_runner({"USR02": USR_PRE})))
    assert r.status == "failed"
    assert "PASWORD" in r.message and "USR02" in r.message
    assert not (tmp_path / "snapshot" / "usr" / "pre" / "USR02.json").exists()
    assert "h1" not in r.message


def test_unknown_key_column_fails(tmp_path):
    step = make_step([{"name": "USR02", "keys": ["BNAM"]}])
    r = SnapshotHandler().run(ctx(tmp_path, step, "pre", table_runner({"USR02": USR_PRE})))
    assert r.status == "failed"
    assert "BNAM" in r.message


def test_expect_no_diff_with_diff_fails(tmp_path):
    step = make_step([{"name": "USR02", "keys": ["BNAME"], "mask": ["PASSCODE"]}],
                     expect_no_diff=True)
    h = SnapshotHandler()
    assert h.run(ctx(tmp_path, step, "pre", table_runner({"USR02": USR_PRE}))).status == "ok"
    r = h.run(ctx(tmp_path, step, "post", table_runner({"USR02": USR_POST})))
    assert r.status == "failed"
    assert (tmp_path / "snapshot" / "usr" / "diff.json").exists()


def test_expect_no_diff_without_diff_ok(tmp_path):
    step = make_step(["USR02"], expect_no_diff=True, phases=("pre", "check"))
    h = SnapshotHandler()
    assert h.run(ctx(tmp_path, step, "pre", table_runner({"USR02": USR_PRE}))).status == "ok"
    r = h.run(ctx(tmp_path, step, "check", table_runner({"USR02": USR_PRE})))
    assert r.status == "ok", r.message


def test_post_without_pre_fails(tmp_path):
    step = make_step(["USR02"])
    r = SnapshotHandler().run(ctx(tmp_path, step, "post", table_runner({"USR02": USR_POST})))
    assert r.status == "failed"
    assert "ön hazırlık kaydı yok" in r.message


def test_where_passed_through(tmp_path):
    step = make_step([{"name": "USR02", "where": "MANDT = '100'"}])
    runner = table_runner({"USR02": USR_PRE})
    assert SnapshotHandler().run(ctx(tmp_path, step, "pre", runner)).status == "ok"
    assert runner.calls[0][0] == build_query_command("K", "SAPHANADB", "USR02", "MANDT = '100'")


def test_where_with_semicolon_or_newline_fails(tmp_path):
    for where in ("1=1; DROP TABLE X", "1=1\nOR 1=1"):
        step = make_step([{"name": "USR02", "where": where}])
        runner = table_runner({"USR02": USR_PRE})
        r = SnapshotHandler().run(ctx(tmp_path, step, "pre", runner))
        assert r.status == "failed"
        assert runner.calls == []


def test_commands_does_not_call_runner(tmp_path):
    step = make_step(TABLES)
    runner = FakeRunner(lambda c, s: CommandResult(0))
    cmds = SnapshotHandler().commands(ctx(tmp_path, step, "pre", runner))
    assert cmds == [
        build_query_command("K", "SAPHANADB", "USR02"),
        build_query_command("K", "SAPHANADB", "/ABC/T"),
    ]
    assert runner.calls == []


def test_hdbsql_error_with_empty_stderr_never_puts_stdout_in_message(tmp_path):
    # F2: stdout maskelenmemiş satır içerebilir; mesaja asla girmez.
    secret = '"ALI","GizliDeger999"'
    step = make_step(["ZYOK"])
    runner = table_runner({"ZYOK": CommandResult(1, f"BNAME,PASSCODE\n{secret}\n", "")})
    r = SnapshotHandler().run(ctx(tmp_path, step, "pre", runner))
    assert r.status == "failed"
    assert "GizliDeger999" not in r.message
    assert "ZYOK" in r.message and "bayt" in r.message


def test_hdbsql_error_stderr_trimmed_to_500_chars(tmp_path):
    step = make_step(["ZYOK"])
    runner = table_runner({"ZYOK": CommandResult(1, "gizli", "E" * 600 + "SON")})
    r = SnapshotHandler().run(ctx(tmp_path, step, "pre", runner))
    assert r.status == "failed"
    assert "E" * 500 in r.message and "E" * 501 not in r.message and "SON" not in r.message
    assert "gizli" not in r.message
