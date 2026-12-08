"""Arka plan çalıştırma: `advance` her çalıştırma için en çok bir iş parçacığında yürür.

İş parçacığı hiçbir istisnayı dışarı sızdırmaz; sonucu kullanıcı adıyla işlem kaydına yazar
(`advance` + son durum ya da `advance_error` + mesaj).
"""

import threading
from typing import Callable

from app.engine.inventory import System
from app.engine.runner import Runner
from app.service import Paths, build_engine, load_system_for, open_store
from app.web.webdb import WebDb

_DETAIL_LIMIT = 500


class Worker:
    def __init__(self, paths: Paths, runner_factory: Callable[[System], Runner], db: WebDb):
        self.paths = paths
        self.runner_factory = runner_factory
        self.db = db
        self._threads: dict[int, threading.Thread] = {}
        self._lock = threading.Lock()

    def advance(self, run_id: int, user: str) -> bool:
        """İş parçacığını başlatır; bu çalıştırma için zaten çalışan varsa False."""
        with self._lock:
            current = self._threads.get(run_id)
            if current is not None and current.is_alive():
                return False
            thread = threading.Thread(target=self._advance, args=(run_id, user),
                                      name=f"advance-{run_id}", daemon=True)
            self._threads[run_id] = thread
            thread.start()
        return True

    def is_running(self, run_id: int) -> bool:
        with self._lock:
            thread = self._threads.get(run_id)
        return thread is not None and thread.is_alive()

    def wait(self, run_id: int, timeout: float = 10) -> None:
        with self._lock:
            thread = self._threads.get(run_id)
        if thread is not None:
            thread.join(timeout)

    def _advance(self, run_id: int, user: str) -> None:
        try:
            sid = open_store(self.paths).get_run(run_id).sid
            system = load_system_for(self.paths, sid)
            state = build_engine(self.paths, sid, self.runner_factory(system)).advance(run_id)
            self.db.audit(user, "advance", run_id, state)
        except Exception as exc:  # EngineError, ServiceError dahil: iş parçacığından çıkmaz
            detail = (str(exc) or type(exc).__name__)[:_DETAIL_LIMIT]
            try:
                self.db.audit(user, "advance_error", run_id, detail)
            except Exception:  # işlem kaydı da yazılamıyorsa yapılacak bir şey yok
                pass
