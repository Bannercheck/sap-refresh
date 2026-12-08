"""Adım kataloğu: dizindeki *.yaml dosyalarından adım tanımlarını yükler ve doğrular."""

import re
from dataclasses import dataclass
from pathlib import Path

import yaml


class CatalogError(Exception):
    pass


PHASES = ("pre", "post", "check")
TYPES = ("snapshot", "export", "import", "manual", "check")

ID_RE = re.compile(r"^[a-z0-9_]+$")
NAME_RE = re.compile(r"^[A-Z0-9_/]+$")


@dataclass(frozen=True)
class StepDef:
    id: str
    title: str
    type: str
    phases: tuple[str, ...]
    params: dict


def _check_name(name, where: str) -> None:
    if not isinstance(name, str) or not NAME_RE.fullmatch(name):
        raise CatalogError(f"{where}: geçersiz ad {name!r} (izin verilen: A-Z 0-9 _ /)")


def _check_tables(tables, step_id: str) -> None:
    if not isinstance(tables, list):
        raise CatalogError(f"{step_id}: params.tables liste olmalı")
    for t in tables:
        if isinstance(t, str):
            _check_name(t, f"{step_id}: tablo")
        elif isinstance(t, dict):
            if "name" not in t:
                raise CatalogError(f"{step_id}: tablo tanımında 'name' eksik")
            _check_name(t["name"], f"{step_id}: tablo")
            for key in ("keys", "mask"):
                cols = t.get(key, [])
                if not isinstance(cols, list):
                    raise CatalogError(f"{step_id}: {t['name']}.{key} liste olmalı")
                for col in cols:
                    _check_name(col, f"{step_id}: {t['name']}.{key}")
        else:
            raise CatalogError(f"{step_id}: tablo metin ya da eşleme olmalı: {t!r}")


def _parse_step(raw, source: Path) -> StepDef:
    if not isinstance(raw, dict):
        raise CatalogError(f"{source.name}: adım bir eşleme olmalı: {raw!r}")
    for key in ("id", "title", "type", "phases", "params"):
        if key not in raw:
            raise CatalogError(f"{source.name}: adımda eksik alan: {key}")
    step_id = raw["id"]
    if not isinstance(step_id, str) or not ID_RE.fullmatch(step_id):
        raise CatalogError(f"{source.name}: geçersiz id {step_id!r} (izin verilen: a-z 0-9 _)")
    if raw["type"] not in TYPES:
        raise CatalogError(f"{step_id}: bilinmeyen type {raw['type']!r}")
    phases = raw["phases"]
    if not isinstance(phases, list) or not phases:
        raise CatalogError(f"{step_id}: phases boş olmayan bir liste olmalı")
    for ph in phases:
        if ph not in PHASES:
            raise CatalogError(f"{step_id}: bilinmeyen phase {ph!r}")
    params = raw["params"]
    if params is None:
        params = {}
    if not isinstance(params, dict):
        raise CatalogError(f"{step_id}: params bir eşleme olmalı")
    if "tables" in params:
        _check_tables(params["tables"], step_id)
    return StepDef(
        id=step_id,
        title=str(raw["title"]),
        type=raw["type"],
        phases=tuple(phases),
        params=params,
    )


def load_catalog(directory: Path) -> list[StepDef]:
    steps: list[StepDef] = []
    seen: set[str] = set()
    for path in sorted(Path(directory).glob("*.yaml")):
        try:
            data = yaml.safe_load(path.read_text(encoding="utf-8"))
        except (OSError, yaml.YAMLError) as exc:
            raise CatalogError(f"Katalog dosyası okunamadı: {path}: {exc}") from exc
        if not isinstance(data, dict) or not isinstance(data.get("steps"), list):
            raise CatalogError(f"{path.name}: en üstte 'steps' listesi olmalı")
        for raw in data["steps"]:
            step = _parse_step(raw, path)
            if step.id in seen:
                raise CatalogError(f"Yinelenen adım id: {step.id}")
            seen.add(step.id)
            steps.append(step)
    return steps
