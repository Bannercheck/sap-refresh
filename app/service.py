"""Ortak servis katmanı: CLI ve web arayüzünün paylaştığı yükleme ve okuma işlemleri."""

import fcntl
import functools
import json
import os
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from app import catalog_local
from app.engine.catalog import ID_RE, CatalogError, StepDef, load_catalog
from app.engine.engine import Engine
from app.engine.inventory import SID_RE, InventoryError, System, load_system
from app.engine.runner import CommandResult, Runner, SSHRunner
from app.engine.store import RunRow, Store
from app.steps import HANDLERS

STATE_NAMES = {
    "PRE": "Ön hazırlık",
    "WAIT_RESTORE": "Restore bekleniyor",
    "POST": "Post process",
    "CHECK": "Kontrol",
    "DONE": "Tamamlandı",
}

_DIFF_KEYS = ("added", "removed", "changed")


class ServiceError(Exception):
    pass


class CatalogLocked(ServiceError):
    """Tamamlanmamış çalıştırma varken katalog değiştirilemez."""

    def __init__(self, runs: list[RunRow]):
        self.runs = runs
        listed = ", ".join(f"{r.id} ({r.sid})" for r in runs)
        super().__init__(f"Tamamlanmamış çalıştırma var (No {listed}): tüm çalıştırmalar "
                         "tamamlanana kadar katalog değiştirilemez")


@dataclass(frozen=True)
class Paths:
    inventory: Path
    catalog: Path
    data: Path

    @property
    def keys(self) -> Path:
        """Aracın ürettiği SSH anahtarları: <data>/keys/<SID>_ed25519 (dizin 700)."""
        return Path(self.data).resolve() / "keys"

    @property
    def known_hosts(self) -> Path:
        """Aracın kendi known_hosts dosyası (yalnızca kullanıcının onayladığı parmak izleri)."""
        return Path(self.data).resolve() / "known_hosts"

    @property
    def local_catalog(self) -> Path:
        """Yerel katalog katmanı (Katalog ekranı); sürüm güncellemesinde korunur."""
        return Path(self.data).resolve() / catalog_local.LOCAL_FILE


class NoConnection:
    """Bağlantı gerektirmeyen işlemler için: çağrılırsa hata verir, hiçbir şey çalıştırmaz."""

    def run(self, command: str, *, stdin: str | None = None) -> CommandResult:
        raise ServiceError("Bu komut sisteme bağlanmaz; komut çalıştırılamaz")


def with_known_hosts(runner_factory, paths: Paths):
    """Varsayılan SSHRunner, aracın onaylanmış parmak izlerini (<data>/known_hosts) de kullanır;
    dosya yoksa davranış değişmez. Başka (ör. test) fabrikalar olduğu gibi döner."""
    if runner_factory is SSHRunner:
        return functools.partial(SSHRunner, known_hosts=paths.known_hosts)
    return runner_factory


def list_sids(paths: Paths) -> list[str]:
    """Envanterdeki geçerli SID adları (ORNEK gibi örnek dosyalar hariç), sıralı."""
    return sorted(p.stem for p in Path(paths.inventory).glob("*.yaml")
                  if SID_RE.fullmatch(p.stem))


def load_system_for(paths: Paths, sid: str) -> System:
    if not SID_RE.fullmatch(sid):
        raise ServiceError(f"Geçersiz SID: {sid!r}")
    path = Path(paths.inventory) / f"{sid}.yaml"
    if not path.exists():
        raise ServiceError(f"{sid} için envanter dosyası yok: {path}")
    try:
        system = load_system(path)
    except InventoryError as exc:
        raise ServiceError(str(exc)) from exc
    if system.sid != sid:
        raise ServiceError(f"{path} dosyasındaki sid {system.sid}, beklenen {sid}")
    return system


def load_catalog_merged(paths: Paths) -> catalog_local.Merged:
    """Birleşik katalog ve adım kaynakları (sürüm / yerel). Hata: CatalogError."""
    base = load_catalog(Path(paths.catalog))
    return catalog_local.merge_checked(base, catalog_local.read_local(paths.local_catalog))


def load_catalog_full(paths: Paths) -> list[StepDef]:
    """Birleşik katalog: sürüm kataloğu (`steps/`) + yerel katman. CLI ve web hep bunu kullanır;
    yerel dosya yoksa sürüm kataloğunun aynısıdır. Hata: CatalogError."""
    return load_catalog_merged(paths).steps


def load_catalog_safe(paths: Paths) -> tuple[list[StepDef], str | None]:
    """(katalog, None) ya da katalog yüklenemezse ([], hata metni)."""
    try:
        return load_catalog_full(paths), None
    except CatalogError as exc:
        return [], str(exc)


def open_store(paths: Paths) -> Store:
    data = Path(paths.data)
    data.mkdir(parents=True, exist_ok=True)
    return Store(data / "state.db")


def build_engine(paths: Paths, sid: str, runner: Runner | None = None) -> Engine:
    system = load_system_for(paths, sid)
    try:
        catalog = load_catalog_full(paths)
    except CatalogError as exc:
        raise ServiceError(str(exc)) from exc
    return Engine(open_store(paths), system, catalog,
                  runner if runner is not None else NoConnection(), Path(paths.data), HANDLERS)


def open_runs_all(paths: Paths) -> list[RunRow]:
    """Tüm sistemlerin tamamlanmamış (DONE olmayan) çalıştırmaları; depo yoksa boş."""
    if not (Path(paths.data) / "state.db").exists():
        return []
    return sorted((r for r in open_store(paths).list_runs() if r.state != "DONE"),
                  key=lambda r: r.id)


@contextmanager
def _catalog_file_lock(paths: Paths):
    data = Path(paths.data)
    data.mkdir(parents=True, exist_ok=True)
    fd = os.open(data / f".{catalog_local.LOCAL_FILE}.lock", os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def edit_local_catalog(paths: Paths, change):
    """Yerel katalogu değiştirir: change(sürüm kataloğu, yerel veri) → (yeni yerel veri, sonuç).
    Açık çalıştırma varsa CatalogLocked; sürüm kataloğu ya da yerel dosya bozuksa CatalogError.
    Dosya kilidi altında oku-değiştir-yaz (atomik, 600); sonucu döner."""
    with _catalog_file_lock(paths):
        runs = open_runs_all(paths)
        if runs:
            raise CatalogLocked(runs)
        base = load_catalog(Path(paths.catalog))
        new, result = change(base, catalog_local.read_local(paths.local_catalog))
        catalog_local.write_local(paths.local_catalog, new)
        return result


def _step_dir(paths: Paths, run_id: int, step_id: str) -> Path:
    if not isinstance(step_id, str) or not ID_RE.fullmatch(step_id):
        raise ServiceError(f"Geçersiz adım: {step_id!r} (izin verilen: a-z 0-9 _)")
    return Path(paths.data) / "runs" / str(int(run_id)) / "snapshot" / step_id


def _check_diff(data) -> None:
    if not isinstance(data, dict):
        raise ValueError("en üstte tablo eşlemesi olmalı")
    for table, d in data.items():
        if not isinstance(d, dict) or not all(isinstance(d.get(k), list) for k in _DIFF_KEYS):
            raise ValueError(f"{table}: added, removed, changed listeleri olmalı")
        for c in d["changed"]:
            if not (isinstance(c, dict) and "key" in c and isinstance(c.get("columns"), dict)
                    and all(isinstance(v, list) and len(v) == 2 for v in c["columns"].values())):
                raise ValueError(f"{table}: geçersiz değişen satır kaydı")


def read_diff(paths: Paths, run_id: int, step_id: str) -> dict | None:
    """Adımın diff.json kaydı; yoksa None, okunamaz ya da bozuksa ServiceError."""
    path = _step_dir(paths, run_id, step_id) / "diff.json"
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        _check_diff(data)
    except (OSError, ValueError) as exc:
        raise ServiceError(f"Fark kaydı okunamadı: {path}: {exc}") from exc
    return data


def read_pre(paths: Paths, run_id: int, step_id: str) -> dict[str, dict]:
    """Ön hazırlık kayıtları: tablo (dosya) adı → {"columns", "rows"}; kayıt yoksa {}."""
    out: dict[str, dict] = {}
    for path in sorted((_step_dir(paths, run_id, step_id) / "pre").glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if not (isinstance(data, dict) and isinstance(data.get("columns"), list)
                    and isinstance(data.get("rows"), list)):
                raise ValueError("columns ve rows listeleri olmalı")
        except (OSError, ValueError) as exc:
            raise ServiceError(f"Ön hazırlık kaydı okunamadı: {path}: {exc}") from exc
        out[path.stem] = data
    return out
