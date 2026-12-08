"""Sistem envanteri: tek bir hedef sistemin YAML tanımını yükler ve doğrular."""

import re
from dataclasses import dataclass, fields
from pathlib import Path

import yaml

SID_RE = re.compile(r"^[A-Z][A-Z0-9]{2}$")


class InventoryError(Exception):
    pass


@dataclass(frozen=True)
class System:
    sid: str
    host: str
    instance_no: str
    schema: str
    client: str
    ssh_user: str
    ssh_key: str
    hdb_key: str
    work_dir: str
    neighbors: tuple[str, ...]
    forbidden_sids: tuple[str, ...]


_TUPLE_FIELDS = ("neighbors", "forbidden_sids")


def load_system(path: Path) -> System:
    try:
        data = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise InventoryError(f"Envanter dosyası okunamadı: {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise InventoryError(f"Envanter dosyası bir eşleme (mapping) olmalı: {path}")

    values: dict = {}
    for f in fields(System):
        if f.name not in data or data[f.name] is None:
            raise InventoryError(f"Envanterde eksik alan: {f.name}")
        raw = data[f.name]
        if f.name in _TUPLE_FIELDS:
            if not isinstance(raw, list) or not all(isinstance(x, str) for x in raw):
                raise InventoryError(f"'{f.name}' metin listesi olmalı")
            values[f.name] = tuple(raw)
        else:
            if not isinstance(raw, str):
                raise InventoryError(
                    f"'{f.name}' metin olmalı (sayıysa tırnak içinde yazın, ör. \"00\")"
                )
            values[f.name] = raw

    system = System(**values)
    if not SID_RE.fullmatch(system.sid):
        raise InventoryError(f"Geçersiz sid: {system.sid!r} (3 karakter, büyük harf ile başlar)")
    if system.sid in system.forbidden_sids:
        raise InventoryError(f"sid {system.sid} yasak SID listesinde")
    return system
