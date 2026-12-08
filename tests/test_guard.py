import pytest

from app.engine.guard import SID_COMMAND, SidMismatch, verify_sid
from app.engine.inventory import System
from app.engine.runner import CommandResult, FakeRunner


def make_system(sid="C4Q", forbidden=("C4P",)):
    return System(
        sid=sid, host="h", instance_no="00", schema="SAPHANADB", client="100",
        ssh_user="c4qadm", ssh_key="/k", hdb_key="K", work_dir="/tmp/w",
        neighbors=(), forbidden_sids=tuple(forbidden),
    )


def fake(result):
    return FakeRunner(lambda command, stdin: result)


def test_matching_sid_passes_and_runs_sid_command():
    runner = fake(CommandResult(0, "C4Q\n"))
    verify_sid(make_system(), runner)
    assert runner.calls == [(SID_COMMAND, None)]
    assert SID_COMMAND == "echo $SAPSYSTEMNAME"


def test_different_sid_raises_with_both_sids():
    with pytest.raises(SidMismatch) as exc:
        verify_sid(make_system(forbidden=()), fake(CommandResult(0, "C4P\n")))
    assert "C4Q" in str(exc.value) and "C4P" in str(exc.value)


def test_nonzero_exit_raises():
    with pytest.raises(SidMismatch):
        verify_sid(make_system(), fake(CommandResult(1, "C4Q\n", "hata")))


def test_empty_stdout_raises():
    with pytest.raises(SidMismatch):
        verify_sid(make_system(), fake(CommandResult(0, "  \n")))


def test_forbidden_sid_raises_even_if_it_matches_system_sid():
    # Envanter yükleyicisi bunu engeller; koruma yine de kendi başına reddetmeli.
    system = make_system(sid="C4P", forbidden=("C4P",))
    with pytest.raises(SidMismatch) as exc:
        verify_sid(system, fake(CommandResult(0, "C4P\n")))
    assert "C4P" in str(exc.value)
