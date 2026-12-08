"""Snapshot adımı: tabloları hdbsql ile okur, maskeleyip diske yazar, öncesi/sonrası farkını çıkarır."""

import json
from pathlib import Path

from app.engine.handler import Ctx, StepResult
from app.steps.diff import diff_tables, mask_rows
from app.steps.hdbsql import build_query_command, parse_rows

STDERR_LIMIT = 500


class _StepFailed(Exception):
    pass


def _tables(ctx: Ctx) -> list[dict]:
    out = []
    for t in ctx.step.params.get("tables", []):
        if isinstance(t, str):
            t = {"name": t}
        out.append({
            "name": t["name"],
            "keys": list(t.get("keys") or []),
            "mask": list(t.get("mask") or []),
            "where": t.get("where"),
        })
    return out


def _file_name(table: str) -> str:
    return table.replace("/", "_") + ".json"


def _command(ctx: Ctx, table: dict) -> str:
    return build_query_command(ctx.system.hdb_key, ctx.system.schema, table["name"], table["where"])


def _read_table(ctx: Ctx, table: dict) -> dict:
    """Tabloyu okur, kolonları doğrular, maskelenmiş {"columns", "rows"} döner."""
    name = table["name"]
    where = table["where"]
    if where is not None:
        if not isinstance(where, str) or ";" in where or "\n" in where or "\r" in where:
            raise _StepFailed(f"{name}: where koşulu geçersiz (';' ve satır sonu kullanılamaz)")
    result = ctx.runner.run(_command(ctx, table))
    if result.exit_code != 0:
        # stdout maskelenmemiş satır içerebilir: mesaja yalnızca stderr girer.
        detail = result.stderr.strip()[:STDERR_LIMIT]
        if not detail:
            detail = f"stderr boş; stdout {len(result.stdout.encode('utf-8'))} bayt"
        raise _StepFailed(f"{name}: hdbsql hatası (çıkış kodu {result.exit_code}): {detail}")
    try:
        columns, rows = parse_rows(result.stdout)
    except ValueError as exc:
        raise _StepFailed(f"{name}: {exc}") from exc
    for kind in ("keys", "mask"):
        unknown = [c for c in table[kind] if c not in columns]
        if unknown:
            raise _StepFailed(f"{name}: tabloda olmayan {kind} kolonu: {', '.join(unknown)}")
    return {"columns": columns, "rows": mask_rows(columns, rows, table["mask"])}


def _write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


class SnapshotHandler:
    writes = False

    def commands(self, ctx: Ctx) -> list[str]:
        return [_command(ctx, t) for t in _tables(ctx)]

    def run(self, ctx: Ctx) -> StepResult:
        phases = ctx.step.phases
        if ctx.phase not in phases[:2]:
            return StepResult("failed", f"snapshot adımı bu fazda çalışmaz: {ctx.phase}")
        try:
            if phases.index(ctx.phase) == 0:
                return self._before(ctx)
            return self._after(ctx)
        except _StepFailed as exc:
            return StepResult("failed", str(exc))

    def _base(self, ctx: Ctx) -> Path:
        return Path(ctx.run_dir) / "snapshot" / ctx.step.id

    def _before(self, ctx: Ctx) -> StepResult:
        tables = _tables(ctx)
        # Önce hepsi okunur ve doğrulanır; hata varsa hiçbir dosya yazılmaz.
        data = [(t, _read_table(ctx, t)) for t in tables]
        base = self._base(ctx)
        for t, snap in data:
            _write_json(base / "pre" / _file_name(t["name"]), snap)
        return StepResult("ok", "; ".join(f"{t['name']}: {len(s['rows'])} satır" for t, s in data))

    def _after(self, ctx: Ctx) -> StepResult:
        tables = _tables(ctx)
        base = self._base(ctx)
        pre: dict[str, dict] = {}
        for t in tables:
            path = base / "pre" / _file_name(t["name"])
            if not path.exists():
                raise _StepFailed(f"{t['name']}: ön hazırlık kaydı yok")
            pre[t["name"]] = json.loads(path.read_text(encoding="utf-8"))
        data = [(t, _read_table(ctx, t)) for t in tables]

        diffs = {}
        for t, snap in data:
            _write_json(base / "post" / _file_name(t["name"]), snap)
            diffs[t["name"]] = diff_tables(pre[t["name"]]["rows"], snap["rows"], t["keys"])
        _write_json(base / "diff.json", {
            name: {"added": d.added, "removed": d.removed, "changed": d.changed}
            for name, d in diffs.items()
        })
        message = "; ".join(
            f"{name}: {len(d.changed)} değişti, {len(d.removed)} eksik, {len(d.added)} yeni"
            for name, d in diffs.items()
        )
        has_diff = any(not d.is_empty for d in diffs.values())
        if ctx.step.params.get("expect_no_diff", False) and has_diff:
            return StepResult("failed", message)
        return StepResult("ok", message)
