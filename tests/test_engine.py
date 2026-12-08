import pytest

from app.engine.catalog import StepDef
from app.engine.engine import Engine, EngineError
from app.engine.handler import Ctx, StepResult
from app.engine.inventory import System
from app.engine.runner import CommandResult, FakeRunner
from app.engine.store import Store


def make_system(sid="C4Q"):
    return System(
        sid=sid, host="h", instance_no="00", schema="SAPHANADB", client="100",
        ssh_user="c4qadm", ssh_key="/k", hdb_key="K", work_dir="/tmp/w",
        neighbors=(), forbidden_sids=("C4P",),
    )


def step(id, type, phases):
    return StepDef(id=id, title=id, type=type, phases=tuple(phases), params={})


# Katalog sırası: a (pre+post), b (pre+check), c (post) -> beklenen satır sırası
CATALOG = [
    step("a", "snapshot", ["pre", "post"]),
    step("b", "check", ["pre", "check"]),
    step("c", "manual", ["post"]),
]
ORDER = [("a", "pre"), ("b", "pre"), ("a", "post"), ("c", "post"), ("b", "check")]


class FakeHandler:
    def __init__(self, log, writes=False, results=None, error=None):
        self.writes = writes
        self.log = log
        self.results = results or {}   # (step_id, phase) -> [StepResult, ...]
        self.error = error

    def commands(self, ctx: Ctx) -> list[str]:
        return [f"cmd {ctx.step.id} {ctx.phase}"]

    def run(self, ctx: Ctx) -> StepResult:
        self.log.append((ctx.step.id, ctx.phase))
        if self.error is not None:
            raise self.error
        queue = self.results.get((ctx.step.id, ctx.phase))
        if queue:
            return queue.pop(0)
        return StepResult("ok")


def sid_runner(sid="C4Q"):
    return FakeRunner(lambda command, stdin: CommandResult(0, sid + "\n"))


def make_engine(tmp_path, handlers, runner=None, store=None, catalog=CATALOG):
    return Engine(
        store=store or Store(tmp_path / "s.db"), system=make_system(),
        catalog=catalog, runner=runner or sid_runner(), data_dir=tmp_path,
        handlers=handlers,
    )


def all_handlers(h):
    return {"snapshot": h, "check": h, "manual": h}


def statuses(eng, rid):
    return [(r.step_id, r.phase, r.status) for r in eng.store.steps(rid)]


def test_start_creates_rows_in_order_and_run_dir(tmp_path):
    eng = make_engine(tmp_path, all_handlers(FakeHandler([])))
    rid = eng.start()
    assert [(r.step_id, r.phase) for r in eng.store.steps(rid)] == ORDER
    assert eng.store.get_run(rid).state == "PRE"
    assert (tmp_path / "runs" / str(rid)).is_dir()


def test_start_without_handler_for_type_raises(tmp_path):
    h = FakeHandler([])
    eng = make_engine(tmp_path, {"snapshot": h, "check": h})
    with pytest.raises(EngineError):
        eng.start()
    assert eng.store.list_runs() == []


def test_happy_path_states_and_order(tmp_path):
    log = []
    eng = make_engine(tmp_path, all_handlers(FakeHandler(log)))
    rid = eng.start()
    assert eng.advance(rid) == "WAIT_RESTORE"
    assert log == [("a", "pre"), ("b", "pre")]
    eng.confirm_restore(rid)
    assert eng.store.get_run(rid).state == "POST"
    assert eng.advance(rid) == "DONE"
    assert log == ORDER
    assert all(s == "ok" for _, _, s in statuses(eng, rid))
    assert eng.advance(rid) == "DONE"
    assert log == ORDER


def test_ctx_contents(tmp_path):
    seen = []

    class Spy(FakeHandler):
        def run(self, ctx):
            seen.append(ctx)
            return StepResult("ok")

    eng = make_engine(tmp_path, all_handlers(Spy([])))
    rid = eng.start()
    eng.advance(rid)
    ctx = seen[0]
    assert (ctx.run_id, ctx.phase, ctx.step) == (rid, "pre", CATALOG[0])
    assert ctx.run_dir == tmp_path / "runs" / str(rid)
    assert ctx.system == make_system() and ctx.runner is eng.runner


def test_failed_stops_then_retry_continues(tmp_path):
    log = []
    h = FakeHandler(log, results={("a", "pre"): [StepResult("failed", "bozuk")]})
    eng = make_engine(tmp_path, all_handlers(h))
    rid = eng.start()
    assert eng.advance(rid) == "PRE"
    assert log == [("a", "pre")]
    row = eng.store.steps(rid, "pre")[0]
    assert (row.status, row.message) == ("failed", "bozuk")
    # retry olmadan advance: başarısız adımın ötesine geçilmez
    assert eng.advance(rid) == "PRE"
    assert log == [("a", "pre")]
    eng.retry(rid, "a", "pre")
    assert eng.store.steps(rid, "pre")[0].status == "pending"
    assert eng.advance(rid) == "WAIT_RESTORE"
    assert log == [("a", "pre"), ("a", "pre"), ("b", "pre")]


def test_retry_only_from_failed(tmp_path):
    eng = make_engine(tmp_path, all_handlers(FakeHandler([])))
    rid = eng.start()
    with pytest.raises(EngineError):
        eng.retry(rid, "a", "pre")


def test_waiting_stops_then_confirm_manual_continues(tmp_path):
    log = []
    h = FakeHandler(log, results={("c", "post"): [StepResult("waiting", "SCC4 elle")]})
    eng = make_engine(tmp_path, all_handlers(h))
    rid = eng.start()
    eng.advance(rid)
    eng.confirm_restore(rid)
    assert eng.advance(rid) == "POST"
    assert eng.store.steps(rid, "post")[1].status == "waiting"
    with pytest.raises(EngineError):
        eng.confirm_manual(rid, "a", "post")   # waiting değil
    eng.confirm_manual(rid, "c", "post", note="yapıldı")
    row = eng.store.steps(rid, "post")[1]
    assert (row.status, row.message) == ("ok", "yapıldı")
    assert eng.advance(rid) == "DONE"
    assert log == ORDER


def test_running_step_becomes_failed_interrupted_and_not_rerun(tmp_path):
    log = []
    eng = make_engine(tmp_path, all_handlers(FakeHandler(log)))
    rid = eng.start()
    eng.store.set_step(rid, "a", "pre", "running")
    assert eng.advance(rid) == "PRE"
    row = eng.store.steps(rid, "pre")[0]
    assert (row.status, row.message) == ("failed", "yarıda kesildi")
    assert log == []


def test_confirm_restore_in_pre_with_failed_raises(tmp_path):
    h = FakeHandler([], results={("a", "pre"): [StepResult("failed", "x")]})
    eng = make_engine(tmp_path, all_handlers(h))
    rid = eng.start()
    eng.advance(rid)
    with pytest.raises(EngineError):
        eng.confirm_restore(rid)
    assert eng.store.get_run(rid).state == "PRE"


def test_advance_in_wait_restore_calls_no_handler(tmp_path):
    log = []
    eng = make_engine(tmp_path, all_handlers(FakeHandler(log)))
    rid = eng.start()
    eng.advance(rid)
    log.clear()
    assert eng.advance(rid) == "WAIT_RESTORE"
    assert log == []


def test_writes_with_wrong_sid_fails_without_calling_handler(tmp_path):
    # F4: SID advance başında doğrulanır; uyuşmazlıkta hiçbir adım çalışmaz ve durumu değişmez.
    log = []
    h = FakeHandler(log, writes=True)
    runner = sid_runner("C4P")
    eng = make_engine(tmp_path, all_handlers(h), runner=runner)
    rid = eng.start()
    with pytest.raises(EngineError, match="C4P"):
        eng.advance(rid)
    assert all(s == "pending" for _, _, s in statuses(eng, rid))
    assert log == []
    assert len(runner.calls) == 1


def test_writes_with_right_sid_runs_handler(tmp_path):
    log = []
    runner = sid_runner("C4Q")
    eng = make_engine(tmp_path, all_handlers(FakeHandler(log, writes=True)), runner=runner)
    rid = eng.start()
    assert eng.advance(rid) == "WAIT_RESTORE"
    assert log == [("a", "pre"), ("b", "pre")]
    # F4: advance başında bir kez + yazan her adımdan önce bir kez
    assert len(runner.calls) == 3


def test_handler_exception_marks_failed(tmp_path):
    eng = make_engine(tmp_path, all_handlers(FakeHandler([], error=RuntimeError("patladı"))))
    rid = eng.start()
    assert eng.advance(rid) == "PRE"
    row = eng.store.steps(rid, "pre")[0]
    assert (row.status, row.message) == ("failed", "patladı")


def test_skip_requires_reason_and_allowed_status(tmp_path):
    log = []
    eng = make_engine(tmp_path, all_handlers(FakeHandler(log)))
    rid = eng.start()
    with pytest.raises(EngineError):
        eng.skip(rid, "a", "pre", "")
    with pytest.raises(EngineError):
        eng.skip(rid, "a", "pre", "   ")
    eng.skip(rid, "a", "pre", "gerek yok")
    row = eng.store.steps(rid, "pre")[0]
    assert (row.status, row.message) == ("skipped", "gerek yok")
    assert eng.advance(rid) == "WAIT_RESTORE"
    assert log == [("b", "pre")]
    with pytest.raises(EngineError):
        eng.skip(rid, "b", "pre", "ok olmuş adım")


def test_plan_does_not_call_runner(tmp_path):
    runner = sid_runner()
    eng = make_engine(tmp_path, all_handlers(FakeHandler([], writes=True)), runner=runner)
    plan = eng.plan()
    assert plan == [(s, p, [f"cmd {s} {p}"]) for s, p in ORDER]
    assert runner.calls == []
    assert eng.store.list_runs() == []
    assert not (tmp_path / "runs").exists()


def test_resume_with_new_engine_on_same_store(tmp_path):
    log = []
    store = Store(tmp_path / "s.db")
    h = FakeHandler(log, results={("a", "post"): [StepResult("failed", "x")]})
    eng1 = make_engine(tmp_path, all_handlers(h), store=store)
    rid = eng1.start()
    eng1.advance(rid)
    eng1.confirm_restore(rid)
    assert eng1.advance(rid) == "POST"

    eng2 = make_engine(tmp_path, all_handlers(FakeHandler(log)), store=Store(tmp_path / "s.db"))
    eng2.retry(rid, "a", "post")
    assert eng2.advance(rid) == "DONE"
    assert log == [("a", "pre"), ("b", "pre"), ("a", "post"), ("a", "post"),
                   ("c", "post"), ("b", "check")]


# --- F4: advance başında SID doğrulaması ---

@pytest.mark.parametrize("sid", ["C4P", "XYZ"])
def test_read_steps_do_not_run_on_wrong_sid(tmp_path, sid):
    log = []
    runner = sid_runner(sid)
    eng = make_engine(tmp_path, all_handlers(FakeHandler(log)), runner=runner)
    rid = eng.start()
    with pytest.raises(EngineError, match=sid):
        eng.advance(rid)
    assert log == []
    assert all(s == "pending" for _, _, s in statuses(eng, rid))
    assert eng.store.get_run(rid).state == "PRE"
    assert runner.calls == [("echo $SAPSYSTEMNAME", None)]


def test_runner_exception_during_sid_check_raises_engine_error(tmp_path):
    def boom(command, stdin):
        raise OSError("bağlantı reddedildi")
    log = []
    eng = make_engine(tmp_path, all_handlers(FakeHandler(log)), runner=FakeRunner(boom))
    rid = eng.start()
    with pytest.raises(EngineError, match="bağlantı reddedildi"):
        eng.advance(rid)
    assert log == []
    assert all(s == "pending" for _, _, s in statuses(eng, rid))


def test_sid_checked_once_per_advance_before_first_step(tmp_path):
    order = []
    runner = FakeRunner(lambda c, i: (order.append("sid"), CommandResult(0, "C4Q\n"))[1])

    class Spy(FakeHandler):
        def run(self, ctx):
            order.append(ctx.step.id)
            return StepResult("ok")

    eng = make_engine(tmp_path, all_handlers(Spy([])), runner=runner)
    rid = eng.start()
    assert eng.advance(rid) == "WAIT_RESTORE"
    assert order == ["sid", "a", "b"]
    eng.confirm_restore(rid)
    order.clear()
    assert eng.advance(rid) == "DONE"        # POST -> CHECK aynı advance'te
    assert order == ["sid", "a", "c", "b"]


def test_no_sid_check_when_nothing_to_run(tmp_path):
    h = FakeHandler([], results={("a", "pre"): [StepResult("failed", "x")]})
    runner = sid_runner()
    eng = make_engine(tmp_path, all_handlers(h), runner=runner)
    rid = eng.start()
    assert eng.advance(rid) == "PRE"
    n = len(runner.calls)
    assert eng.advance(rid) == "PRE"         # başarısız adımda duruyor: çalışacak adım yok
    assert len(runner.calls) == n
    eng.skip(rid, "a", "pre", "gerek yok")
    eng.advance(rid)
    assert eng.store.get_run(rid).state == "WAIT_RESTORE"
    n = len(runner.calls)
    assert eng.advance(rid) == "WAIT_RESTORE"
    assert len(runner.calls) == n


def test_no_sid_check_when_done(tmp_path):
    runner = sid_runner()
    eng = make_engine(tmp_path, all_handlers(FakeHandler([])), runner=runner)
    rid = eng.start()
    eng.advance(rid)
    eng.confirm_restore(rid)
    assert eng.advance(rid) == "DONE"
    n = len(runner.calls)
    assert eng.advance(rid) == "DONE"
    assert len(runner.calls) == n


# --- F1: çalıştırma başına kilit ---

LOCKED = "başka bir işlem bu çalıştırmada çalışıyor"


def test_second_engine_cannot_touch_run_while_advance_runs(tmp_path):
    store = Store(tmp_path / "s.db")
    seen = {}
    holder = {}

    class Probe(FakeHandler):
        def run(self, ctx):
            other = holder["eng2"]
            rid = ctx.run_id
            for name, call in [
                ("advance", lambda: other.advance(rid)),
                ("retry", lambda: other.retry(rid, "a", "pre")),
                ("skip", lambda: other.skip(rid, "a", "pre", "neden")),
                ("confirm_manual", lambda: other.confirm_manual(rid, "a", "pre")),
                ("confirm_restore", lambda: other.confirm_restore(rid)),
            ]:
                with pytest.raises(EngineError, match=LOCKED):
                    call()
                seen[name] = other.store.steps(rid, "pre")[0].status
            return StepResult("ok")

    log = []
    eng1 = make_engine(tmp_path, {"snapshot": Probe(log), "check": FakeHandler(log),
                                  "manual": FakeHandler(log)}, store=store)
    holder["eng2"] = make_engine(tmp_path, all_handlers(FakeHandler(log)),
                                 store=Store(tmp_path / "s.db"))
    rid = eng1.start()
    assert eng1.advance(rid) == "WAIT_RESTORE"
    # İkinci motor çalışan adımı "yarıda kesildi" yapmadı
    assert seen == {k: "running" for k in
                    ("advance", "retry", "skip", "confirm_manual", "confirm_restore")}
    assert [r.status for r in store.steps(rid, "pre")] == ["ok", "ok"]
    assert (tmp_path / "runs" / str(rid) / ".lock").exists()
    # Kilit bırakıldı: ikinci motor artık çalışabilir
    holder["eng2"].confirm_restore(rid)
    assert holder["eng2"].advance(rid) == "DONE"


def test_lock_released_after_advance_raises(tmp_path):
    store = Store(tmp_path / "s.db")
    eng1 = make_engine(tmp_path, all_handlers(FakeHandler([])), runner=sid_runner("C4P"),
                       store=store)
    rid = eng1.start()
    with pytest.raises(EngineError):
        eng1.advance(rid)
    eng2 = make_engine(tmp_path, all_handlers(FakeHandler([])), store=Store(tmp_path / "s.db"))
    assert eng2.advance(rid) == "WAIT_RESTORE"


def test_lock_is_per_run(tmp_path):
    store = Store(tmp_path / "s.db")
    holder = {}

    class Probe(FakeHandler):
        def run(self, ctx):
            if ctx.run_id == holder["r1"]:
                assert holder["eng2"].advance(holder["r2"]) == "WAIT_RESTORE"
            return StepResult("ok")

    eng1 = make_engine(tmp_path, all_handlers(Probe([])), store=store)
    holder["eng2"] = make_engine(tmp_path, all_handlers(FakeHandler([])),
                                 store=Store(tmp_path / "s.db"))
    holder["r1"] = eng1.start()
    holder["r2"] = eng1.start()
    assert eng1.advance(holder["r1"]) == "WAIT_RESTORE"


# --- enabled: kapalı adımlar çalıştırmaya girmez ---

DISABLED_CATALOG = [
    CATALOG[0],
    StepDef(id="k", title="k", type="manual", phases=("pre", "post"), params={}, enabled=False),
    *CATALOG[1:],
]


def test_disabled_step_gets_no_rows(tmp_path):
    eng = make_engine(tmp_path, all_handlers(FakeHandler([])), catalog=DISABLED_CATALOG)
    rid = eng.start()
    assert [(r.step_id, r.phase) for r in eng.store.steps(rid)] == ORDER


def test_disabled_step_not_in_plan(tmp_path):
    eng = make_engine(tmp_path, all_handlers(FakeHandler([])), catalog=DISABLED_CATALOG)
    assert [(s, p) for s, p, _ in eng.plan()] == ORDER


def test_disabled_step_never_runs(tmp_path):
    log = []
    eng = make_engine(tmp_path, all_handlers(FakeHandler(log)), catalog=DISABLED_CATALOG)
    rid = eng.start()
    eng.advance(rid)
    assert all(step_id != "k" for step_id, _ in log)
