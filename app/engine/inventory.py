"""Sistem envanteri: tek bir hedef sistemin YAML tanımını yükler ve doğrular."""

import posixpath
import re
from dataclasses import dataclass, fields
from pathlib import Path

import yaml

SID_RE = re.compile(r"^[A-Z][A-Z0-9]{2}$")

# Uzak kabuğa ve R3trans kontrol dosyasına giden alanlar (tam eşleşme).
FIELD_RES = {
    "instance_no": re.compile(r"^[0-9]{2}$"),
    "client": re.compile(r"^[0-9]{3}$"),
    "hdb_key": re.compile(r"^[A-Za-z0-9_]+$"),
    "schema": re.compile(r"^[A-Z0-9_]+$"),
    "work_dir": re.compile(r"^/[A-Za-z0-9_./-]+$"),
    "host": re.compile(r"^[A-Za-z0-9.-]+$"),
    "ssh_user": re.compile(r"^[a-z0-9_]+$"),
}
_VOLATILE_DIRS = ("/tmp", "/var/tmp")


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
    for name, pattern in FIELD_RES.items():
        value = getattr(system, name)
        if not pattern.fullmatch(value):
            raise InventoryError(f"Geçersiz {name}: {value!r} (izin verilen biçim: {pattern.pattern})")
    if not system.ssh_key.strip():
        raise InventoryError("ssh_key boş olamaz")
    work_dir = posixpath.normpath(system.work_dir)
    if any(work_dir == d or work_dir.startswith(d + "/") for d in _VOLATILE_DIRS):
        raise InventoryError(
            f"work_dir {system.work_dir!r} geçici bir dizinde: export dosyası restore boyunca "
            "tek kopyadır; yeniden başlatmada silinmeyen bir dizin verin (ör. /usr/sap/<SID>/refresh)"
        )
    if not SID_RE.fullmatch(system.sid):
        raise InventoryError(f"Geçersiz sid: {system.sid!r} (3 karakter, büyük harf ile başlar)")
    if system.sid in system.forbidden_sids:
        raise InventoryError(f"sid {system.sid} yasak SID listesinde")
    return system
