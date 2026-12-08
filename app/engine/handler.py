"""Adım işleyicisi sözleşmesi: motorun her adım türü için çağırdığı arayüz."""

from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from app.engine.catalog import StepDef
from app.engine.inventory import System
from app.engine.runner import Runner


@dataclass(frozen=True)
class Ctx:
    system: System
    runner: Runner
    run_dir: Path
    run_id: int
    phase: str
    step: StepDef


@dataclass(frozen=True)
class StepResult:
    status: str            # "ok" | "failed" | "waiting"
    message: str = ""


class Handler(Protocol):
    writes: bool

    def commands(self, ctx: Ctx) -> list[str]: ...   # dry-run için; hiçbir şey çalıştırmaz

    def run(self, ctx: Ctx) -> StepResult: ...
