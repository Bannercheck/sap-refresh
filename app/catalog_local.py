"""Yerel katalog katmanı: <data>/katalog_yerel.yaml (güncellemede ezilmez).

Sürümle gelen `steps/` kataloğunun üstüne uygulanır: kapatılan adımlar (`disabled`), sürümde
kapalı olup yerelde açılanlar (`enabled`; yalnızca ENABLEABLE türleri) ve elle eklenen tek
fazlı `manual` adımlar (`steps`). Bu modül saf işlevlerdir; dosya kilidi ve açık çalıştırma
denetimi `app.service.edit_local_catalog` içindedir. Birleştirme tek yerde: `merge`.
"""

import os
import re
import tempfile
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Mapping

import yaml

from app.engine.catalog import ID_RE, PHASES, CatalogError, StepDef, check_dependencies

LOCAL_FILE = "katalog_yerel.yaml"
ENABLEABLE = ("manual", "snapshot", "capture", "check")
LOCAL_PREFIX = "yerel_"
TITLE_MIN, TITLE_MAX = 3, 80
INSTRUCTIONS_MAX = 2000
SLUG_MAX = 40
TYPE_NAMES = {
    "snapshot": "Tablo görüntüsü",
    "export": "Dışa aktarma",
    "import": "İçe aktarma",
    "manual": "Elle yapılacak",
    "check": "Denetim",
    "capture": "Çıktı kaydı",
}
SOURCE_NAMES = {"release": "Sürüm", "local": "Yerel"}
# Kapatılınca uyarı verilen adımlar: adım → (ilgili adım, uyarı)
RELATED_WARNINGS = {
    "secstore_temizlik": ("rfc_import", "SECSTORE temizliği kapalıyken RFC import'u (rfc_import) "
                                        "kaynak sisteme ait SECSTORE kayıtlarıyla çalışır"),
}
NOT_ENABLEABLE = ("Sürümde kapalı gelen {type} adımı arayüzden açılamaz (doğrulanmamış "
                  "yazma adımı)")
_TR = str.maketrans("çğıöşüÇĞİÖŞÜâîû", "cgiosucgiosuaiu")


class CatalogEditError(Exception):
    """Açma/kapatma reddi (tek mesaj)."""


class CatalogFormError(Exception):
    """Yerel adım formu: alan adı → mesaj."""

    def __init__(self, errors: dict[str, str]):
        super().__init__("; ".join(f"{k}: {v}" for k, v in errors.items()))
        self.errors = errors


@dataclass(frozen=True)
class LocalStep:
    id: str
    title: str
    phase: str
    instructions: str
    after: str | None = None


@dataclass(frozen=True)
class LocalData:
    disabled: tuple[str, ...] = ()
    enabled: tuple[str, ...] = ()
    steps: tuple[LocalStep, ...] = ()


EMPTY = LocalData()


@dataclass(frozen=True)
class Stale:
    """Yerel dosyada olup uygulanmayan kayıt: kind disabled | enabled | step."""
    id: str
    kind: str
    reason: str


@dataclass
class Merged:
    steps: list[StepDef]
    sources: dict[str, str] = field(default_factory=dict)   # id → release | local
    stale: list[Stale] = field(default_factory=list)


# --- dosya ---

def _id_list(raw, key: str) -> tuple[str, ...]:
    value = raw.get(key) or []
    if not isinstance(value, list) or not all(isinstance(x, str) and ID_RE.fullmatch(x)
                                              for x in value):
        raise CatalogError(f"{LOCAL_FILE}: {key} adım id listesi olmalı")
    return tuple(dict.fromkeys(value))


def _local_step(raw) -> LocalStep:
    if not isinstance(raw, dict):
        raise CatalogError(f"{LOCAL_FILE}: yerel adım bir eşleme olmalı: {raw!r}")
    sid, after = raw.get("id"), raw.get("after")
    if not isinstance(sid, str) or not ID_RE.fullmatch(sid):
        raise CatalogError(f"{LOCAL_FILE}: geçersiz yerel adım id {sid!r}")
    if raw.get("phase") not in PHASES:
        raise CatalogError(f"{LOCAL_FILE}: {sid}: phase {', '.join(PHASES)} olmalı")
    for key in ("title", "instructions"):
        if not isinstance(raw.get(key), str) or not raw[key].strip():
            raise CatalogError(f"{LOCAL_FILE}: {sid}: {key} boş olmayan bir metin olmalı")
    if after is not None and not (isinstance(after, str) and ID_RE.fullmatch(after)):
        raise CatalogError(f"{LOCAL_FILE}: {sid}: after adım id ya da boş olmalı")
    return LocalStep(sid, raw["title"], raw["phase"], raw["instructions"], after)


def read_local(path: Path) -> LocalData:
    """Dosya yoksa EMPTY; okunamaz ya da biçimi bozuksa CatalogError."""
    path = Path(path)
    if not path.exists():
        return EMPTY
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise CatalogError(f"{LOCAL_FILE} okunamadı: {exc}") from exc
    if raw is None:
        return EMPTY
    if not isinstance(raw, dict):
        raise CatalogError(f"{LOCAL_FILE}: en üstte eşleme olmalı")
    steps = raw.get("steps") or []
    if not isinstance(steps, list):
        raise CatalogError(f"{LOCAL_FILE}: steps liste olmalı")
    parsed = tuple(_local_step(s) for s in steps)
    if len({s.id for s in parsed}) != len(parsed):
        raise CatalogError(f"{LOCAL_FILE}: yinelenen yerel adım id")
    return LocalData(_id_list(raw, "disabled"), _id_list(raw, "enabled"), parsed)


def _yaml(data: LocalData) -> str:
    raw = {"disabled": list(data.disabled), "enabled": list(data.enabled),
           "steps": [{"id": s.id, "title": s.title, "phase": s.phase,
                      "instructions": s.instructions, "after": s.after} for s in data.steps]}
    return ("# sap-refresh Katalog ekranı tarafından yazıldı; sürüm güncellemesinde korunur.\n"
            + yaml.safe_dump(raw, sort_keys=False, allow_unicode=True))


def write_local(path: Path, data: LocalData) -> None:
    """Atomik yazma: aynı dizinde 600 izinli geçici dosya, fsync, os.replace."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(_yaml(data))
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


# --- birleştirme ---

def _as_stepdef(s: LocalStep, enabled: bool) -> StepDef:
    return StepDef(id=s.id, title=s.title, type="manual", phases=(s.phase,),
                   params={"instructions": s.instructions}, enabled=enabled)


def merge(base: list[StepDef], local: LocalData) -> Merged:
    """Sürüm kataloğu + yerel katman. Bilinmeyen id'ler hata değil, `stale` olarak döner.
    Yerel adım `after` adımının hemen arkasına (aynı fazda, açıksa) yoksa fazın sonuna girer."""
    base_ids = {s.id for s in base}
    stale: list[Stale] = []
    disabled, enabled = set(local.disabled), set(local.enabled)
    locals_ = []
    for s in local.steps:
        if s.id in base_ids:
            stale.append(Stale(s.id, "step", "sürümdeki bir adımla aynı id; uygulanmadı"))
        else:
            locals_.append((_as_stepdef(s, s.id not in disabled), s.after))
    local_ids = {s.id for s, _ in locals_}
    by_base = {s.id: s for s in base}
    for sid in local.disabled:
        if sid not in base_ids and sid not in local_ids:
            stale.append(Stale(sid, "disabled", "artık yok"))
    for sid in local.enabled:
        if sid not in base_ids:
            stale.append(Stale(sid, "enabled", "artık yok"))
        elif by_base[sid].type not in ENABLEABLE and not by_base[sid].enabled:
            stale.append(Stale(sid, "enabled", NOT_ENABLEABLE.format(type=by_base[sid].type)))

    def effective(s: StepDef) -> bool:
        if s.id in disabled:
            return False
        if s.id in enabled and s.type in ENABLEABLE:
            return True
        return s.enabled

    steps = [s if effective(s) == s.enabled else replace(s, enabled=effective(s)) for s in base]
    every = {s.id: s for s in steps} | {s.id: s for s, _ in locals_}
    followers: dict[str, list[StepDef]] = {}
    tail: list[StepDef] = []
    for s, after in locals_:
        anchor = every.get(after) if after else None
        if anchor and anchor.id != s.id and anchor.enabled and s.phases[0] in anchor.phases:
            followers.setdefault(anchor.id, []).append(s)
        else:
            tail.append(s)
    out: list[StepDef] = []
    seen: set[str] = set()

    def emit(s: StepDef) -> None:
        if s.id in seen:
            return
        seen.add(s.id)
        out.append(s)
        for f in followers.get(s.id, []):
            emit(f)

    for s in steps + tail + [s for s, _ in locals_]:   # sonuncusu: döngüdekiler sona
        emit(s)
    sources = {s.id: "release" for s in base} | {s.id: "local" for s, _ in locals_}
    return Merged(out, sources, stale)


def merge_checked(base: list[StepDef], local: LocalData) -> Merged:
    """merge + import/export ve show bağımlılık denetimi (CatalogError)."""
    merged = merge(base, local)
    try:
        check_dependencies(merged.steps)
    except CatalogError as exc:
        raise CatalogError(f"{LOCAL_FILE} ile birleşik katalog geçersiz: {exc}") from exc
    return merged


# --- açma / kapatma ---

def enable_block(step: StepDef, source: str) -> str | None:
    """Kapalı adım arayüzden açılamıyorsa nedeni (sürümde kapalı export/import)."""
    if source == "release" and step.type not in ENABLEABLE:
        return NOT_ENABLEABLE.format(type=TYPE_NAMES.get(step.type, step.type))
    return None


def set_enabled(base: list[StepDef], local: LocalData, step_id: str,
                on: bool) -> tuple[LocalData, list[str]]:
    """(yeni yerel veri, uyarılar). Adım yoksa LookupError, kural ihlalinde CatalogEditError."""
    merged = merge(base, local)
    steps = {s.id: s for s in merged.steps}
    step = steps.get(step_id)
    if step is None or step_id in {x.id for x in merged.stale if x.kind == "step"}:
        raise LookupError(f"Adım katalogda yok: {step_id}")
    release = {s.id: s for s in base}.get(step_id)
    disabled = [x for x in local.disabled if x != step_id]
    enabled = [x for x in local.enabled if x != step_id]
    warnings: list[str] = []
    if on:
        if release is not None and not release.enabled:
            if release.type not in ENABLEABLE:
                raise CatalogEditError(f"{step_id}: " + enable_block(release, "release"))
            enabled.append(step_id)
        if step.type == "import":
            name = step.params["name"]
            if not any(s.type == "export" and s.enabled and s.params["name"] == name
                       for s in merged.steps):
                exports = [s.id for s in merged.steps
                           if s.type == "export" and s.params["name"] == name]
                raise CatalogEditError(
                    f"{step_id} açılamaz: aynı adlı ('{name}') export adımı kapalı "
                    f"({', '.join(exports) or 'yok'}); önce onu açın")
    else:
        if release is None or release.enabled:
            disabled.append(step_id)
        if step.type == "export":
            imports = [s.id for s in merged.steps if s.type == "import" and s.enabled
                       and s.params["name"] == step.params["name"]]
            if imports:
                raise CatalogEditError(
                    f"{step_id} kapatılamaz: {', '.join(imports)} açık ve bu export'un "
                    f"dosyasını ('{step.params['name']}') kullanıyor; önce onu kapatın")
        for s in merged.steps:
            if s.enabled and s.type == "manual" and step_id in s.params.get("show", []):
                warnings.append(f"{s.id} ({s.title}) bu adımın kayıtlarını gösteriyor; "
                                f"{step_id} kapalıyken orada kayıt görünmez")
        related = RELATED_WARNINGS.get(step_id)
        if related and steps.get(related[0]) and steps[related[0]].enabled:
            warnings.append(related[1])
    new = replace(local, disabled=tuple(disabled), enabled=tuple(enabled))
    try:
        merge_checked(base, new)
    except CatalogError as exc:
        raise CatalogEditError(str(exc)) from None
    return new, warnings


def clear_stale(base: list[StepDef], local: LocalData) -> LocalData:
    stale = merge(base, local).stale
    drop = {(x.kind, x.id) for x in stale}
    return LocalData(
        disabled=tuple(x for x in local.disabled if ("disabled", x) not in drop),
        enabled=tuple(x for x in local.enabled if ("enabled", x) not in drop),
        steps=tuple(s for s in local.steps if ("step", s.id) not in drop))


# --- yerel adım formu ---

FORM_FIELDS = ("title", "phase", "after", "instructions")
FIELD_LABELS = {"title": "Başlık", "phase": "Aşama", "after": "Şu adımdan sonra",
                "instructions": "Talimat"}


def clean_form(form: Mapping[str, object]) -> dict[str, str]:
    out = {}
    for name in FORM_FIELDS:
        value = form.get(name, "")
        out[name] = value.strip() if isinstance(value, str) else ""
    return out


def slug(title: str) -> str:
    text = title.translate(_TR).lower()
    text = re.sub(r"[^a-z0-9]+", "_", text).strip("_")
    return text[:SLUG_MAX].strip("_") or "adim"


def _validate(base: list[StepDef], local: LocalData, values: dict[str, str],
              self_id: str | None) -> dict[str, str]:
    errors: dict[str, str] = {}
    n = len(values["title"])
    if not TITLE_MIN <= n <= TITLE_MAX:
        errors["title"] = f"Başlık {TITLE_MIN}–{TITLE_MAX} karakter olmalı (şu an {n})"
    n = len(values["instructions"])
    if not 1 <= n <= INSTRUCTIONS_MAX:
        errors["instructions"] = f"Talimat 1–{INSTRUCTIONS_MAX} karakter olmalı (şu an {n})"
    phase = values["phase"]
    if phase not in PHASES:
        errors["phase"] = "Aşama seçin: Ön hazırlık, Post process ya da Kontrol"
    after = values["after"]
    if after and "phase" not in errors:
        anchors = {s.id for s in merge(base, local).steps
                   if s.enabled and phase in s.phases and s.id != self_id}
        chain, cur = set(), after
        locals_ = {s.id: s for s in local.steps}
        while cur in locals_ and cur not in chain:     # yerel zincirde döngü olmasın
            chain.add(cur)
            cur = locals_[cur].after
        if after not in anchors:
            errors["after"] = "Seçilen adım bu aşamada açık bir adım değil"
        elif self_id is not None and self_id in chain | {cur}:
            errors["after"] = "Adım kendisinden sonra gelen bir adımın arkasına konamaz"
    return errors


def _new_id(base: list[StepDef], local: LocalData, title: str) -> str:
    taken = ({s.id for s in base} | {s.id for s in local.steps} | set(local.disabled)
             | set(local.enabled))
    stem = LOCAL_PREFIX + slug(title)
    candidate, n = stem, 1
    while candidate in taken:
        n += 1
        candidate = f"{stem}_{n}"
    return candidate


def add_step(base: list[StepDef], local: LocalData,
             form: Mapping[str, object]) -> tuple[LocalData, LocalStep]:
    values = clean_form(form)
    errors = _validate(base, local, values, None)
    if errors:
        raise CatalogFormError(errors)
    step = LocalStep(_new_id(base, local, values["title"]), values["title"], values["phase"],
                     values["instructions"], values["after"] or None)
    return replace(local, steps=local.steps + (step,)), step


def local_step(local: LocalData, step_id: str) -> LocalStep:
    for s in local.steps:
        if s.id == step_id:
            return s
    raise LookupError(f"Yerel adım yok: {step_id}")


def update_step(base: list[StepDef], local: LocalData, step_id: str,
                form: Mapping[str, object]) -> LocalData:
    local_step(local, step_id)
    values = clean_form(form)
    errors = _validate(base, local, values, step_id)
    if errors:
        raise CatalogFormError(errors)
    new = LocalStep(step_id, values["title"], values["phase"], values["instructions"],
                    values["after"] or None)
    return replace(local, steps=tuple(new if s.id == step_id else s for s in local.steps))


def delete_step(local: LocalData, step_id: str) -> LocalData:
    local_step(local, step_id)
    return LocalData(
        disabled=tuple(x for x in local.disabled if x != step_id),
        enabled=tuple(x for x in local.enabled if x != step_id),
        steps=tuple(replace(s, after=None) if s.after == step_id else s
                    for s in local.steps if s.id != step_id))
