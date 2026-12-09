"""Çalıştırma motoru: adımları faz sırasıyla yürüten durum makinesi."""

import fcntl
import os
from contextlib import contextmanager
from pathlib import Path

from app.engine.catalog import PHASES, StepDef
from app.engine.guard import SidMismatch, verify_sid
from app.engine.handler import Ctx, Handler, StepResult
from app.engine.inventory import System
from app.engine.runner import Runner
from app.engine.store import Store


class EngineError(Exception):
    pass


_STATE_PHASE = {"PRE": "pre", "POST": "post", "CHECK": "check"}
_NEXT_STATE = {"PRE": "WAIT_RESTORE", "POST": "CHECK", "CHECK": "DONE"}
_RESULT_STATUSES = ("ok", "failed", "waiting")
_SKIPPABLE = ("failed", "waiting", "pending")
INTERRUPTED = "yarıda kesildi"
LOCKED = "başka bir işlem bu çalıştırmada çalışıyor"


class Engine:
    def __init__(self, store: Store, system: System, catalog: list[StepDef],
                 runner: Runner, data_dir: Path, handlers: dict[str, Handler]):
        self.store = store
        self.system = system
        self.catalog = catalog
        self.runner = runner
        self.data_dir = Path(data_dir)
        self.handlers = handlers
        self._by_id = {s.id: s for s in catalog}

    # --- yardımcılar ---

    def _ordered(self) -> list[tuple[StepDef, str]]:
        """Açık adımlar: tüm pre, sonra post, sonra check; faz içinde katalog sırası."""
        return [(s, ph) for ph in PHASES for s in self.catalog if s.enabled and ph in s.phases]

    def _handler(self, step: StepDef) -> Handler:
        try:
            return self.handlers[step.type]
        except KeyError:
            raise EngineError(f"{step.id}: '{step.type}' türü için işleyici yok") from None

    def _run_dir(self, run_id: int) -> Path:
        return self.data_dir / "runs" / str(run_id)

    def _ctx(self, run_id: int, step: StepDef, phase: str) -> Ctx:
        return Ctx(system=self.system, runner=self.runner, run_dir=self._run_dir(run_id),
                   run_id=run_id, phase=phase, step=step)

    @contextmanager
    def _lock(self, run_id: int):
        """Çalıştırma başına özel kilit; alınamazsa beklemeden EngineError."""
        run_dir = self._run_dir(run_id)
        run_dir.mkdir(parents=True, exist_ok=True)
        fd = os.open(run_dir / ".lock", os.O_RDWR | os.O_CREAT, 0o600)
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise EngineError(LOCKED) from None
            yield
        finally:
            os.close(fd)  # kilidi de bırakır

    def _verify_sid(self) -> None:
        try:
            verify_sid(self.system, self.runner)
        except SidMismatch as exc:
            raise EngineError(str(exc)) from exc
        except Exception as exc:  # bağlantı hatası vb.
            raise EngineError(f"SID doğrulanamadı: {exc}") from exc

    def _step_row(self, run_id: int, step_id: str, phase: str):
        for row in self.store.steps(run_id, phase):
            if row.step_id == step_id:
                return row
        raise EngineError(f"Adım bulunamadı: {step_id} ({phase})")

    def _execute(self, run_id: int, step_id: str, phase: str) -> StepResult:
        step = self._by_id.get(step_id)
        if step is None:
            raise EngineError(f"Adım katalogda yok: {step_id}")
        handler = self._handler(step)
        ctx = self._ctx(run_id, step, phase)
        self.store.set_step(run_id, step_id, phase, "running")
        try:
            if handler.writes:
                verify_sid(self.system, self.runner)
            result = handler.run(ctx)
            if result.status not in _RESULT_STATUSES:
                result = StepResult("failed", f"Geçersiz adım sonucu: {result.status!r}")
        except Exception as exc:  # motor çökmez; SidMismatch dahil
            result = StepResult("failed", str(exc))
        self.store.set_step(run_id, step_id, phase, result.status, result.message)
        return result

    # --- genel arayüz ---

    def start(self) -> int:
        ordered = self._ordered()
        for step, _ in ordered:
            self._handler(step)
        run_id = self.store.create_run(self.system.sid, [(s.id, ph) for s, ph in ordered])
        self._run_dir(run_id).mkdir(parents=True, exist_ok=True)
        return run_id

    def advance(self, run_id: int) -> str:
        with self._lock(run_id):
            # Kilit bizdeyse "running" kalan adımın süreci artık yok: yarıda kesilmiştir.
            for row in self.store.steps(run_id):
                if row.status == "running":
                    self.store.set_step(run_id, row.step_id, row.phase, "failed", INTERRUPTED)
            sid_verified = False
            while True:
                state = self.store.get_run(run_id).state
                phase = _STATE_PHASE.get(state)
                if phase is None:  # WAIT_RESTORE, DONE
                    return state
                for row in self.store.steps(run_id, phase):
                    if row.status in ("failed", "waiting"):
                        return state
                    if row.status == "pending":
                        if not sid_verified:  # ilk adımdan önce bir kez; okuyan adımlar dahil
                            self._verify_sid()
                            sid_verified = True
                        if self._execute(run_id, row.step_id, phase).status != "ok":
                            return state
                nxt = _NEXT_STATE[state]
                self.store.set_run_state(run_id, nxt)
                if nxt != "CHECK":
                    return nxt

    def confirm_restore(self, run_id: int) -> None:
        with self._lock(run_id):
            state = self.store.get_run(run_id).state
            if state != "WAIT_RESTORE":
                raise EngineError(f"Restore onayı yalnızca Restore bekleniyor durumunda verilir (şu an: {state})")
            self.store.set_run_state(run_id, "POST")

    def confirm_manual(self, run_id: int, step_id: str, phase: str, note: str = "") -> None:
        with self._lock(run_id):
            row = self._step_row(run_id, step_id, phase)
            if row.status != "waiting":
                raise EngineError(f"{step_id}: adım beklemede değil (durum: {row.status})")
            self.store.set_step(run_id, step_id, phase, "ok", note)

    def retry(self, run_id: int, step_id: str, phase: str) -> None:
        with self._lock(run_id):
            row = self._step_row(run_id, step_id, phase)
            if row.status != "failed":
                raise EngineError(f"{step_id}: yalnızca başarısız adım yeniden denenir (durum: {row.status})")
            self.store.set_step(run_id, step_id, phase, "pending")

    def skip(self, run_id: int, step_id: str, phase: str, reason: str) -> None:
        if not reason or not reason.strip():
            raise EngineError(f"{step_id}: atlama gerekçesi boş olamaz")
        with self._lock(run_id):
            row = self._step_row(run_id, step_id, phase)
            if row.status not in _SKIPPABLE:
                raise EngineError(f"{step_id}: bu durumdaki adım atlanamaz (durum: {row.status})")
            self.store.set_step(run_id, step_id, phase, "skipped", reason)

    def plan(self) -> list[tuple[str, str, list[str]]]:
        return [
            (step.id, phase, self._handler(step).commands(self._ctx(0, step, phase)))
            for step, phase in self._ordered()
        ]
