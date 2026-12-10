"""Çalıştırma durumu deposu (SQLite)."""
from __future__ import annotations

import sqlite3
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from app.dbschema import migrate, script

RUN_STATES = ("PRE", "WAIT_RESTORE", "POST", "CHECK", "DONE")
STEP_STATUSES = ("pending", "running", "ok", "failed", "waiting", "skipped")
_FINISHED = ("ok", "failed", "skipped", "waiting")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    sid TEXT NOT NULL,
    state TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS steps (
    run_id INTEGER NOT NULL REFERENCES runs(id),
    step_id TEXT NOT NULL,
    phase TEXT NOT NULL,
    seq INTEGER NOT NULL,
    status TEXT NOT NULL,
    message TEXT NOT NULL DEFAULT '',
    started_at TEXT,
    finished_at TEXT,
    PRIMARY KEY (run_id, step_id, phase)
);
"""

# Sürüm 1: ilk şema. Yeni geçişler listenin sonuna eklenir.
_MIGRATIONS = [script(_SCHEMA)]


@dataclass(frozen=True)
class RunRow:
    id: int
    sid: str
    state: str
    created_at: str


@dataclass(frozen=True)
class StepRow:
    run_id: int
    step_id: str
    phase: str
    seq: int
    status: str
    message: str
    started_at: str | None
    finished_at: str | None


@dataclass(frozen=True)
class StepStats:
    """Bir adımın (adım, faz) tüm çalıştırmalardaki özeti; bekleyen (pending) satırlar sayılmaz."""
    step_id: str
    phase: str
    runs: int
    ok: int
    failed: int
    skipped: int
    waiting: int
    running: int
    avg_seconds: float | None   # started_at ve finished_at olan başarılı (ok) satırların ortalaması
    last_status: str
    last_at: str | None
    last_run_id: int


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class Store:
    def __init__(self, path: Path):
        self.path = Path(path)
        with closing(sqlite3.connect(self.path)) as c:
            migrate(c, _MIGRATIONS, self.path.name)

    @contextmanager
    def _tx(self):
        with closing(sqlite3.connect(self.path)) as conn:
            with conn:
                yield conn

    def create_run(self, sid: str, steps: list[tuple[str, str]]) -> int:
        with self._tx() as c:
            cur = c.execute(
                "INSERT INTO runs (sid, state, created_at) VALUES (?, ?, ?)",
                (sid, "PRE", _now()),
            )
            run_id = cur.lastrowid
            c.executemany(
                "INSERT INTO steps (run_id, step_id, phase, seq, status)"
                " VALUES (?, ?, ?, ?, 'pending')",
                [(run_id, step_id, ph, i) for i, (step_id, ph) in enumerate(steps)],
            )
        return run_id

    def get_run(self, run_id: int) -> RunRow:
        with self._tx() as c:
            row = c.execute(
                "SELECT id, sid, state, created_at FROM runs WHERE id = ?", (run_id,)
            ).fetchone()
        if row is None:
            raise KeyError(run_id)
        return RunRow(*row)

    def list_runs(self) -> list[RunRow]:
        with self._tx() as c:
            rows = c.execute(
                "SELECT id, sid, state, created_at FROM runs ORDER BY id DESC"
            ).fetchall()
        return [RunRow(*r) for r in rows]

    def set_run_state(self, run_id: int, state: str) -> None:
        if state not in RUN_STATES:
            raise ValueError(f"Geçersiz çalıştırma durumu: {state}")
        with self._tx() as c:
            cur = c.execute("UPDATE runs SET state = ? WHERE id = ?", (state, run_id))
        if cur.rowcount == 0:
            raise KeyError(run_id)

    def steps(self, run_id: int, phase: str | None = None) -> list[StepRow]:
        sql = (
            "SELECT run_id, step_id, phase, seq, status, message, started_at,"
            " finished_at FROM steps WHERE run_id = ?"
        )
        args: tuple = (run_id,)
        if phase is not None:
            sql += " AND phase = ?"
            args += (phase,)
        with self._tx() as c:
            rows = c.execute(sql + " ORDER BY seq", args).fetchall()
        return [StepRow(*r) for r in rows]

    def set_step(
        self, run_id: int, step_id: str, phase: str, status: str, message: str = ""
    ) -> None:
        if status not in STEP_STATUSES:
            raise ValueError(f"Geçersiz adım durumu: {status}")
        sets = "status = ?, message = ?"
        args: list = [status, message]
        if status == "pending":
            sets += ", started_at = NULL, finished_at = NULL"
        elif status == "running":
            sets += ", started_at = ?, finished_at = NULL"
            args.append(_now())
        elif status in _FINISHED:
            sets += ", finished_at = ?"
            args.append(_now())
        with self._tx() as c:
            cur = c.execute(
                f"UPDATE steps SET {sets} WHERE run_id = ? AND step_id = ? AND phase = ?",
                (*args, run_id, step_id, phase),
            )
        if cur.rowcount == 0:
            raise KeyError((run_id, step_id, phase))

    # --- salt okunur özetler (Dashboard): çalıştırma sayısından bağımsız, sabit sayıda sorgu ---

    def step_summary(self) -> dict[tuple[str, str], StepStats]:
        """(adım, faz) → StepStats; tek bağlantıda iki toplu sorgu."""
        with self._tx() as c:
            totals = c.execute(
                "SELECT step_id, phase, COUNT(*), SUM(status = 'ok'), SUM(status = 'failed'),"
                " SUM(status = 'skipped'), SUM(status = 'waiting'), SUM(status = 'running'),"
                " AVG(CASE WHEN status = 'ok' AND started_at IS NOT NULL AND finished_at IS NOT NULL"
                "     THEN (julianday(finished_at) - julianday(started_at)) * 86400 END)"
                " FROM steps WHERE status != 'pending' GROUP BY step_id, phase").fetchall()
            last = c.execute(
                "SELECT s.step_id, s.phase, s.status, COALESCE(s.finished_at, s.started_at),"
                " s.run_id FROM steps s JOIN (SELECT step_id, phase, MAX(run_id) AS run_id"
                " FROM steps WHERE status != 'pending' GROUP BY step_id, phase) m"
                " ON s.step_id = m.step_id AND s.phase = m.phase AND s.run_id = m.run_id"
            ).fetchall()
        latest = {(r[0], r[1]): r[2:] for r in last}
        out = {}
        for step_id, phase, runs, ok, failed, skipped, waiting, running, avg in totals:
            status, at, run_id = latest[(step_id, phase)]
            out[(step_id, phase)] = StepStats(step_id, phase, runs, ok, failed, skipped, waiting,
                                              running, avg, status, at, run_id)
        return out

    def open_run_steps(self) -> list[StepRow]:
        """Tamamlanmamış (DONE olmayan) tüm çalıştırmaların adımları; tek sorgu."""
        with self._tx() as c:
            rows = c.execute(
                "SELECT run_id, step_id, phase, seq, status, message, started_at, finished_at"
                " FROM steps WHERE run_id IN (SELECT id FROM runs WHERE state != 'DONE')"
                " ORDER BY run_id, seq").fetchall()
        return [StepRow(*r) for r in rows]
