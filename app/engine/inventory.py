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


def check_system_data(data: dict) -> tuple[System | None, dict[str, str]]:
    """Envanter kurallarının tek kaynağı: (System, {}) ya da (None, alan → ilk hata metni).

    Hatalar kural sırasıyla eklenir; `load_system` ilkini yükseltir.
    """
    errors: dict[str, str] = {}
    values: dict = {}
    for f in fields(System):
        if f.name not in data or data[f.name] is None:
            errors[f.name] = f"Envanterde eksik alan: {f.name}"
            continue
        raw = data[f.name]
        if f.name in _TUPLE_FIELDS:
            if not isinstance(raw, list) or not all(isinstance(x, str) for x in raw):
                errors[f.name] = f"'{f.name}' metin listesi olmalı"
                continue
            values[f.name] = tuple(raw)
        else:
            if not isinstance(raw, str):
                errors[f.name] = (
                    f"'{f.name}' metin olmalı (sayıysa tırnak içinde yazın, ör. \"00\")")
                continue
            values[f.name] = raw

    def add(name: str, message: str) -> None:
        errors.setdefault(name, message)

    for name, pattern in FIELD_RES.items():
        value = values.get(name)
        if value is not None and not pattern.fullmatch(value):
            add(name, f"Geçersiz {name}: {value!r} (izin verilen biçim: {pattern.pattern})")
    if "ssh_key" in values and not values["ssh_key"].strip():
        add("ssh_key", "ssh_key boş olamaz")
    if "work_dir" in values and "work_dir" not in errors:
        work_dir = posixpath.normpath(values["work_dir"])
        if any(work_dir == d or work_dir.startswith(d + "/") for d in _VOLATILE_DIRS):
            add("work_dir",
                f"work_dir {values['work_dir']!r} geçici bir dizinde: export dosyası restore "
                "boyunca tek kopyadır; yeniden başlatmada silinmeyen bir dizin verin "
                "(ör. /usr/sap/<SID>/refresh)")
    sid = values.get("sid")
    if sid is not None and not SID_RE.fullmatch(sid):
        add("sid", f"Geçersiz sid: {sid!r} (3 karakter, büyük harf ile başlar)")
    if "sid" not in errors and sid in values.get("forbidden_sids", ()):
        add("sid", f"sid {sid} yasak SID listesinde")
    if errors:
        return None, errors
    return System(**values), {}


def validate_system_data(data: dict) -> System:
    system, errors = check_system_data(data)
    if errors:
        raise InventoryError(next(iter(errors.values())))
    return system


def load_system(path: Path) -> System:
    try:
        data = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise InventoryError(f"Envanter dosyası okunamadı: {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise InventoryError(f"Envanter dosyası bir eşleme (mapping) olmalı: {path}")
    return validate_system_data(data)
