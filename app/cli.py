"""Komut satırı: refresh çalıştırmasını başlatır, ilerletir, onaylar ve durumunu gösterir."""

import argparse
import getpass
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from app import catalog_local, cli_ops, users
from app.dbschema import SchemaError
from app.engine.catalog import CatalogError, StepDef, check_dependencies, load_catalog
from app.engine.engine import Engine, EngineError
from app.engine.inventory import InventoryError, System
from app.engine.runner import Runner, SSHRunner
from app.engine.store import Store
from app.service import (STATE_NAMES, NoConnection, Paths, ServiceError, list_sids,
                         load_catalog_full, load_system_for, open_store, read_diff,
                         with_known_hosts)
from app.steps import HANDLERS
from app.systems import FIELD_LABELS, FORM_FIELDS, SystemFormError, add_system
from app.web.auth import hash_password
from app.web.webdb import WebDb

USER_RE = users.USER_RE
MIN_PASSWORD = users.MIN_PASSWORD
LOCALHOST = "127.0.0.1"


class CliError(Exception):
    pass


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m app.cli",
                                description="SAP refresh ABAP adımları")
    p.add_argument("--inventory", help="envanter dizini (<SID>.yaml; ortam: "
                   "SAP_REFRESH_INVENTORY, varsayılan inventory)")
    p.add_argument("--catalog", help="adım kataloğu dizini (ortam: SAP_REFRESH_STEPS, "
                   "varsayılan steps)")
    p.add_argument("--data", help="durum ve kayıt dizini (ortam: SAP_REFRESH_DATA, "
                   "varsayılan data)")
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

    u = sub.add_parser("user", help="web arayüzü kullanıcıları").add_subparsers(
        dest="user_command", required=True)
    u.add_parser("add", help="kullanıcı ekle (parola sorulur; kurtarma yolu: ilk girişte "
                 "parola değiştirme zorunlu değil)").add_argument("name")
    u.add_parser("passwd", help="parola değiştir (parola sorulur)").add_argument("name")
    u.add_parser("list", help="kullanıcıları listele (durum: kapalı, kilitli)")
    u.add_parser("unlock", help="hatalı girişten kilitlenen hesabı aç").add_argument("name")
    u.add_parser("enable", help="kapalı kullanıcıyı aç").add_argument("name")
    u.add_parser("disable", help="kullanıcıyı kapat (oturumları kapanır)").add_argument("name")

    sy = sub.add_parser("system", help="sistem envanteri").add_subparsers(
        dest="system_command", required=True)
    sy.add_parser("list", help="sistemleri listele")
    sy.add_parser("add", help="sistem ekle (alanlar tek tek sorulur)")

    ca = sub.add_parser("catalog", help="birleşik adım kataloğu (salt okunur)").add_subparsers(
        dest="catalog_command", required=True)
    ca.add_parser("list", help="adımları listele: id, tür, fazlar, Açık/Kapalı, kaynak")

    s = sub.add_parser("serve", help="web arayüzünü başlat")
    s.add_argument("--host", default=LOCALHOST, help=f"dinlenecek adres (varsayılan {LOCALHOST})")
    s.add_argument("--port", type=int, default=8080, help="port (varsayılan 8080)")
    s.add_argument("--insecure-cookies", action="store_true",
                   help=f"çerezlerde Secure bayrağı olmaz (yalnızca --host {LOCALHOST})")
    cli_ops.add_tls_options(s)
    cli_ops.add_commands(sub)
    return p


def _ask_password(name: str) -> str:
    """Parolayı iki kez sorar; eşleşmezse ya da kurala uymazsa (users.password_problem)
    CliError. Parola yazdırılmaz."""
    first = getpass.getpass("Parola: ")
    second = getpass.getpass("Parola (tekrar): ")
    if first != second:
        raise CliError("Parolalar eşleşmiyor")
    problem = users.password_problem(name, first)
    if problem:
        raise CliError(problem)
    return first


def _user(args, data: Path) -> int:
    data.mkdir(parents=True, exist_ok=True)
    db = WebDb(data / "web.db")
    if args.user_command == "list":
        now = datetime.now(timezone.utc)
        for user in db.list_users():
            state = users.status(user, now)
            extra = {"disabled": "  kapalı", "locked": f"  kilitli: {user.locked_until}"}
            must = "  parola değiştirmeli" if user.must_change else ""
            print(f"{user.name}{extra.get(state, '')}{must}")
        return 0

    name = args.name
    if not USER_RE.fullmatch(name):
        raise CliError(f"Geçersiz kullanıcı adı: {name!r} (izin verilen: a-z 0-9 _ . -, 2-32)")
    exists = db.get_password_hash(name) is not None
    if args.user_command in ("unlock", "enable", "disable"):
        try:
            if args.user_command == "unlock":
                users.unlock(db, name)
            else:
                users.set_active(db, None, name, args.user_command == "enable")
        except users.UserError as exc:
            raise CliError(str(exc)) from None
        print({"unlock": "Kilit açıldı", "enable": "Kullanıcı açıldı",
               "disable": "Kullanıcı kapatıldı"}[args.user_command] + f": {name}")
        return 0
    if args.user_command == "add":
        if exists:
            raise CliError(f"Kullanıcı zaten var: {name}")
        try:
            db.add_user(name, hash_password(_ask_password(name)))
        except ValueError:
            raise CliError(f"Kullanıcı zaten var: {name}") from None
        print(f"Kullanıcı eklendi: {name}")
    else:
        if not exists:
            raise CliError(f"Kullanıcı yok: {name}")
        try:
            db.set_password(name, hash_password(_ask_password(name)))
        except KeyError:
            raise CliError(f"Kullanıcı yok: {name}") from None
        print(f"Parola değiştirildi: {name}")
    return 0


def _system(args, paths: Paths) -> int:
    if args.system_command == "list":
        for sid in list_sids(paths):
            try:
                s = load_system_for(paths, sid)
                print(f"{s.sid}  {s.host}  instance {s.instance_no}  client {s.client}")
            except ServiceError as exc:
                print(f"{sid}  hatalı envanter: {exc}")
        return 0
    print("Yeni sistem (komşu ve yasak SID'ler virgülle ayrılır; parola sorulmaz)")
    form = {name: input(f"{FIELD_LABELS[name]}: ") for name in FORM_FIELDS}
    try:
        system = add_system(paths, form)
    except SystemFormError as exc:
        raise CliError("Sistem eklenemedi: " + "; ".join(
            f"{FIELD_LABELS.get(k, k)}: {v}" for k, v in exc.errors.items())) from None
    print(f"Sistem eklendi: {system.sid} ({Path(paths.inventory) / (system.sid + '.yaml')})")
    return 0


def _catalog(paths: Paths) -> int:
    """Salt okunur: sürüm kataloğu + yerel katman (<data>/katalog_yerel.yaml)."""
    merged = catalog_local.merge(load_catalog(Path(paths.catalog)),
                                 catalog_local.read_local(paths.local_catalog))
    for s in merged.steps:
        print(f"{s.id:<26} {catalog_local.TYPE_NAMES.get(s.type, s.type):<16} "
              f"{','.join(s.phases):<10} {'Açık' if s.enabled else 'Kapalı':<6} "
              f"{catalog_local.SOURCE_NAMES[merged.sources[s.id]]}")
    for x in merged.stale:
        print(f"{x.id:<26} yerel kayıt ({x.kind}): {x.reason}")
    try:
        check_dependencies(merged.steps)
    except CatalogError as exc:
        print(f"Uyarı: birleşik katalog geçersiz: {exc}", file=sys.stderr)
    return 0


def _serve(args, paths: Paths, runner_factory: Callable[[System], Runner]) -> int:
    try:
        ssl = cli_ops.tls_options(args)
    except cli_ops.OpsError as exc:
        raise CliError(str(exc)) from None
    import uvicorn

    from app.web.main import create_app

    app = create_app(paths, runner_factory=runner_factory,
                     secure_cookies=not args.insecure_cookies)
    # proxy_headers=False: X-Forwarded-For/-Proto hiç dikkate alınmaz (istemci adresi /healthz
    # loopback denetiminde kullanılır). Uygulama şemaya/mutlak URL'ye dayanmaz.
    uvicorn.run(app, host=args.host, port=args.port, proxy_headers=False, **ssl)
    return 0


def _status_lines(store: Store, catalog: list[StepDef], run_id: int) -> list[str]:
    run = store.get_run(run_id)
    titles = {s.id: s.title for s in catalog}
    lines = [f"Çalıştırma {run.id} ({run.sid}): {STATE_NAMES.get(run.state, run.state)}"]
    for row in store.steps(run_id):
        message = " | ".join(row.message.splitlines())
        lines.append(f"{row.phase:<6} {row.status:<8} {row.step_id:<20} "
                     f"{titles.get(row.step_id, '')}  {message}".rstrip())
    return lines


def _diff_lines(data: dict) -> list[str]:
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
    paths = cli_ops.resolve_paths(args)
    runner_factory = with_known_hosts(runner_factory, paths)
    data = paths.data
    try:
        code = cli_ops.run(args, paths)
    except cli_ops.OpsError as exc:
        raise CliError(str(exc)) from None
    if code is not None:
        return code

    if args.command == "user":
        return _user(args, data)

    if args.command == "system":
        return _system(args, paths)

    if args.command == "serve":
        return _serve(args, paths, runner_factory)

    if args.command == "catalog":
        return _catalog(paths)

    # diff ve status katalog gerektirmez: bozuk bir katalog süren çalıştırmayı okunmaz yapmamalı.
    if args.command == "diff":
        diff = read_diff(paths, args.run, args.step)
        if diff is None:
            print(f"Fark kaydı yok: {args.step} (çalıştırma {args.run}); "
                  f"adımın sonrası henüz çalışmamış olabilir", file=sys.stderr)
            return 2
        print("\n".join(_diff_lines(diff)))
        return 0

    if args.command == "status":
        try:
            catalog = load_catalog_full(paths)
        except CatalogError as exc:
            print(f"Uyarı: katalog yüklenemedi, adım başlıkları gösterilmiyor: {exc}",
                  file=sys.stderr)
            catalog = []
    else:
        catalog = load_catalog_full(paths)

    if args.command == "plan":
        system = load_system_for(paths, args.sid)
        # plan depoya ve sisteme dokunmaz: store kullanılmaz, runner çağrılırsa hata verir.
        engine = Engine(None, system, catalog, NoConnection(), data, HANDLERS)
        for step_id, phase, commands in engine.plan():
            if not commands:
                print(f"{phase:<6} {step_id:<20} (komut yok: elle yapılacak)")
            for command in commands:
                print(f"{phase:<6} {step_id:<20} {command}")
        for step in catalog:
            if not step.enabled:
                print(f"kapalı  {step.id}  {step.title}")
        return 0

    store = open_store(paths)

    if args.command == "start":
        system = load_system_for(paths, args.sid)
        run_id = Engine(store, system, catalog, NoConnection(), data, HANDLERS).start()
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

    system = load_system_for(paths, run.sid)
    runner = runner_factory(system) if args.command == "advance" else NoConnection()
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
    except (EngineError, InventoryError, CatalogError, ServiceError, CliError,
            SchemaError) as exc:
        print(f"Hata: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
