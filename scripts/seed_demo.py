"""Arayüz denetimi için demo veri: geçici dizinde demo kullanıcı ve farklı durumlarda çalıştırmalar.

Gerçek sistem gerekmez: komutlara sabit çıktı veren `FakeRunner` kullanılır. Demo parolası her
çalıştırmada rastgele üretilir ve yalnızca bu betiğin standart çıktısına (JSON satırı) yazılır.

    python3 scripts/seed_demo.py --data <dizin>               # yalnızca veri üret
    python3 scripts/seed_demo.py --data <dizin> --port 8765   # üret ve 127.0.0.1'de sun
    python3 scripts/seed_demo.py --data <dizin> --catalog-only --port 8766
        # yalnızca tamamlanmış çalıştırma: Katalog ekranı kilitsiz (düzenlenebilir) görünür
    python3 scripts/seed_demo.py --data <dizin> --empty --port 8767
        # hiç çalıştırma yok: Dashboard'un boş hali

Çıktının ilk satırı: {"user": ..., "password": ..., "runs": {"waiting": id, ..., "running": id}, "sid": "XYZ",
"temp_user": ..., "temp_password": ...} (temp_user: ilk girişte parola değiştirmesi gereken kullanıcı).
"""

import argparse
import json
import re
import secrets
import shutil
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import catalog_local, update_request  # noqa: E402
from app.engine.runner import CommandResult, FakeRunner  # noqa: E402
from app.service import Paths, build_engine, open_store  # noqa: E402
from app.web.auth import hash_password  # noqa: E402
from app.web.webdb import MAX_FAILURES, WebDb  # noqa: E402

SID = "XYZ"
USER = "demo"
TEMP_USER = "yeni"
TABLE_RE = re.compile(r'FROM "[^"]+"\."([^"]+)"')
TABLE_OUTPUT = {
    "CVERS": 'COMPONENT,RELEASE\n"SAP_BASIS","758"\n"SAP_ABA","758"\n',
    "DBCON": 'CON_NAME,DBMS,PASSWORD\n"BW_DB","HDB","demo-gizli"\n',
    "RFCDES": ('RFCDEST,RFCTYPE,RFCOPTIONS\n"C4R_RFC","3","H=ornek-host"\n'
               '"B4Q_BW","3","H=bw-host"\n'),
    "HTTPURLLOC": ('PROTOCOL,HOST,PORT\n"HTTPS","portal.ornek.local","443"\n'
                   '"HTTP","eski.ornek.local","8000"\n'),
}
GENERIC_OUTPUT = 'NAME,VALUE\n"A","1"\n'
RFCDES_AFTER = ('RFCDEST,RFCTYPE,RFCOPTIONS\n"C4R_RFC","3","H=baska-host"\n'
                '"C4S_YENI","3","H=yeni-host"\n')


def make_runner(state: dict) -> FakeRunner:
    def respond(command, stdin):
        if command == "echo $SAPSYSTEMNAME":
            return CommandResult(0, f"{SID}\n")
        if command.startswith("sappfpar"):
            return CommandResult(0, "1\n")
        if command.startswith("sapcontrol"):
            return CommandResult(3, "GREEN")
        if command.startswith("hdbsql"):
            table = TABLE_RE.search(command).group(1)
            if table == "RFCDES" and state.get("rfcdes_changed") and state.get("restored"):
                return CommandResult(0, RFCDES_AFTER)
            return CommandResult(0, TABLE_OUTPUT.get(table, GENERIC_OUTPUT))
        return CommandResult(0)
    return FakeRunner(respond)


class Demo:
    def __init__(self, paths: Paths):
        self.paths = paths
        self.store = open_store(paths)
        self.db = WebDb(Path(paths.data) / "web.db")

    def start(self, state: dict) -> tuple[int, object]:
        engine = build_engine(self.paths, SID, make_runner(state))
        run_id = engine.start()
        self.db.audit(USER, "start", run_id, SID)
        return run_id, engine

    def advance(self, engine, run_id: int) -> str:
        new_state = engine.advance(run_id)
        self.db.audit(USER, "advance", run_id, new_state)
        return new_state

    def waiting(self, run_id: int) -> list:
        return [r for r in self.store.steps(run_id) if r.status == "waiting"]

    def drive(self, engine, run_id: int, skip: set[str] = frozenset()) -> str:
        """İlerler, bekleyen manual adımları onaylar (ya da atlar), ilerleme durana kadar."""
        while True:
            state = self.advance(engine, run_id)
            waiting = self.waiting(run_id)
            if not waiting:
                return state
            for r in waiting:
                if r.step_id in skip:
                    reason = "Bu sistemde kullanılmıyor"
                    engine.skip(run_id, r.step_id, r.phase, reason)
                    self.db.audit(USER, "skip", run_id, f"{r.step_id} ({r.phase}): {reason}")
                else:
                    engine.confirm_manual(run_id, r.step_id, r.phase, "yapıldı")
                    self.db.audit(USER, "done", run_id, f"{r.step_id} ({r.phase}): yapıldı")

    def restore(self, engine, run_id: int, state: dict) -> None:
        engine.confirm_restore(run_id)
        self.db.audit(USER, "confirm_restore", run_id, SID)
        state["restored"] = True


LOCAL_CATALOG = catalog_local.LocalData(
    disabled=("papm", "papm_kontrol", "eski_adim"),
    enabled=("strustsso2_tablolari",),
    steps=(catalog_local.LocalStep("yerel_lisans_kontrolu", "Lisans kontrolü (SLICENSE)", "post",
                                   "SLICENSE ile hedef sistemin lisans anahtarını kontrol edin.",
                                   "scc4"),
           catalog_local.LocalStep("yerel_ekibe_haber", "Ekibe haber ver", "pre",
                                   "Refresh başlıyor: kullanıcılara duyuru gönderin.", None)))


def seed(data_dir: Path, catalog_only: bool = False, empty: bool = False) -> dict:
    """Veri dizinini sıfırdan kurar; demo kullanıcı ve çalıştırma numaralarını döner."""
    data_dir = data_dir.resolve()
    if data_dir.exists():
        shutil.rmtree(data_dir)
    inv = data_dir / "inventory"
    inv.mkdir(parents=True)
    shutil.copy(ROOT / "inventory" / "ORNEK.yaml", inv / f"{SID}.yaml")
    paths = Paths(inventory=inv, catalog=ROOT / "steps", data=data_dir / "data")
    Path(paths.data).mkdir()
    password = secrets.token_urlsafe(18)
    webdb = WebDb(Path(paths.data) / "web.db")
    webdb.add_user(USER, hash_password(password))
    # Yönetim > Kullanıcılar: kilitli, kapalı ve ilk girişte parola değiştirmesi gereken
    # kullanıcılar. "yeni" kullanıcının geçici parolası da yalnızca çıktıya yazılır.
    temp_password = secrets.token_urlsafe(18)
    webdb.add_user(TEMP_USER, hash_password(temp_password), must_change=True)
    for name in ("ali", "veli"):
        webdb.add_user(name, hash_password(secrets.token_urlsafe(18)))
    later = datetime.now(timezone.utc) + timedelta(days=1)
    for _ in range(MAX_FAILURES):
        webdb.record_failure("ali", later)
    webdb.record_login(USER, datetime.now(timezone.utc))
    webdb.set_active("veli", False)
    # Katalog ekranı: kapatılan/açılan sürüm adımları, yerel adımlar, artık olmayan bir kayıt.
    catalog_local.write_local(paths.local_catalog, LOCAL_CATALOG)
    temp = {"temp_user": TEMP_USER, "temp_password": temp_password}
    demo = Demo(paths)
    runs: dict[str, int] = {}
    # Güncelleme ekranı: --catalog-only ve --empty kipinde arayüzden güncelleme kullanılabilir
    # (sahte conf işareti); --empty kipinde ayrıca önceki sürüm ve "geri dönüldü" sonucu var.
    # Varsayılan kipte conf yok: "kullanılamaz" hâli.
    if empty or catalog_only:
        conf = data_dir / "sap-refresh.conf"
        conf.write_text(': "${SAP_REFRESH_WEB_UPDATE:=1}"\n')
        temp["update_conf"] = conf
    if empty:
        prefix = data_dir / "opt"
        (prefix / "releases" / "0.0.9+demo").mkdir(parents=True)
        (prefix / "previous").symlink_to("releases/0.0.9+demo")
        temp["install_prefix"] = prefix
        updates = update_request.updates_dir(Path(paths.data))
        (updates / update_request.LAST_RESULT).write_text(json.dumps({
            "format": 1, "id": "0" * 32, "status": "geri_donuldu", "user": USER,
            "sha256": "ab" * 32, "old_version": "0.1.0+demo", "version": "0.1.0+demo",
            "finished": "2026-12-10T10:00:00Z",
            "log": ["==> güncelleme: 0.1.0+demo -> 0.2.0+demo",
                    "sağlık denetimi başarısız (30 sn): yanıt yok",
                    "Güncelleme başarısız; 0.1.0+demo sürümüne ve yedeğe dönülüyor",
                    "Eski sürüm (0.1.0+demo) ayakta; 0.2.0+demo uygulanmadı",
                    "==> sonuç: geri_donuldu (çıkış 1)"]}))
    if empty:
        return {"user": USER, "password": password, "runs": runs, "sid": SID, "paths": paths,
                **temp}

    # Tamamlanmış: bir manual adım atlanmış.
    state: dict = {}
    run_id, engine = demo.start(state)
    assert demo.drive(engine, run_id, skip={"spnego"}) == "WAIT_RESTORE"
    demo.restore(engine, run_id, state)
    assert demo.drive(engine, run_id) == "DONE"
    runs["done"] = run_id
    if catalog_only:
        return {"user": USER, "password": password, "runs": runs, "sid": SID, "paths": paths,
                **temp}

    # Hatalı adımlı: restore sonrası RFCDES değişmiş → kontrol başarısız, farkta değişiklik var.
    state = {"rfcdes_changed": True}
    run_id, engine = demo.start(state)
    assert demo.drive(engine, run_id) == "WAIT_RESTORE"
    demo.restore(engine, run_id, state)
    assert demo.drive(engine, run_id) == "CHECK"
    runs["failed"] = run_id

    # Restore bekleyen.
    state = {}
    run_id, engine = demo.start(state)
    assert demo.drive(engine, run_id) == "WAIT_RESTORE"
    runs["restore"] = run_id

    # Çalışan: Post process'te ön hazırlık kaydı gösteren manual adım onay bekliyor.
    state = {}
    run_id, engine = demo.start(state)
    assert demo.drive(engine, run_id) == "WAIT_RESTORE"
    demo.restore(engine, run_id, state)
    while not any(r.step_id == "uconcockpit_kontrol" for r in demo.waiting(run_id)):
        demo.advance(engine, run_id)
        for r in demo.waiting(run_id):
            if r.step_id != "uconcockpit_kontrol":
                engine.confirm_manual(run_id, r.step_id, r.phase, "yapıldı")
                demo.db.audit(USER, "done", run_id, f"{r.step_id} ({r.phase}): yapıldı")
    runs["waiting"] = run_id

    # Çalışan: Ön hazırlıkta bir adım "çalışıyor" (yalnızca Store ile; motor ve worker yok).
    # Sunum kipinde bu çalıştırma arka planda çalışıyor sayılır (bkz. main), böylece
    # .spin ve devre dışı düğmeler de ölçülür.
    run_id, _ = demo.start({})
    demo.store.set_step(run_id, "sistem_ayakta", "pre", "ok", "GetProcessList tamam")
    demo.store.set_step(run_id, "versiyonlar", "pre", "running")
    runs["running"] = run_id

    return {"user": USER, "password": password, "runs": runs, "sid": SID, "paths": paths,
                **temp}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--data", required=True, type=Path, help="demo veri dizini (silinip kurulur)")
    parser.add_argument("--port", type=int, help="verilirse 127.0.0.1'de sunar")
    parser.add_argument("--catalog-only", action="store_true",
                        help="yalnızca tamamlanmış çalıştırma (Katalog ekranı kilitsiz)")
    parser.add_argument("--empty", action="store_true",
                        help="hiç çalıştırma yok (Dashboard'un boş hali)")
    args = parser.parse_args(argv)
    result = seed(args.data, catalog_only=args.catalog_only, empty=args.empty)
    paths = result.pop("paths")
    update_conf, install_prefix = result.pop("update_conf", None), result.pop("install_prefix", None)
    print(json.dumps(result), flush=True)
    if args.port:
        import uvicorn

        from app.web.main import create_app

        app = create_app(paths, runner_factory=lambda system: make_runner({"restored": True}),
                         update_conf=update_conf, install_prefix=install_prefix,
                         secure_cookies=False)
        # İş parçacığı başlatmadan "çalışıyor" görünümü: yalnızca demo çalıştırması için.
        worker, running_id = app.state.worker, result["runs"].get("running")
        real_is_running = worker.is_running
        worker.is_running = lambda rid: rid == running_id or real_is_running(rid)
        uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="warning")
    return 0


if __name__ == "__main__":
    sys.exit(main())
