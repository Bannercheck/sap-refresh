"""Sistem envanterinin elle girilmesi (web ve CLI): form değerleri, doğrulama, atomik kayıt.

Tek kaynak `inventory/<SID>.yaml`; doğrulama `check_system_data` ile `load_system` ile aynıdır.
`ssh_key` sorulmaz: araç `<data>/keys/<SID>_ed25519` olarak belirler.
"""

import os
import tempfile
from dataclasses import fields, replace
from pathlib import Path
from typing import Mapping

import yaml

from app.engine.inventory import SID_RE, System, check_system_data
from app.service import Paths, ServiceError, load_system_for, open_store

FORM_FIELDS = ("sid", "host", "instance_no", "schema", "client", "ssh_user", "hdb_key",
               "work_dir", "neighbors", "forbidden_sids")
LIST_FIELDS = ("neighbors", "forbidden_sids")
FIELD_LABELS = {
    "sid": "SID",
    "host": "Host",
    "instance_no": "Instance no",
    "schema": "Şema",
    "client": "Client",
    "ssh_user": "SSH kullanıcısı",
    "hdb_key": "hdbuserstore anahtar adı",
    "work_dir": "Çalışma dizini (work_dir)",
    "neighbors": "Komşu sistemler",
    "forbidden_sids": "Yasak SID'ler",
}
REQUIRED = "Bu alan zorunlu"
OPEN_RUN = ("{sid} için tamamlanmamış çalıştırma var (No {runs}); çalıştırma tamamlanana kadar "
            "yalnızca Komşu sistemler değiştirilebilir")
EDITABLE_WHILE_OPEN = ("neighbors",)


class SystemFormError(Exception):
    """Alan bazında hatalar: alan adı → mesaj."""

    def __init__(self, errors: dict[str, str]):
        super().__init__("; ".join(f"{k}: {v}" for k, v in errors.items()))
        self.errors = errors


def key_path(paths: Paths, sid: str) -> Path:
    return paths.keys / f"{sid}_ed25519"


def form_from_system(system: System) -> dict[str, str]:
    return {name: (", ".join(getattr(system, name)) if name in LIST_FIELDS
                   else getattr(system, name)) for name in FORM_FIELDS}


def clean_form(form: Mapping[str, object]) -> dict[str, str]:
    """Formdan yalnızca bilinen alanlar; metin değilse boş kabul edilir, baş/son boşluk atılır."""
    out = {}
    for name in FORM_FIELDS:
        value = form.get(name, "")
        out[name] = value.strip() if isinstance(value, str) else ""
    return out


def _build(paths: Paths, form: Mapping[str, object]) -> System:
    values = clean_form(form)
    data: dict = {}
    for name, value in values.items():
        if name in LIST_FIELDS:
            data[name] = [x.strip() for x in value.split(",") if x.strip()]
        else:
            data[name] = value or None
    sid = values["sid"]
    data["ssh_key"] = str(key_path(paths, sid)) if SID_RE.fullmatch(sid) else "-"
    system, errors = check_system_data(data)
    for name in FORM_FIELDS:
        if name not in LIST_FIELDS and not values[name]:
            errors[name] = REQUIRED
    if errors:
        raise SystemFormError(errors)
    return system


def _yaml(system: System) -> str:
    data = {f.name: (list(getattr(system, f.name)) if f.name in LIST_FIELDS
                     else getattr(system, f.name)) for f in fields(System)}
    return ("# sap-refresh tarafından yazıldı (Sistemler ekranı / system add).\n"
            + yaml.safe_dump(data, sort_keys=False, allow_unicode=True))


def _temp(paths: Paths, system: System) -> str:
    """Envanter dizininde 600 izinli geçici dosya; içerik yazılmış ve diske itilmiş."""
    inv = Path(paths.inventory)
    inv.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{system.sid}.", suffix=".tmp", dir=inv)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(_yaml(system))
            fh.flush()
            os.fsync(fh.fileno())
    except BaseException:
        os.unlink(tmp)
        raise
    return tmp


def _write_new(paths: Paths, system: System) -> None:
    """Var olan dosyayı ezmez: os.link hedef varsa FileExistsError verir (atomik)."""
    tmp = _temp(paths, system)
    try:
        os.link(tmp, Path(paths.inventory) / f"{system.sid}.yaml")
    except FileExistsError:
        raise SystemFormError({"sid": f"{system.sid} zaten var; düzenlemek için "
                                      "sistem sayfasını açın"}) from None
    finally:
        os.unlink(tmp)


def _replace(paths: Paths, system: System) -> None:
    tmp = _temp(paths, system)
    try:
        os.replace(tmp, Path(paths.inventory) / f"{system.sid}.yaml")
    except BaseException:
        os.unlink(tmp)
        raise


def open_runs(paths: Paths, sid: str) -> list[int]:
    """SID'in tamamlanmamış (DONE olmayan) çalıştırmaları; depo yoksa boş."""
    if not (Path(paths.data) / "state.db").exists():
        return []
    return sorted(r.id for r in open_store(paths).list_runs()
                  if r.sid == sid and r.state != "DONE")


def add_system(paths: Paths, form: Mapping[str, object]) -> System:
    system = _build(paths, form)
    if (Path(paths.inventory) / f"{system.sid}.yaml").exists():
        raise SystemFormError({"sid": f"{system.sid} zaten var; düzenlemek için sistem "
                                      "sayfasını açın"})
    _write_new(paths, system)
    return system


def update_system(paths: Paths, sid: str, form: Mapping[str, object]) -> tuple[System, list[str]]:
    """(yeni sistem, değişen alan adları). Sistem yoksa LookupError."""
    try:
        old = load_system_for(paths, sid)
    except ServiceError as exc:
        raise LookupError(str(exc)) from None
    system = _build(paths, form)
    runs = open_runs(paths, old.sid)
    if runs:
        # Açık çalıştırma: yalnızca komşular değişir; araç yolu (ssh_key) da olduğu gibi kalır.
        system = replace(system, ssh_key=old.ssh_key)
    changed = [f.name for f in fields(System) if getattr(old, f.name) != getattr(system, f.name)]
    if runs:
        message = OPEN_RUN.format(sid=old.sid, runs=", ".join(map(str, runs)))
        blocked = {name: message for name in changed if name not in EDITABLE_WHILE_OPEN}
        if blocked:
            raise SystemFormError(blocked)
    if system.sid != old.sid:
        _rename(paths, old.sid, system)
    else:
        _replace(paths, system)
    return system, changed


def _rename(paths: Paths, old_sid: str, system: System) -> None:
    """Önce anahtarlar taşınır, sonra yeni YAML yazılır ve eskisi silinir; herhangi bir adım
    başarısız olursa yapılanlar geri çevrilir (yarım durum kalmaz)."""
    moved: list[tuple[Path, Path]] = []
    written = False
    try:
        for src, dst in _key_moves(paths, old_sid, system.sid):
            os.rename(src, dst)
            moved.append((src, dst))
        _write_new(paths, system)
        written = True
        (Path(paths.inventory) / f"{old_sid}.yaml").unlink()
    except BaseException:
        if written:
            os.unlink(Path(paths.inventory) / f"{system.sid}.yaml")
        for src, dst in reversed(moved):
            os.rename(dst, src)
        raise


def _key_moves(paths: Paths, old: str, new: str) -> list[tuple[Path, Path]]:
    """SID yeniden adlandırılınca taşınacak anahtar dosyaları; hedef varsa hata (ezilmez)."""
    moves = []
    for suffix in ("", ".pub"):
        src = Path(str(key_path(paths, old)) + suffix)
        dst = Path(str(key_path(paths, new)) + suffix)
        if src.exists():
            if dst.exists():
                raise SystemFormError({"sid": f"{dst.name} zaten var; SID değiştirilmedi (anahtar "
                                              "dosyası ezilmez)"})
            moves.append((src, dst))
    return moves
