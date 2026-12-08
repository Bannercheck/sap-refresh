"""Komut satırı: refresh çalıştırmasını başlatır, ilerletir, onaylar ve durumunu gösterir."""

import argparse
import json
import sys
from pathlib import Path
from typing import Callable

from app.engine.catalog import ID_RE, CatalogError, StepDef, load_catalog
from app.engine.engine import Engine, EngineError
from app.engine.inventory import SID_RE, InventoryError, System, load_system
from app.engine.runner import CommandResult, Runner, SSHRunner
from app.engine.store import Store
from app.steps import HANDLERS

STATE_NAMES = {
    "PRE": "Ön hazırlık",
    "WAIT_RESTORE": "Restore bekleniyor",
    "POST": "Post process",
    "CHECK": "Kontrol",
    "DONE": "Tamamlandı",
}


class CliError(Exception):
    pass


class _NoConnection:
    """Bağlantı gerektirmeyen komutlar için: çağrılırsa hata verir, hiçbir şey çalıştırmaz."""

    def run(self, command: str, *, stdin: str | None = None) -> CommandResult:
        raise CliError("Bu komut sisteme bağlanmaz; komut çalıştırılamaz")


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m app.cli",
                                description="SAP refresh ABAP adımları")
    p.add_argument("--inventory", default="inventory", help="envanter dizini (<SID>.yaml)")
    p.add_argument("--catalog", default="steps", help="adım kataloğu dizini")
    p.add_argument("--data", default="data", help="durum ve kayıt dizini")
    sub = p.add_subparsers(dest="command", required=True)

    sub.add_parser("plan", help="çalıştırmadan komut dökümü").add_argument("--sid", required=True)
    sub.add_parser("start", help="yeni çalıştırma başlat").add_argument("--sid", required=True)
    for name, help_text in (("advance", "sıradaki adımları çalıştır"),
                            ("status", "durumu göster"),
                            ("confirm-restore", "restore tamamlandı onayı")):
        sub.add_parser(name, help=help_text).add_argument("run", type=int)

    def step_cmd(name: str, help_text: str) -> argparse.ArgumentParser:
        sp = sub.add_parser(name, help=help_text)
        sp.add_argument("run", type=int)
        sp.add_argument("step")
        sp.add_argument("phase")
        return sp

    step_cmd("done", "elle yapılan adımı onayla").add_argument("--note", default="")
    step_cmd("retry", "başarısız adımı yeniden dene")
    step_cmd("skip", "adımı gerekçeyle atla").add_argument("--reason", default="")

    d = sub.add_parser("diff", help="snapshot farkını göster")
    d.add_argument("run", type=int)
    d.add_argument("step")
    return p


def _load_system(inventory: Path, sid: str) -> System:
    if not SID_RE.fullmatch(sid):
        raise InventoryError(f"Geçersiz SID: {sid!r}")
    path = inventory / f"{sid}.yaml"
    if not path.exists():
        raise InventoryError(f"{sid} için envanter dosyası yok: {path}")
    system = load_system(path)
    if system.sid != sid:
        raise InventoryError(f"{path} dosyasındaki sid {system.sid}, beklenen {sid}")
    return system


def _status_lines(store: Store, catalog: list[StepDef], run_id: int) -> list[str]:
    run = store.get_run(run_id)
    titles = {s.id: s.title for s in catalog}
    lines = [f"Çalıştırma {run.id} ({run.sid}): {STATE_NAMES.get(run.state, run.state)}"]
    for row in store.steps(run_id):
        message = " | ".join(row.message.splitlines())
        lines.append(f"{row.phase:<6} {row.status:<8} {row.step_id:<20} "
                     f"{titles.get(row.step_id, '')}  {message}".rstrip())
    return lines


def _diff_lines(path: Path) -> list[str]:
    data = json.loads(path.read_text(encoding="utf-8"))
    lines = []
    for table, d in data.items():
        lines.append(f"{table}: {len(d['changed'])} değişen, {len(d['removed'])} eksik, "
                     f"{len(d['added'])} yeni")
        for c in d["changed"]:
            cols = ", ".join(f"{k}: {old!r} -> {new!r}" for k, (old, new) in c["columns"].items())
            lines.append(f"  değişen {c['key']}: {cols}")
        lines += [f"  eksik  {row}" for row in d["removed"]]
        lines += [f"  yeni   {row}" for row in d["added"]]
    return lines


def _run(args, runner_factory: Callable[[System], Runner]) -> int:
    inventory, catalog_dir, data = Path(args.inventory), Path(args.catalog), Path(args.data)

    # diff ve status katalog gerektirmez: bozuk bir katalog süren çalıştırmayı okunmaz yapmamalı.
    if args.command == "diff":
        if not ID_RE.fullmatch(args.step):
            raise CliError(f"Geçersiz adım: {args.step!r} (izin verilen: a-z 0-9 _)")
        path = data / "runs" / str(args.run) / "snapshot" / args.step / "diff.json"
        if not path.exists():
            print(f"Fark kaydı yok: {args.step} (çalıştırma {args.run}); "
                  f"adımın sonrası henüz çalışmamış olabilir", file=sys.stderr)
            return 2
        try:
            lines = _diff_lines(path)
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
            raise CliError(f"Fark kaydı okunamadı: {path}: {exc}") from exc
        print("\n".join(lines))
        return 0

    if args.command == "status":
        try:
            catalog = load_catalog(catalog_dir)
        except CatalogError as exc:
            print(f"Uyarı: katalog yüklenemedi, adım başlıkları gösterilmiyor: {exc}",
                  file=sys.stderr)
            catalog = []
    else:
        catalog = load_catalog(catalog_dir)

    if args.command == "plan":
        system = _load_system(inventory, args.sid)
        # plan depoya ve sisteme dokunmaz: store kullanılmaz, runner çağrılırsa hata verir.
        engine = Engine(None, system, catalog, _NoConnection(), data, HANDLERS)
        for step_id, phase, commands in engine.plan():
            if not commands:
                print(f"{phase:<6} {step_id:<20} (komut yok: elle yapılacak)")
            for command in commands:
                print(f"{phase:<6} {step_id:<20} {command}")
        for step in catalog:
            if not step.enabled:
                print(f"kapalı  {step.id}  {step.title}")
        return 0

    data.mkdir(parents=True, exist_ok=True)
    store = Store(data / "state.db")

    if args.command == "start":
        system = _load_system(inventory, args.sid)
        run_id = Engine(store, system, catalog, _NoConnection(), data, HANDLERS).start()
        print(f"Çalıştırma {run_id} başlatıldı ({system.sid}). "
              f"Sıradaki: python -m app.cli advance {run_id}")
        return 0

    try:
        run = store.get_run(args.run)
    except KeyError:
        raise CliError(f"Çalıştırma bulunamadı: {args.run}") from None

    if args.command == "status":
        print("\n".join(_status_lines(store, catalog, run.id)))
        return 0

    system = _load_system(inventory, run.sid)
    runner = runner_factory(system) if args.command == "advance" else _NoConnection()
    engine = Engine(store, system, catalog, runner, data, HANDLERS)

    if args.command == "advance":
        engine.advance(run.id)
        print("\n".join(_status_lines(store, catalog, run.id)))
    elif args.command == "confirm-restore":
        engine.confirm_restore(run.id)
        print(f"Restore onaylandı; durum: {STATE_NAMES['POST']}")
    elif args.command == "done":
        engine.confirm_manual(run.id, args.step, args.phase, args.note)
        print(f"{args.step} ({args.phase}) tamamlandı olarak işaretlendi")
    elif args.command == "retry":
        engine.retry(run.id, args.step, args.phase)
        print(f"{args.step} ({args.phase}) yeniden denenecek")
    elif args.command == "skip":
        engine.skip(run.id, args.step, args.phase, args.reason)
        print(f"{args.step} ({args.phase}) atlandı")
    return 0


def main(argv: list[str] | None = None,
         runner_factory: Callable[[System], Runner] = SSHRunner) -> int:
    try:
        args = _parser().parse_args(argv)
    except SystemExit as exc:  # argparse hatası ya da --help
        return exc.code if isinstance(exc.code, int) else 2
    try:
        return _run(args, runner_factory)
    except (EngineError, InventoryError, CatalogError, CliError) as exc:
        print(f"Hata: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
