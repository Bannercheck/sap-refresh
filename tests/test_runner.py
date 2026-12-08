from app.engine.runner import CommandResult, FakeRunner


def test_fake_runner_records_calls_and_returns_responder_result():
    seen = []

    def responder(command, stdin):
        seen.append((command, stdin))
        return CommandResult(exit_code=3, stdout=f"out:{command}", stderr="err")

    runner = FakeRunner(responder)
    r1 = runner.run("ls -l")
    r2 = runner.run("cat", stdin="veri")

    assert r1 == CommandResult(3, "out:ls -l", "err")
    assert r2 == CommandResult(3, "out:cat", "err")
    assert runner.calls == [("ls -l", None), ("cat", "veri")]
    assert seen == runner.calls


def test_command_result_defaults():
    assert CommandResult(0) == CommandResult(exit_code=0, stdout="", stderr="")
