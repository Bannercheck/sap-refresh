"""Adım kataloğu: dizindeki *.yaml dosyalarından adım tanımlarını yükler ve doğrular."""

import re
from dataclasses import dataclass
from pathlib import Path

import yaml


class CatalogError(Exception):
    pass


PHASES = ("pre", "post", "check")
TYPES = ("snapshot", "export", "import", "manual", "check", "capture")
SHOWABLE_TYPES = ("snapshot", "capture")   # manual params.show yalnızca bunları gösterir

ID_RE = re.compile(r"^[a-z0-9_]+$")
NAME_RE = re.compile(r"^[A-Z0-9_/]+$")
FILE_NAME_RE = re.compile(r"^[a-z0-9_]+$")   # export/import dosya adı


@dataclass(frozen=True)
class StepDef:
    id: str
    title: str
    type: str
    phases: tuple[str, ...]
    params: dict
    enabled: bool = True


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


def _table_name(t) -> str:
    return t if isinstance(t, str) else t["name"]


def _nonempty_str(params: dict, key: str, step_id: str) -> None:
    value = params.get(key)
    if not isinstance(value, str) or not value.strip():
        raise CatalogError(f"{step_id}: params.{key} boş olmayan bir metin olmalı")


def _check_nonempty_tables(params: dict, step_id: str) -> None:
    tables = params.get("tables")
    if not isinstance(tables, list) or not tables:
        raise CatalogError(f"{step_id}: params.tables boş olmayan bir liste olmalı")


def _check_file_name(params: dict, step_id: str) -> None:
    name = params.get("name")
    if not isinstance(name, str) or not FILE_NAME_RE.fullmatch(name):
        raise CatalogError(f"{step_id}: params.name geçersiz {name!r} (izin verilen: a-z 0-9 _)")


def _check_before_after_phases(step_id: str, type_: str, phases: list) -> None:
    """snapshot ve capture: 1 ya da 2 farklı faz, sırada (öncesi, sonrası)."""
    order = [PHASES.index(ph) for ph in phases]
    if len(phases) > 2 or order != sorted(set(order)):
        raise CatalogError(
            f"{step_id}: {type_} phases 1 ya da 2 farklı fazdan oluşmalı ve "
            f"{', '.join(PHASES)} sırasında olmalı: {phases!r}"
        )


def _check_snapshot(step_id: str, phases: list, params: dict) -> None:
    _check_nonempty_tables(params, step_id)
    _check_before_after_phases(step_id, "snapshot", phases)
    seen: dict[str, str] = {}
    for t in params["tables"]:
        name = _table_name(t)
        file_name = name.replace("/", "_")
        if file_name in seen:
            raise CatalogError(
                f"{step_id}: {seen[file_name]} ve {name} aynı dosya adına düşüyor ({file_name})"
            )
        seen[file_name] = name


def _check_check(step_id: str, params: dict) -> None:
    _nonempty_str(params, "command", step_id)
    if "expect_exit" in params:
        value = params["expect_exit"]
        if not isinstance(value, int) or isinstance(value, bool):
            raise CatalogError(f"{step_id}: params.expect_exit tam sayı olmalı: {value!r}")
    if params.get("expect_regex") is not None:
        value = params["expect_regex"]
        if not isinstance(value, str):
            raise CatalogError(f"{step_id}: params.expect_regex metin olmalı: {value!r}")
        try:
            re.compile(value)
        except re.error as exc:
            raise CatalogError(f"{step_id}: params.expect_regex derlenemiyor: {exc}") from exc


def _check_type_params(step_id: str, type_: str, phases: list, params: dict) -> None:
    if type_ == "snapshot":
        _check_snapshot(step_id, phases, params)
    elif type_ == "export":
        _check_nonempty_tables(params, step_id)
        _check_file_name(params, step_id)
    elif type_ == "import":
        _check_file_name(params, step_id)
    elif type_ == "manual":
        _nonempty_str(params, "instructions", step_id)
    elif type_ == "check":
        _check_check(step_id, params)
    elif type_ == "capture":
        _nonempty_str(params, "command", step_id)
        _check_before_after_phases(step_id, "capture", phases)


def _check_imports(steps: list[StepDef]) -> None:
    """Her açık import adımından önceki bir fazda aynı adlı açık bir export adımı olmalı."""
    def first(step: StepDef) -> int:
        return min(PHASES.index(ph) for ph in step.phases)

    for imp in (s for s in steps if s.type == "import" and s.enabled):
        if not any(
            exp.type == "export" and exp.enabled and exp.params["name"] == imp.params["name"]
            and first(exp) < first(imp)
            for exp in steps
        ):
            raise CatalogError(
                f"{imp.id}: '{imp.params['name']}' adlı açık export adımı daha önceki bir fazda yok"
            )


def _check_show(steps: list[StepDef]) -> None:
    """manual params.show: katalogdaki snapshot ya da capture adımlarının id listesi."""
    by_id = {s.id: s for s in steps}
    for step in (s for s in steps if s.type == "manual" and "show" in s.params):
        show = step.params["show"]
        if not isinstance(show, list):
            raise CatalogError(f"{step.id}: params.show adım id listesi olmalı")
        for ref in show:
            target = by_id.get(ref) if isinstance(ref, str) else None
            if target is None:
                raise CatalogError(f"{step.id}: params.show katalogda olmayan adım: {ref!r}")
            if target.type not in SHOWABLE_TYPES:
                raise CatalogError(
                    f"{step.id}: params.show yalnızca {' ya da '.join(SHOWABLE_TYPES)} "
                    f"adımı gösterir: {ref} ({target.type})"
                )


def check_dependencies(steps: list[StepDef]) -> None:
    """Adımlar arası denetimler (import/export eşleşmesi, show); birleşik katalog için de."""
    _check_imports(steps)
    _check_show(steps)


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
    enabled = raw.get("enabled", True)
    if not isinstance(enabled, bool):
        raise CatalogError(f"{step_id}: enabled true ya da false olmalı: {enabled!r}")
    params = raw["params"]
    if params is None:
        params = {}
    if not isinstance(params, dict):
        raise CatalogError(f"{step_id}: params bir eşleme olmalı")
    if "tables" in params:
        _check_tables(params["tables"], step_id)
    _check_type_params(step_id, raw["type"], phases, params)
    return StepDef(
        id=step_id,
        title=str(raw["title"]),
        type=raw["type"],
        phases=tuple(phases),
        params=params,
        enabled=enabled,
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
    check_dependencies(steps)
    return steps
