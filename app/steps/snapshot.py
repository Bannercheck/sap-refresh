"""Snapshot adımı: tabloları hdbsql ile okur, maskeleyip diske yazar, öncesi/sonrası farkını çıkarır.

Dosya düzeni ve öncesi/sonrası akışı capture adımıyla ortaktır (SnapshotHandler alt sınıfı)."""

import json
from pathlib import Path

from app.engine.handler import Ctx, StepResult
from app.steps.diff import diff_tables, mask_rows
from app.steps.hdbsql import build_query_command, parse_rows

STDERR_LIMIT = 500


class StepFailed(Exception):
    pass


def failure_detail(result) -> str:
    """Başarısız komutun mesaj ayrıntısı: yalnızca stderr (en çok STDERR_LIMIT karakter).
    stdout maskelenmemiş değer içerebilir; mesaja asla girmez, yalnızca bayt sayısı."""
    detail = result.stderr.strip()[:STDERR_LIMIT]
    if not detail:
        detail = f"stderr boş; stdout {len(result.stdout.encode('utf-8'))} bayt"
    return detail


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
            raise StepFailed(f"{name}: where koşulu geçersiz (';' ve satır sonu kullanılamaz)")
    result = ctx.runner.run(_command(ctx, table))
    if result.exit_code != 0:
        raise StepFailed(
            f"{name}: hdbsql hatası (çıkış kodu {result.exit_code}): {failure_detail(result)}")
    try:
        columns, rows = parse_rows(result.stdout)
    except ValueError as exc:
        raise StepFailed(f"{name}: {exc}") from exc
    for kind in ("keys", "mask"):
        unknown = [c for c in table[kind] if c not in columns]
        if unknown:
            raise StepFailed(f"{name}: tabloda olmayan {kind} kolonu: {', '.join(unknown)}")
    return {"columns": columns, "rows": mask_rows(columns, rows, table["mask"])}


def _write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


class SnapshotHandler:
    writes = False

    def commands(self, ctx: Ctx) -> list[str]:
        return [_command(ctx, t) for t in _tables(ctx)]

    # Alt sınıfların (capture) değiştirdiği iki nokta: kayıt adları ve okuma.
    def _names(self, ctx: Ctx) -> list[str]:
        return [t["name"] for t in _tables(ctx)]

    def _read(self, ctx: Ctx) -> list[tuple[str, list[str], dict]]:
        """(ad, anahtar kolonlar, {"columns", "rows"}) listesi; hata → StepFailed."""
        return [(t["name"], t["keys"], _read_table(ctx, t)) for t in _tables(ctx)]

    def run(self, ctx: Ctx) -> StepResult:
        phases = ctx.step.phases
        if ctx.phase not in phases[:2]:
            return StepResult("failed", f"{ctx.step.type} adımı bu fazda çalışmaz: {ctx.phase}")
        try:
            if phases.index(ctx.phase) == 0:
                return self._before(ctx)
            return self._after(ctx)
        except StepFailed as exc:
            return StepResult("failed", str(exc))

    def _base(self, ctx: Ctx) -> Path:
        return Path(ctx.run_dir) / "snapshot" / ctx.step.id

    def _before(self, ctx: Ctx) -> StepResult:
        # Önce hepsi okunur ve doğrulanır; hata varsa hiçbir dosya yazılmaz.
        data = self._read(ctx)
        base = self._base(ctx)
        for name, _, snap in data:
            _write_json(base / "pre" / _file_name(name), snap)
        return StepResult("ok", "; ".join(f"{name}: {len(s['rows'])} satır" for name, _, s in data))

    def _after(self, ctx: Ctx) -> StepResult:
        base = self._base(ctx)
        pre: dict[str, dict] = {}
        for name in self._names(ctx):
            path = base / "pre" / _file_name(name)
            if not path.exists():
                raise StepFailed(f"{name}: ön hazırlık kaydı yok")
            pre[name] = json.loads(path.read_text(encoding="utf-8"))
        data = self._read(ctx)

        diffs = {}
        for name, keys, snap in data:
            _write_json(base / "post" / _file_name(name), snap)
            diffs[name] = diff_tables(pre[name]["rows"], snap["rows"], keys)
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
