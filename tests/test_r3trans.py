from app.engine.catalog import StepDef
from app.engine.handler import Ctx
from app.engine.inventory import System
from app.engine.runner import CommandResult, FakeRunner
from app.steps.r3trans import ExportHandler, ImportHandler

TABLES = [
    "USR01", "USR02", "USR04", "USR05", "USR06", "USR21", "UST04", "UST10C",
    "AGR_USERS", "ADRP", "RFCDES", "/BIC/TEST",
]
DIR = "/tmp/w/7"
DAT = f"{DIR}/usr.dat"
EXP_CTL = f"{DIR}/usr_exp.ctl"
EXP_LOG = f"{DIR}/usr_exp.log"
IMP_CTL = f"{DIR}/usr_imp.ctl"
IMP_LOG = f"{DIR}/usr_imp.log"


def make_system():
    return System(
        sid="C4Q", host="h", instance_no="00", schema="SAPHANADB", client="100",
        ssh_user="c4qadm", ssh_key="/k", hdb_key="K", work_dir="/tmp/w",
        neighbors=(), forbidden_sids=("C4P",),
    )


def make_ctx(runner, params, step_type="r3trans_export", phase="pre"):
    step = StepDef(id="usr", title="Kullanıcılar", type=step_type,
                   phases=(phase,), params=params)
    return Ctx(system=make_system(), runner=runner, run_dir="/unused", run_id=7,
               phase=phase, step=step)


def runner_with(r3trans_rc=0, test_rc=0, tail="satır1\nsatır2\n"):
    def responder(command, stdin):
        if command.startswith("R3trans "):
            return CommandResult(r3trans_rc, "R3trans çıktı")
        if command.startswith("test -s "):
            return CommandResult(test_rc)
        if command.startswith("tail "):
            return CommandResult(0, tail)
        return CommandResult(0)
    return FakeRunner(responder)


EXPORT_CTL_TEXT = (
    "export\n"
    "client = 100\n"
    f"file = '{DAT}'\n"
    + "".join(f"select * from {t}\n" for t in TABLES)
)

EXPORT_CALLS = [
    (f"mkdir -p {DIR}", None),
    (f"cat > {EXP_CTL}", EXPORT_CTL_TEXT),
    (f"R3trans -w {EXP_LOG} {EXP_CTL}", None),
]


def export_params():
    return {"name": "usr", "tables": list(TABLES)}


# --- Export ---------------------------------------------------------------

def test_export_writes_flag():
    assert ExportHandler.writes is True   # F4: uzak dosya sistemine yazar
    assert ImportHandler.writes is True


def test_export_calls_and_control_file_exact():
    runner = runner_with(0)
    result = ExportHandler().run(make_ctx(runner, export_params()))
    assert runner.calls == EXPORT_CALLS
    assert result.status == "ok"


def test_export_rc4_ok_with_warning():
    runner = runner_with(4)
    result = ExportHandler().run(make_ctx(runner, export_params()))
    assert result.status == "ok"
    assert "uyarılarla tamamlandı" in result.message
    assert runner.calls == EXPORT_CALLS


def test_export_rc8_failed_with_log_tail():
    runner = runner_with(8, tail="E: tablo yok\nE: bitti\n")
    result = ExportHandler().run(make_ctx(runner, export_params()))
    assert result.status == "failed"
    assert "8" in result.message
    assert "E: tablo yok" in result.message and "E: bitti" in result.message
    assert runner.calls == EXPORT_CALLS + [(f"tail -n 20 {EXP_LOG}", None)]


def test_export_invalid_name_fails_without_commands():
    for bad in ["Usr", "usr;rm", "usr\n", "", "../x", None]:
        runner = runner_with(0)
        result = ExportHandler().run(make_ctx(runner, {"name": bad, "tables": ["USR02"]}))
        assert result.status == "failed", bad
        assert runner.calls == [], bad


def test_export_commands_does_not_run():
    runner = runner_with(0)
    cmds = ExportHandler().commands(make_ctx(runner, export_params()))
    assert cmds == [c for c, _ in EXPORT_CALLS]
    assert runner.calls == []


def test_paths_are_shell_quoted():
    system = make_system()
    sys2 = System(**{**system.__dict__, "work_dir": "/tmp/my dir"})
    step = StepDef(id="usr", title="t", type="r3trans_export", phases=("pre",),
                   params=export_params())
    runner = runner_with(0)
    ctx = Ctx(system=sys2, runner=runner, run_dir="/unused", run_id=7, phase="pre", step=step)
    cmds = ExportHandler().commands(ctx)
    assert cmds[0] == "mkdir -p '/tmp/my dir/7'"
    assert cmds[1] == "cat > '/tmp/my dir/7/usr_exp.ctl'"


# --- Import ---------------------------------------------------------------

IMPORT_CTL_TEXT = f"import\nfile = '{DAT}'\n"
IMPORT_CALLS = [
    (f"test -s {DAT}", None),
    (f"mkdir -p {DIR}", None),
    (f"cat > {IMP_CTL}", IMPORT_CTL_TEXT),
    (f"R3trans -w {IMP_LOG} {IMP_CTL}", None),
]


def import_ctx(runner, name="usr"):
    return make_ctx(runner, {"name": name}, step_type="r3trans_import", phase="post")


def test_import_missing_dat_fails_without_r3trans():
    runner = runner_with(0, test_rc=1)
    result = ImportHandler().run(import_ctx(runner))
    assert result.status == "failed"
    assert "export dosyası yok" in result.message
    assert runner.calls == [(f"test -s {DAT}", None)]
    assert not any(c.startswith("R3trans") for c, _ in runner.calls)


def test_import_rc0_ok():
    runner = runner_with(0)
    result = ImportHandler().run(import_ctx(runner))
    assert result.status == "ok"
    assert runner.calls == IMPORT_CALLS


def test_import_rc4_ok_with_warning():
    runner = runner_with(4)
    result = ImportHandler().run(import_ctx(runner))
    assert result.status == "ok"
    assert "uyarılarla tamamlandı" in result.message


def test_import_rc12_failed_with_log_tail():
    runner = runner_with(12, tail="E: import hatası\n")
    result = ImportHandler().run(import_ctx(runner))
    assert result.status == "failed"
    assert "E: import hatası" in result.message
    assert runner.calls[-1] == (f"tail -n 20 {IMP_LOG}", None)


def test_import_invalid_name_fails_without_commands():
    runner = runner_with(0)
    result = ImportHandler().run(import_ctx(runner, name="Bad-Name"))
    assert result.status == "failed"
    assert runner.calls == []


def test_import_commands_does_not_run():
    runner = runner_with(0)
    cmds = ImportHandler().commands(import_ctx(runner))
    assert cmds == [c for c, _ in IMPORT_CALLS]
    assert runner.calls == []
