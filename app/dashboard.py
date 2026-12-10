"""Dashboard verisi: yalnızca okur, şemaya dokunmaz.

Kaynaklar: Store.list_runs / step_summary / open_run_steps (çalıştırma sayısından bağımsız,
sabit sayıda toplu sorgu), birleşik katalog, envanter, işlem kaydının son satırları, RFC SDK
durumu. Katalogda artık olmayan adımların geçmiş kayıtları sayılara girer, kart üretmez.
"""

from dataclasses import dataclass
from math import floor

from app.catalog_local import enable_block
from app.engine.catalog import PHASES, CatalogError, StepDef
from app.engine.store import RUN_STATES, StepStats, Store
from app.service import Paths, list_sids, load_catalog_merged
from app.web.webdb import AuditRow, WebDb

AUDIT_ROWS = 8
SEGMENT_STEP = 5            # dağılım çubuğu: yüzde 5'lik basamaklar (CSS sınıfı w-<n>)
SEGMENT_STATUSES = ("ok", "failed", "skipped")
FINISHED = ("ok", "skipped")
ATTENTION = ("failed", "waiting", "running")


@dataclass(frozen=True)
class Counts:
    done: int       # tamamlanan refresh (DONE)
    total: int      # toplam çalıştırma
    open: int       # açık çalıştırma
    auto: int       # başarıyla biten, elle olmayan adım
    manual: int     # onaylanan elle adım
    failed: int     # şu an başarısız adım (yeniden denenen satır pending olur)
    systems: int    # tanımlı sistem


@dataclass(frozen=True)
class Segment:
    status: str
    count: int
    width: int      # yüzde, SEGMENT_STEP'in katı


@dataclass(frozen=True)
class StepCard:
    step: StepDef
    phase: str
    source: str
    stats: StepStats | None
    segments: list[Segment]
    avg: str
    block: str | None = None   # kapalı adım arayüzden açılamıyorsa nedeni


@dataclass(frozen=True)
class PhaseGroup:
    """Dashboard'da açılır-kapanır bir faz: kartlar ve kapalıyken de görünen özet."""
    phase: str
    cards: list[StepCard]
    total: int
    on: int
    off: int
    failed: int          # şu an başarısız adım satırı
    acik_gelsin: bool    # şu an başarısız ya da bekleyen (waiting/running) adım varsa açık gelir


def segments(counts: dict[str, int]) -> list[Segment]:
    """Sıfır olmayan sayılar için genişlikler: toplam 100, her biri en az bir basamak (en büyük
    kalan yöntemi)."""
    items = [(s, counts.get(s, 0)) for s in SEGMENT_STATUSES if counts.get(s, 0) > 0]
    total = sum(c for _, c in items)
    if not total:
        return []
    units = 100 // SEGMENT_STEP
    exact = [c * units / total for _, c in items]
    base = [max(1, floor(e)) for e in exact]
    order = sorted(range(len(items)), key=lambda i: (-(exact[i] - floor(exact[i])), i))
    diff = units - sum(base)
    for i in order:
        if diff <= 0:
            break
        base[i] += 1
        diff -= 1
    while diff < 0:   # en az bir basamak kuralı toplamı aştıysa en büyükten düş
        i = max(range(len(base)), key=lambda k: base[k])
        base[i] -= 1
        diff += 1
    return [Segment(s, c, b * SEGMENT_STEP) for (s, c), b in zip(items, base)]


def duration(seconds: float | None) -> str:
    if seconds is None:
        return ""
    if seconds < 1:
        return "1 sn altında"
    s = round(seconds)
    h, rest = divmod(s, 3600)
    m, sec = divmod(rest, 60)
    if h:
        return f"{h} sa" + (f" {m} dk" if m else "")
    if m:
        return f"{m} dk" + (f" {sec} sn" if sec else "")
    return f"{sec} sn"


def _catalog(paths: Paths) -> tuple[list[StepDef], dict[str, str], str | None]:
    try:
        merged = load_catalog_merged(paths)
    except CatalogError as exc:
        return [], {}, str(exc)
    return merged.steps, merged.sources, None


def collect(paths: Paths, store: Store, webdb: WebDb, sdk) -> dict:
    runs = store.list_runs()                     # yeniden eskiye
    summary = store.step_summary()
    open_rows = store.open_run_steps()
    steps, sources, catalog_error = _catalog(paths)
    by_id = {s.id: s for s in steps}
    titles = {s.id: s.title for s in steps}
    sids = list_sids(paths)
    audit: list[AuditRow] = webdb.audit_rows(limit=AUDIT_ROWS)

    auto = manual = failed = 0
    for st in summary.values():
        step = by_id.get(st.step_id)
        if step is not None and step.type == "manual":
            manual += st.ok
        else:
            auto += st.ok
        failed += st.failed
    done = sum(1 for r in runs if r.state == "DONE")
    counts = Counts(done=done, total=len(runs), open=len(runs) - done, auto=auto,
                    manual=manual, failed=failed, systems=len(sids))

    rows_by_run: dict[int, list] = {}
    for row in open_rows:
        rows_by_run.setdefault(row.run_id, []).append(row)
    open_runs = []
    for run in runs:
        if run.state == "DONE":
            continue
        rows = rows_by_run.get(run.id, [])
        attention = [{"step_id": r.step_id, "phase": r.phase, "status": r.status,
                      "title": titles.get(r.step_id, r.step_id)}
                     for r in rows if r.status in ATTENTION]
        open_runs.append({
            "run": run, "total": len(rows),
            "finished": sum(1 for r in rows if r.status in FINISHED),
            "state_index": RUN_STATES.index(run.state) if run.state in RUN_STATES else 0,
            "attention": attention})

    phases = []
    for ph in PHASES:
        cards = []
        for step in steps:
            if ph not in step.phases:
                continue
            st = summary.get((step.id, ph))
            cards.append(StepCard(
                step=step, phase=ph, source=sources.get(step.id, "release"), stats=st,
                segments=segments({"ok": st.ok, "failed": st.failed, "skipped": st.skipped})
                if st else [],
                # Elle adımda süre insanın bekleme süresidir: gösterilmez.
                avg=duration(st.avg_seconds) if st and step.type != "manual" else "",
                block=None if step.enabled
                else enable_block(step, sources.get(step.id, "release"))))
        stats = [c.stats for c in cards if c.stats]
        failed = sum(st.failed for st in stats)
        pending = sum(st.waiting + st.running for st in stats)
        phases.append(PhaseGroup(
            phase=ph, cards=cards, total=len(cards),
            on=sum(1 for c in cards if c.step.enabled),
            off=sum(1 for c in cards if not c.step.enabled),
            failed=failed, acik_gelsin=bool(failed or pending)))

    latest: dict[str, object] = {}
    for run in runs:
        latest.setdefault(run.sid, run)
    systems = [{"sid": sid, "run": latest.get(sid)} for sid in sids]

    return {
        "counts": counts, "open_runs": open_runs, "phases": phases, "systems": systems,
        "audit": audit, "sdk": sdk,
        "catalog": {"on": sum(1 for s in steps if s.enabled),
                    "off": sum(1 for s in steps if not s.enabled),
                    "local": sum(1 for s in steps if sources.get(s.id) == "local"),
                    "error": catalog_error},
    }
