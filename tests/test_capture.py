import json

from app.engine.catalog import StepDef
from app.engine.handler import Ctx
from app.engine.inventory import System
from app.engine.runner import CommandResult, FakeRunner
from app.steps.capture import CaptureHandler


def make_system():
    return System(
        sid="C4Q", host="h", instance_no="00", schema="SAPHANADB", client="100",
        ssh_user="c4qadm", ssh_key="/k", hdb_key="K", work_dir="/tmp/w",
        neighbors=(), forbidden_sids=("C4P",),
    )


COMMAND = "sappfpar pf=/usr/sap/{sid}/SYS/profile/DEFAULT.PFL icm/HTTP/cors"


def make_step(command=COMMAND, expect_no_diff=None, phases=("pre", "post")):
    params = {"command": command}
    if expect_no_diff is not None:
        params["expect_no_diff"] = expect_no_diff
    return StepDef(id="cors", title="CORS", type="capture", phases=tuple(phases), params=params)


def ctx(tmp_path, step, phase, runner):
    return Ctx(system=make_system(), runner=runner, run_dir=tmp_path, run_id=1,
               phase=phase, step=step)


def fixed(result):
    return FakeRunner(lambda command, stdin: result)


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


BASE = ("snapshot", "cors")
RENDERED = "sappfpar pf=/usr/sap/C4Q/SYS/profile/DEFAULT.PFL icm/HTTP/cors"


def test_writes_is_false():
    assert CaptureHandler().writes is False


def test_pre_writes_output_lines(tmp_path):
    runner = fixed(CommandResult(0, "a=1\nb=2  \n"))
    r = CaptureHandler().run(ctx(tmp_path, make_step(), "pre", runner))
    assert r.status == "ok", r.message
    assert r.message == "OUTPUT: 2 satır"
    assert runner.calls[0][0] == RENDERED
    base = tmp_path.joinpath(*BASE)
    assert read(base / "pre" / "OUTPUT.json") == {
        "columns": ["LINE"], "rows": [{"LINE": "a=1"}, {"LINE": "b=2  "}]}
    assert not (base / "post").exists()
    assert not (base / "diff.json").exists()


def test_empty_output_gives_zero_rows(tmp_path):
    r = CaptureHandler().run(ctx(tmp_path, make_step(), "pre", fixed(CommandResult(0, ""))))
    assert r.status == "ok"
    assert read(tmp_path.joinpath(*BASE, "pre", "OUTPUT.json"))["rows"] == []


def test_post_writes_post_and_diff(tmp_path):
    h = CaptureHandler()
    step = make_step()
    assert h.run(ctx(tmp_path, step, "pre", fixed(CommandResult(0, "a=1\nb=2\n")))).status == "ok"
    r = h.run(ctx(tmp_path, step, "post", fixed(CommandResult(0, "a=1\nc=3\n"))))
    assert r.status == "ok", r.message
    assert r.message == "OUTPUT: 0 değişti, 1 eksik, 1 yeni"
    base = tmp_path.joinpath(*BASE)
    assert read(base / "post" / "OUTPUT.json")["rows"] == [{"LINE": "a=1"}, {"LINE": "c=3"}]
    assert read(base / "diff.json") == {
        "OUTPUT": {"added": [{"LINE": "c=3"}], "removed": [{"LINE": "b=2"}], "changed": []}}


def test_expect_no_diff_with_diff_fails(tmp_path):
    h = CaptureHandler()
    step = make_step(expect_no_diff=True, phases=("pre", "check"))
    assert h.run(ctx(tmp_path, step, "pre", fixed(CommandResult(0, "a=1\n")))).status == "ok"
    r = h.run(ctx(tmp_path, step, "check", fixed(CommandResult(0, "a=2\n"))))
    assert r.status == "failed"
    assert (tmp_path.joinpath(*BASE, "diff.json")).exists()


def test_expect_no_diff_without_diff_ok(tmp_path):
    h = CaptureHandler()
    step = make_step(expect_no_diff=True, phases=("pre", "check"))
    assert h.run(ctx(tmp_path, step, "pre", fixed(CommandResult(0, "a=1\n")))).status == "ok"
    r = h.run(ctx(tmp_path, step, "check", fixed(CommandResult(0, "a=1\n"))))
    assert r.status == "ok", r.message


def test_post_without_pre_fails_without_running(tmp_path):
    runner = fixed(CommandResult(0, "a=1\n"))
    r = CaptureHandler().run(ctx(tmp_path, make_step(), "post", runner))
    assert r.status == "failed"
    assert "ön hazırlık kaydı yok" in r.message
    assert runner.calls == []


def test_nonzero_exit_with_empty_stderr_never_puts_stdout_in_message(tmp_path):
    runner = fixed(CommandResult(1, "parola=GizliDeger999\n", ""))
    r = CaptureHandler().run(ctx(tmp_path, make_step(), "pre", runner))
    assert r.status == "failed"
    assert "GizliDeger999" not in r.message
    assert "bayt" in r.message and "1" in r.message
    assert not tmp_path.joinpath(*BASE, "pre", "OUTPUT.json").exists()


def test_nonzero_exit_stderr_trimmed_to_500_chars(tmp_path):
    runner = fixed(CommandResult(2, "gizli", "E" * 600 + "SON"))
    r = CaptureHandler().run(ctx(tmp_path, make_step(), "pre", runner))
    assert r.status == "failed"
    assert "E" * 500 in r.message and "E" * 501 not in r.message and "SON" not in r.message
    assert "gizli" not in r.message


def test_template_error_fails_without_running(tmp_path):
    for command in ("echo {yok}", "echo {", "echo {sid.x}"):
        runner = fixed(CommandResult(0, "x\n"))
        r = CaptureHandler().run(ctx(tmp_path, make_step(command), "pre", runner))
        assert r.status == "failed", command
        assert runner.calls == []


def test_wrong_phase_fails(tmp_path):
    runner = fixed(CommandResult(0, "x\n"))
    r = CaptureHandler().run(ctx(tmp_path, make_step(phases=("pre",)), "post", runner))
    assert r.status == "failed"
    assert runner.calls == []


def test_commands_does_not_call_runner(tmp_path):
    runner = fixed(CommandResult(0))
    step = make_step("x {sid} {instance_no} {schema} {client} {hdb_key}")
    assert CaptureHandler().commands(ctx(tmp_path, step, "pre", runner)) == [
        "x C4Q 00 SAPHANADB 100 K"]
    assert runner.calls == []


def test_commands_with_bad_template_is_empty(tmp_path):
    runner = fixed(CommandResult(0))
    assert CaptureHandler().commands(ctx(tmp_path, make_step("echo {yok}"), "pre", runner)) == []
