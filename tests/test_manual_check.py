from app.engine.catalog import StepDef
from app.engine.handler import Ctx
from app.engine.inventory import System
from app.engine.runner import CommandResult, FakeRunner
from app.steps import HANDLERS
from app.steps.capture import CaptureHandler
from app.steps.check import CheckHandler
from app.steps.manual import ManualHandler
from app.steps.r3trans import ExportHandler, ImportHandler
from app.steps.snapshot import SnapshotHandler


def make_system():
    return System(
        sid="C4Q", host="h", instance_no="00", schema="SAPHANADB", client="100",
        ssh_user="c4qadm", ssh_key="/k", hdb_key="K", work_dir="/tmp/w",
        neighbors=(), forbidden_sids=("C4P",),
    )


def make_ctx(runner, params, step_type="check"):
    step = StepDef(id="s1", title="Adım", type=step_type, phases=("post",), params=params)
    return Ctx(system=make_system(), runner=runner, run_dir="/unused", run_id=1,
               phase="post", step=step)


def fixed(exit_code=0, stdout=""):
    return FakeRunner(lambda command, stdin: CommandResult(exit_code, stdout))


# --- manual ---

def test_manual_waits_with_instructions_and_runs_nothing():
    runner = fixed()
    ctx = make_ctx(runner, {"instructions": "SM37'de işleri durdurun."}, "manual")
    h = ManualHandler()
    assert h.writes is False
    assert h.run(ctx).status == "waiting"
    assert h.run(ctx).message == "SM37'de işleri durdurun."
    assert h.commands(ctx) == []
    assert runner.calls == []


def test_manual_without_instructions_fails():
    runner = fixed()
    res = ManualHandler().run(make_ctx(runner, {}, "manual"))
    assert res.status == "failed"
    assert "instructions" in res.message
    assert runner.calls == []


# --- check ---

def test_check_writes_false():
    assert CheckHandler().writes is False


def test_check_default_expect_exit_zero():
    assert CheckHandler().run(make_ctx(fixed(0), {"command": "true"})).status == "ok"
    res = CheckHandler().run(make_ctx(fixed(1, "çıktı"), {"command": "true"}))
    assert res.status == "failed"


def test_check_expect_exit_matches():
    ctx = make_ctx(fixed(3), {"command": "x", "expect_exit": 3})
    assert CheckHandler().run(ctx).status == "ok"


def test_check_expect_exit_mismatch_message():
    ctx = make_ctx(fixed(4, "a" * 600), {"command": "x", "expect_exit": 3})
    res = CheckHandler().run(ctx)
    assert res.status == "failed"
    assert "3" in res.message and "4" in res.message
    assert "a" * 500 in res.message
    assert "a" * 501 not in res.message


def test_check_regex_matches():
    ctx = make_ctx(fixed(0, "GREEN, Running\n"), {"command": "x", "expect_regex": r"GREEN"})
    assert CheckHandler().run(ctx).status == "ok"


def test_check_regex_does_not_match():
    ctx = make_ctx(fixed(0, "YELLOW\n"), {"command": "x", "expect_regex": r"GREEN"})
    res = CheckHandler().run(ctx)
    assert res.status == "failed"
    assert "GREEN" in res.message
    assert "YELLOW" in res.message


def test_check_regex_uses_search_not_match():
    ctx = make_ctx(fixed(0, "durum: GREEN"), {"command": "x", "expect_regex": r"GREEN$"})
    assert CheckHandler().run(ctx).status == "ok"


def test_check_fills_placeholders():
    runner = fixed(0)
    cmd = "sapcontrol -nr {instance_no} {sid} {schema} {client} {hdb_key}"
    ctx = make_ctx(runner, {"command": cmd})
    expected = "sapcontrol -nr 00 C4Q SAPHANADB 100 K"
    assert CheckHandler().commands(ctx) == [expected]
    assert CheckHandler().run(ctx).status == "ok"
    assert runner.calls == [(expected, None)]


def test_check_commands_does_not_run():
    runner = fixed(0)
    CheckHandler().commands(make_ctx(runner, {"command": "sapcontrol -nr {instance_no}"}))
    assert runner.calls == []


def test_check_unknown_placeholder_fails_without_running():
    runner = fixed(0)
    ctx = make_ctx(runner, {"command": "echo {foo}"})
    res = CheckHandler().run(ctx)
    assert res.status == "failed"
    assert "foo" in res.message
    assert runner.calls == []
    assert CheckHandler().commands(ctx) == []


def test_check_missing_command_fails():
    runner = fixed(0)
    res = CheckHandler().run(make_ctx(runner, {}))
    assert res.status == "failed"
    assert "command" in res.message
    assert runner.calls == []


# --- registry ---

def test_handlers_registry_has_all_six_types():
    assert set(HANDLERS) == {"snapshot", "export", "import", "manual", "check", "capture"}
    assert isinstance(HANDLERS["snapshot"], SnapshotHandler)
    assert isinstance(HANDLERS["export"], ExportHandler)
    assert isinstance(HANDLERS["import"], ImportHandler)
    assert isinstance(HANDLERS["manual"], ManualHandler)
    assert isinstance(HANDLERS["check"], CheckHandler)
    assert isinstance(HANDLERS["capture"], CaptureHandler)
