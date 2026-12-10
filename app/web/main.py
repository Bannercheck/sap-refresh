"""Web arayüzü (FastAPI + Jinja2): giriş, çıkış, görüntüleme ve çalıştırma işlemleri.

Durum değiştiren her istek POST'tur ve CSRF belirteci ister (`require_csrf`). Girişsiz
istekler `/login`'e yönlenir; yalnızca `/login`, `/healthz` ve `/static/*` girişsiz açıktır.
`advance` arka planda (`Worker`) yürür; diğer işlemler senkrondur. İşlem hataları 500 değil,
çalıştırma sayfasında tek kullanımlık, oturuma bağlı bir hata bandıdır (`FlashStore`).
"""

import hashlib
import hmac
import ipaddress
import os
import re
import secrets
import threading
from collections import deque
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable

from fastapi import Depends, FastAPI, Form, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException

from app import catalog_local as cl
from app import dashboard, rfcsdk, users
from app import update_request as upd
from app.connect import UNREADABLE, ConnectError, Connector, hana_input_errors
from app.engine.catalog import ID_RE, PHASES, CatalogError, check_dependencies, load_catalog
from app.engine.engine import LOCKED, Engine, EngineError
from app.engine.inventory import System
from app.engine.runner import Runner, SSHRunner
from app.engine.store import RUN_STATES, RunRow, Store
from app.service import (STATE_NAMES, CatalogLocked, NoConnection, Paths, ServiceError,
                         build_engine, edit_local_catalog, list_sids, load_catalog_safe,
                         load_system_for, open_runs_all, open_store, read_diff, read_pre,
                         with_known_hosts)
from app.steps import HANDLERS
from app.systems import (EDITABLE_WHILE_OPEN, FIELD_LABELS, FORM_FIELDS, SystemFormError,
                         add_system, clean_form, form_from_system, open_runs, update_system)
from app.version import get_version
from app.web.auth import authenticate
from app.web.webdb import WebDb
from app.web.worker import Worker

SESSION_COOKIE = "sr_session"
LOGIN_CSRF_COOKIE = "sr_csrf"
EXPIRED_COOKIE = "sr_expired"  # oturum çerezi geçersizleşti: giriş sayfasında tek seferlik bilgi
EXPIRED_NOTICE = "Oturum süresi doldu; süren işlem arka planda devam ediyor olabilir"
CSRF_HEADER = "X-CSRF-Token"
LOGIN_ERROR = "Kullanıcı adı ya da parola hatalı"
SECURITY_HEADERS = {
    "Content-Security-Policy": "default-src 'self'; frame-ancestors 'none'",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "same-origin",
}
PHASE_NAMES = {"pre": "Ön hazırlık", "post": "Post process", "check": "Kontrol"}
STEP_STATUS_NAMES = {
    "pending": "Bekliyor",
    "running": "Çalışıyor",
    "ok": "Başarılı",
    "failed": "Başarısız",
    "waiting": "Onay bekliyor",
    "skipped": "Atlandı",
}
ACTION_NAMES = {
    "login": "Giriş",
    "logout": "Çıkış",
    "start": "Başlatıldı",
    "advance": "İlerletildi",
    "advance_error": "İlerletme hatası",
    "confirm_restore": "Restore onaylandı",
    "confirm_restore_rejected": "Restore onayı reddedildi",
    "done": "Tamamlandı işaretlendi",
    "retry": "Tekrar denendi",
    "skip": "Atlandı",
    "system_add": "Sistem eklendi",
    "system_edit": "Sistem düzenlendi",
    "known_host_add": "Parmak izi onaylandı",
    "known_host_add_error": "Parmak izi onayı hatası",
    "known_host_replace": "Sunucu anahtarı değiştirildi",
    "known_host_replace_error": "Sunucu anahtarı değiştirme hatası",
    "fingerprint_fetch": "Parmak izi getirildi",
    "fingerprint_fetch_error": "Parmak izi getirme hatası",
    "ssh_key_install": "SSH anahtarı kuruldu",
    "ssh_key_install_error": "SSH anahtarı kurulum hatası",
    "hdb_key_install": "HANA anahtarı kuruldu",
    "hdb_key_install_error": "HANA anahtarı kurulum hatası",
    "connection_test": "Bağlantı sınandı",
    "connection_test_error": "Bağlantı sınaması hatası",
    "catalog_disable": "Katalog: adım kapatıldı",
    "catalog_enable": "Katalog: adım açıldı",
    "catalog_add": "Katalog: elle adım eklendi",
    "catalog_edit": "Katalog: yerel adım düzenlendi",
    "catalog_delete": "Katalog: yerel adım silindi",
    "catalog_clear": "Katalog: artık olmayan kayıtlar temizlendi",
    "user_add": "Kullanıcı eklendi",
    "user_reset": "Parola sıfırlandı",
    "user_disable": "Kullanıcı kapatıldı",
    "user_enable": "Kullanıcı açıldı",
    "user_unlock": "Kilit açıldı",
    "password_change": "Parola değiştirildi",
    "update_request": "Güncelleme istendi",
    "update_ok": "Güncelleme başarılı",
    "update_reverted": "Güncelleme: geri dönüldü",
    "update_rejected": "Güncelleme reddedildi",
}
# Zorunlu parola değişimi bekleyen oturumda açık kalan yollar.
MUST_CHANGE_OPEN = ("/password", "/logout")
CONNECT_LIMIT = 10  # kullanıcı başına, CONNECT_WINDOW içinde en çok bağlantı işlemi
CONNECT_WINDOW = timedelta(minutes=1)
RATE_LIMITED = (f"Çok fazla bağlantı denemesi: dakikada en çok {CONNECT_LIMIT}; "
                "biraz bekleyip yeniden deneyin")
HOST_CHANGE_WINDOW = timedelta(hours=24)
_EDIT_DETAIL_RE = re.compile(r"^(?:(\S+) -> )?(\S+): (.*)$")
ADVANCEABLE = ("PRE", "POST", "CHECK")
# Geçerli faz: yalnızca bu fazdaki bekleyen (pending) adım atlanabilir. WAIT_RESTORE ve
# DONE'da geçerli faz yok. failed/waiting adımlar her durumda atlanabilir.
CURRENT_PHASE = {"PRE": "pre", "POST": "post", "CHECK": "check"}
_TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{20,128}$")
_AUDIT_LIMIT = 10_000
_HERE = Path(__file__).resolve().parent


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _fmt_time(value: str | None) -> str:
    if not value:
        return "-"
    try:
        return datetime.fromisoformat(value).astimezone(timezone.utc).strftime(
            "%Y-%m-%d %H:%M:%S UTC")
    except ValueError:
        return value


def _fmt_short(value: str | None) -> str:
    """Dar kartlar için: dakika duyarlıklı UTC zaman."""
    if not value:
        return "-"
    try:
        return datetime.fromisoformat(value).astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M")
    except ValueError:
        return value


templates = Jinja2Templates(directory=_HERE / "templates")
templates.env.filters["fmt_time"] = _fmt_time
templates.env.filters["fmt_short"] = _fmt_short
templates.env.globals.update(state_names=STATE_NAMES, phase_names=PHASE_NAMES,
                             step_status_names=STEP_STATUS_NAMES, run_states=RUN_STATES,
                             action_names=ACTION_NAMES, advanceable=ADVANCEABLE,
                             locked_message=LOCKED, app_version=get_version())


class LoginRequired(Exception):
    pass


class PasswordChangeRequired(Exception):
    """İlk girişte (ya da sıfırlamadan sonra) parola değiştirilmeden başka sayfa açılmaz."""


class RateLimiter:
    """Kullanıcı başına kayan pencere: `window` içinde en çok `limit` işlem (bellekte)."""

    def __init__(self, limit: int, window: timedelta):
        self.limit, self.window = limit, window
        self._seen: dict[str, deque] = {}
        self._lock = threading.Lock()

    def allow(self, user: str, now: datetime) -> bool:
        with self._lock:
            times = self._seen.setdefault(user, deque())
            while times and now - times[0] >= self.window:
                times.popleft()
            if len(times) >= self.limit:
                return False
            times.append(now)
            return True


class FlashStore:
    """Tek kullanımlık hata mesajları; bellekte, oturum belirtecinin özetiyle anahtarlı."""

    def __init__(self):
        self._items: dict[str, list[str]] = {}
        self._lock = threading.Lock()

    def add(self, key: str, message: str) -> None:
        with self._lock:
            self._items.setdefault(key, []).append(message)

    def pop(self, key: str) -> list[str]:
        with self._lock:
            return self._items.pop(key, [])


# --- yardımcılar ---

def _render(request: Request, name: str, context: dict | None = None,
            status_code: int = 200, headers: dict | None = None) -> Response:
    ctx = {"user": getattr(request.state, "user", None),
           "csrf": getattr(request.state, "csrf", None),
           "must_change": getattr(request.state, "must_change", False)}
    ctx.update(context or {})
    return templates.TemplateResponse(request, name, ctx, status_code=status_code,
                                      headers=headers)


def _is_loopback(request: Request) -> bool:
    host = request.client.host if request.client else ""
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    mapped = getattr(ip, "ipv4_mapped", None)  # ::ffff:127.0.0.1
    return (mapped or ip).is_loopback


def _same(a: str | None, b: str | None) -> bool:
    return bool(a) and bool(b) and hmac.compare_digest(a.encode(), b.encode())


def _session(request: Request, touch: bool = True) -> tuple[str, str] | None:
    token = request.cookies.get(SESSION_COOKIE)
    if not token:
        return None
    st = request.app.state
    return st.webdb.get_session(token, st.now(), touch=touch)


def _enter(request: Request, session: tuple[str, str] | None) -> str:
    """Oturumu isteğe bağlar; zorunlu parola değişimi bekleyen kullanıcı yalnızca
    MUST_CHANGE_OPEN yollarını açabilir (sunucu tarafında; HTMX ve yoklama dahil)."""
    if session is None:
        raise LoginRequired()
    request.state.user, request.state.csrf = session
    user = request.app.state.webdb.get_user(session[0])
    request.state.must_change = bool(user and user.must_change)
    if request.state.must_change and request.url.path not in MUST_CHANGE_OPEN:
        raise PasswordChangeRequired()
    return session[0]


def require_user(request: Request) -> str:
    return _enter(request, _session(request))


def require_user_polling(request: Request) -> str:
    """HTMX yoklaması (HX-Request) oturumun son kullanım zamanını güncellemez: açık kalan
    sekme oturumu SESSION_IDLE sonunda düşer."""
    return _enter(request, _session(request, touch=not request.headers.get("HX-Request")))


async def require_csrf(request: Request, user: str = Depends(require_user)) -> str:
    """Belirteç `X-CSRF-Token` başlığında (HTMX) ya da formdaki `csrf` alanında."""
    sent = request.headers.get(CSRF_HEADER)
    if not sent:
        sent = (await request.form()).get("csrf")
    if not isinstance(sent, str) or not _same(sent, request.state.csrf):
        raise HTTPException(403, "Güvenlik belirteci geçersiz; sayfayı yenileyip yeniden deneyin")
    return user


def _flash_key(request: Request) -> str:
    return hashlib.sha256(request.cookies.get(SESSION_COOKIE, "").encode()).hexdigest()


def _set_cookie(request: Request, response: Response, name: str, value: str) -> None:
    response.set_cookie(name, value, path="/", httponly=True, samesite="strict",
                        secure=request.app.state.secure_cookies)


def _delete_cookie(request: Request, response: Response, name: str) -> None:
    response.delete_cookie(name, path="/", httponly=True, samesite="strict",
                           secure=request.app.state.secure_cookies)


def _get_run(store: Store, run_id: int) -> RunRow:
    try:
        return store.get_run(run_id)
    except (KeyError, OverflowError):
        raise HTTPException(404, f"Çalıştırma bulunamadı: {run_id}") from None


def _starter(db: WebDb, run_id: int) -> str:
    starts = [a for a in db.audit_rows(run_id, limit=_AUDIT_LIMIT) if a.action == "start"]
    return starts[-1].user if starts else "-"


def _has_diff(paths: Paths, run_id: int, step_id: str) -> bool:
    return (Path(paths.data) / "runs" / str(run_id) / "snapshot" / step_id / "diff.json").exists()


def _advance_error(db: WebDb, run_id: int) -> str | None:
    """Son advance/advance_error kaydı hataysa mesajı; sonrasında başarılı advance varsa None."""
    for a in db.audit_rows(run_id, limit=_AUDIT_LIMIT):
        if a.action in ("advance", "advance_error"):
            return a.detail if a.action == "advance_error" else None
    return None


def _pre_table(data: dict) -> dict:
    table = _row_table(data["rows"])
    if not table["rows"]:
        table["columns"] = [str(c) for c in data["columns"]]
    return table


def _manual_info(paths: Paths, run_id: int, step, titles: dict) -> dict:
    """Bekleyen manual adım: talimat ve `params.show` adımlarının ön hazırlık kayıtları."""
    shows = []
    for show_id in step.params.get("show") or []:
        try:
            tables = [(name, _pre_table(d)) for name, d in read_pre(paths, run_id, show_id).items()]
            error = None
        except ServiceError as exc:
            tables, error = [], str(exc)
        shows.append({"step_id": show_id, "title": titles.get(show_id, show_id),
                      "tables": tables, "error": error})
    return {"instructions": step.params.get("instructions"), "shows": shows}


def _run_context(request: Request, run_id: int) -> dict:
    st = request.app.state
    run = _get_run(st.store, run_id)
    catalog, catalog_error = load_catalog_safe(st.paths)
    rows = st.store.steps(run.id)
    titles = {s.id: s.title for s in catalog}
    by_id = {s.id: s for s in catalog}
    running = st.worker.is_running(run.id)
    return {
        "run": run,
        "running": running,
        "current_phase": CURRENT_PHASE.get(run.state),
        # Çalışırken eski hata gösterilmez: yeni deneme sürüyor.
        "advance_error": None if running else _advance_error(st.webdb, run.id),
        "manual": {(r.step_id, r.phase): _manual_info(st.paths, run.id, by_id[r.step_id], titles)
                   for r in rows if r.status == "waiting" and r.step_id in by_id
                   and by_id[r.step_id].type == "manual"},
        "rows": rows,
        "phases": [(ph, [r for r in rows if r.phase == ph]) for ph in PHASES],
        "titles": titles,
        "disabled": [s for s in catalog if not s.enabled],
        "diff_steps": {r.step_id for r in rows if _has_diff(st.paths, run.id, r.step_id)},
        "catalog_error": catalog_error,
        "warnings": ([f"Katalog yüklenemedi; adım başlıkları yerine adım id'leri "
                      f"gösteriliyor: {catalog_error}"] if catalog_error else []),
    }


def _cell(value) -> str:
    return "(boş)" if value is None else str(value)


def _key_text(key) -> str:
    if isinstance(key, dict):
        return ", ".join(f"{k}={_cell(v)}" for k, v in key.items())
    return _cell(key)


def _row_table(rows: list) -> dict:
    """Satır listesi → {"columns", "rows"}; sözlük olmayan satırlar tek kolonda."""
    columns: list[str] = []
    for row in rows:
        for k in (row if isinstance(row, dict) else {"Değer": row}):
            if k not in columns:
                columns.append(k)
    out = []
    for row in rows:
        row = row if isinstance(row, dict) else {"Değer": row}
        out.append([_cell(row.get(c)) if c in row else "" for c in columns])
    return {"columns": columns, "rows": out}


def _diff_tables(diff: dict) -> list[dict]:
    return [{
        "name": table,
        "changed": [(_key_text(c["key"]), col, _cell(old), _cell(new))
                    for c in d["changed"] for col, (old, new) in c["columns"].items()],
        "changed_count": len(d["changed"]),
        "removed": _row_table(d["removed"]),
        "added": _row_table(d["added"]),
    } for table, d in diff.items()]


# --- uygulama ---

def create_app(paths: Paths, runner_factory: Callable[[System], Runner] = SSHRunner,
               secure_cookies: bool = True, now: Callable[[], datetime] = _utcnow,
               connector: Connector | None = None,
               rfcsdk_detector: rfcsdk.CachedDetector | None = None,
               update_conf: Path | None = None, install_prefix: Path | None = None) -> FastAPI:
    """update_conf / install_prefix: arayüzden güncelleme için sap-refresh.conf ve kod dizini
    (varsayılan: sarmalayıcının verdiği SAP_REFRESH_CONF / SAP_REFRESH_INSTALL_PREFIX)."""
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    Path(paths.data).mkdir(parents=True, exist_ok=True)
    runner_factory = with_known_hosts(runner_factory, paths)
    app.state.connector = connector or Connector(known_hosts=paths.known_hosts,
                                                 keys_dir=paths.keys)
    app.state.paths = paths
    app.state.runner_factory = runner_factory
    app.state.secure_cookies = secure_cookies
    app.state.now = now
    app.state.webdb = WebDb(Path(paths.data) / "web.db")
    app.state.store = open_store(paths)
    app.state.worker = Worker(paths, runner_factory, app.state.webdb)
    app.state.flash = FlashStore()
    app.state.notice = FlashStore()  # tek kullanımlık başarı bandı
    app.state.caution = FlashStore()  # tek kullanımlık uyarı bandı
    app.state.limiter = RateLimiter(CONNECT_LIMIT, CONNECT_WINDOW)
    # RFC SDK denetimi alt süreç başlatır: sonuç CACHE_SECONDS bellekte tutulur.
    app.state.rfcsdk = rfcsdk_detector or rfcsdk.CachedDetector()
    env_conf, env_prefix = os.environ.get("SAP_REFRESH_CONF"), os.environ.get(
        "SAP_REFRESH_INSTALL_PREFIX")
    app.state.update_conf = update_conf or (Path(env_conf) if env_conf else None)
    app.state.install_prefix = install_prefix or (Path(env_prefix) if env_prefix else None)
    app.state.update_max_size = upd.MAX_SIZE
    app.state.update_time_limit = upd.TIME_LIMIT
    app.state.update_lock = threading.Lock()

    def collect_update_result() -> None:
        """Root tarafının sonucu bir kez işlem kaydına (servis güncellemeden sonra açılınca
        ya da Güncelleme sayfası açılınca)."""
        try:
            upd.collect_result(upd.updates_dir(paths.data),
                               lambda u, action, detail: app.state.webdb.audit(
                                   u, action, None, detail))
        except (OSError, upd.UploadError):
            pass
    try:
        upd.clean_partial(upd.updates_dir(paths.data))
    except (OSError, upd.UploadError):
        pass
    collect_update_result()

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        response = await call_next(request)
        response.headers.update(SECURITY_HEADERS)
        return response

    @app.exception_handler(LoginRequired)
    async def login_required(request: Request, exc: LoginRequired):
        if request.headers.get("HX-Request"):
            response = Response(status_code=401, headers={"HX-Redirect": "/login"})
        else:
            response = RedirectResponse("/login", status_code=303)
        # Çerez gönderildi ama oturum geçersiz (boşta süre doldu, kapatıldı): yalnızca bu
        # işaretle giriş sayfası bilgi gösterir; kullanıcı ya da hesap durumu sızmaz.
        if request.cookies.get(SESSION_COOKIE):
            _delete_cookie(request, response, SESSION_COOKIE)
            _set_cookie(request, response, EXPIRED_COOKIE, "1")
        return response

    @app.exception_handler(PasswordChangeRequired)
    async def password_change_required(request: Request, exc: PasswordChangeRequired):
        if request.headers.get("HX-Request"):
            return Response(status_code=403, headers={"HX-Redirect": "/password"})
        if request.method in ("GET", "HEAD"):
            return RedirectResponse("/password", status_code=303)
        return _render(request, "base.html", {
            "title": "Erişim reddedildi",
            "message": "Önce parolanızı değiştirin (Parolamı değiştir)."}, status_code=403)

    @app.exception_handler(HTTPException)
    async def http_error(request: Request, exc: HTTPException):
        title = {403: "Erişim reddedildi", 404: "Bulunamadı"}.get(exc.status_code, "Hata")
        return _render(request, "base.html", {"title": title, "message": exc.detail},
                       status_code=exc.status_code, headers=exc.headers)

    @app.exception_handler(RequestValidationError)
    async def invalid_request(request: Request, exc: RequestValidationError):
        return _render(request, "base.html", {"title": "Bulunamadı",
                                              "message": "Sayfa bulunamadı"}, status_code=404)

    app.mount("/static", StaticFiles(directory=_HERE / "static"), name="static")

    @app.get("/healthz")
    def healthz(request: Request):
        """Girişsiz. Sürüm yalnızca loopback istemciye (güncelleyicinin sağlık denetimi);
        diğerlerine yalnızca durum."""
        if _is_loopback(request):
            return JSONResponse({"status": "ok", "version": get_version()})
        return JSONResponse({"status": "ok"})

    # --- giriş ve çıkış ---

    def login_page(request: Request, status_code: int = 200, errors: list[str] | None = None,
                   username: str = "") -> Response:
        token = request.cookies.get(LOGIN_CSRF_COOKIE, "")
        if not _TOKEN_RE.fullmatch(token):
            token = secrets.token_urlsafe(32)
        expired = request.cookies.get(EXPIRED_COOKIE) == "1"
        response = _render(request, "login.html",
                           {"title": "Giriş", "login_csrf": token, "username": username,
                            "errors": errors or [],
                            "warnings": [EXPIRED_NOTICE] if expired else []},
                           status_code=status_code)
        _set_cookie(request, response, LOGIN_CSRF_COOKIE, token)
        if expired:
            _delete_cookie(request, response, EXPIRED_COOKIE)
        return response

    @app.get("/login")
    def login_get(request: Request):
        if _session(request) is not None:
            return RedirectResponse("/", status_code=303)
        return login_page(request)

    @app.post("/login")
    def login_post(request: Request, username: str = Form(""), password: str = Form(""),
                   csrf: str = Form("")):
        if not _same(csrf, request.cookies.get(LOGIN_CSRF_COOKIE)):
            return login_page(request, 403, ["Form süresi doldu; yeniden deneyin"], username)
        db: WebDb = app.state.webdb
        if not authenticate(db, username, password, app.state.now()):
            return login_page(request, 401, [LOGIN_ERROR], username)
        old = request.cookies.get(SESSION_COOKIE)
        if old:
            db.delete_session(old)
        token, _ = db.create_session(username, app.state.now())
        db.record_login(username, app.state.now())
        db.audit(username, "login")
        user = db.get_user(username)
        response = RedirectResponse("/password" if user and user.must_change else "/",
                                    status_code=303)
        _set_cookie(request, response, SESSION_COOKIE, token)
        _delete_cookie(request, response, LOGIN_CSRF_COOKIE)
        return response

    @app.post("/logout")
    def logout(request: Request, user: str = Depends(require_csrf)):
        app.state.flash.pop(_flash_key(request))
        app.state.webdb.delete_session(request.cookies[SESSION_COOKIE])
        app.state.webdb.audit(user, "logout")
        response = RedirectResponse("/login", status_code=303)
        _delete_cookie(request, response, SESSION_COOKIE)
        return response

    # --- görüntüleme ---

    @app.get("/")
    def dashboard_page(request: Request, user: str = Depends(require_user)):
        try:
            sdk = app.state.rfcsdk.get()
        except Exception as exc:  # SDK denetimi Dashboard'u düşürmesin
            sdk = rfcsdk.failure(exc)
        ctx = dashboard.collect(paths, app.state.store, app.state.webdb, sdk)
        key = _flash_key(request)
        faz = request.query_params.get("faz")
        ctx.update(title="Dashboard", type_names=cl.TYPE_NAMES,
                   default_sdk_home=str(rfcsdk.DEFAULT_HOME),
                   open_phase=faz if faz in PHASES else None,
                   catalog_locked=bool(open_runs_all(paths)),
                   notices=app.state.notice.pop(key), warnings=app.state.caution.pop(key),
                   errors=app.state.flash.pop(key))
        return _render(request, "dashboard.html", ctx)

    @app.get("/runs")
    def runs(request: Request, user: str = Depends(require_user)):
        db: WebDb = app.state.webdb
        items = [{"run": r, "starter": _starter(db, r.id)} for r in app.state.store.list_runs()]
        return _render(request, "runs.html", {"title": "Çalıştırmalar", "runs": items,
                                              "sids": list_sids(paths),
                                              "errors": app.state.flash.pop(_flash_key(request))})

    @app.get("/plan/{sid}")
    def plan(request: Request, sid: str, user: str = Depends(require_user)):
        try:
            system = load_system_for(paths, sid)
        except ServiceError:
            raise HTTPException(404, f"Sistem bulunamadı: {sid}") from None
        catalog, catalog_error = load_catalog_safe(paths)
        errors, entries = [], []
        if catalog_error:
            errors.append(f"Katalog yüklenemedi: {catalog_error}")
        else:
            try:
                # Depoya ve sisteme dokunmaz: store yok, runner çağrılırsa hata verir.
                engine = Engine(None, system, catalog, NoConnection(), paths.data, HANDLERS)
                entries = engine.plan()
            except (EngineError, ServiceError) as exc:
                errors.append(f"Komut dökümü çıkarılamadı: {exc}")
        return _render(request, "plan.html", {
            "title": f"Komut dökümü: {system.sid}", "sid": system.sid, "errors": errors,
            "entries": entries, "titles": {s.id: s.title for s in catalog},
            "disabled": [s for s in catalog if not s.enabled]})

    @app.get("/runs/{run_id}")
    def run_page(request: Request, run_id: int, user: str = Depends(require_user)):
        ctx = _run_context(request, run_id)
        ctx["title"] = f"Çalıştırma {run_id}"
        ctx["errors"] = app.state.flash.pop(_flash_key(request))
        return _render(request, "run.html", ctx)

    @app.get("/runs/{run_id}/steps")
    def run_steps(request: Request, run_id: int, user: str = Depends(require_user_polling)):
        # oob: yoklama yanıtı hata bandı bölgesini (#run-alerts) de günceller.
        return _render(request, "_steps.html", {**_run_context(request, run_id), "oob": True})

    @app.get("/runs/{run_id}/diff/{step_id}")
    def diff_page(request: Request, run_id: int, step_id: str,
                  user: str = Depends(require_user)):
        run = _get_run(app.state.store, run_id)
        if not ID_RE.fullmatch(step_id) or step_id not in {
                r.step_id for r in app.state.store.steps(run.id)}:
            raise HTTPException(404, f"Adım bulunamadı: {step_id}")
        catalog, _ = load_catalog_safe(paths)
        step_title = {s.id: s.title for s in catalog}.get(step_id, step_id)
        errors, tables = [], None
        try:
            diff = read_diff(paths, run.id, step_id)
            tables = None if diff is None else _diff_tables(diff)
        except ServiceError as exc:
            errors.append(str(exc))
        return _render(request, "diff.html", {
            "title": f"Fark: {step_title}", "run": run, "step_id": step_id,
            "step_title": step_title, "tables": tables, "errors": errors})

    @app.get("/runs/{run_id}/report")
    def report(request: Request, run_id: int, user: str = Depends(require_user)):
        ctx = _run_context(request, run_id)
        run, rows = ctx["run"], ctx["rows"]
        diffs = []
        for step_id in sorted(ctx["diff_steps"], key=[r.step_id for r in rows].index):
            try:
                tables = [t for t in _diff_tables(read_diff(paths, run.id, step_id) or {})
                          if t["changed_count"] or t["removed"]["rows"] or t["added"]["rows"]]
                if tables:
                    diffs.append({"step_id": step_id, "tables": tables, "error": None})
            except ServiceError as exc:
                diffs.append({"step_id": step_id, "tables": [], "error": str(exc)})
        finished = [r.finished_at for r in rows if r.finished_at]
        ctx.update({
            "title": f"Teslim raporu: Çalıştırma {run.id}",
            "starter": _starter(app.state.webdb, run.id),
            "finished_at": max(finished) if run.state == "DONE" and finished else None,
            "skipped": [r for r in rows if r.status == "skipped"],
            "diffs": diffs,
            "audit": list(reversed(app.state.webdb.audit_rows(run.id, limit=_AUDIT_LIMIT))),
            "generated_at": app.state.now().isoformat(),
        })
        return _render(request, "report.html", ctx)

    @app.get("/runs/{run_id}/audit")
    def audit(request: Request, run_id: int, user: str = Depends(require_user)):
        run = _get_run(app.state.store, run_id)
        return _render(request, "audit.html", {
            "title": f"İşlem kaydı: Çalıştırma {run.id}", "run": run,
            "audit": app.state.webdb.audit_rows(run.id, limit=_AUDIT_LIMIT)})

    # --- işlemler ---

    def back(run_id: int) -> RedirectResponse:
        return RedirectResponse(f"/runs/{run_id}", status_code=303)

    def flash(request: Request, message: str) -> None:
        app.state.flash.add(_flash_key(request), message)

    def checked_step(run_id: int, step: str, phase: str) -> RunRow:
        """Bir şeye dokunmadan önce: çalıştırma var mı, adım ve faz geçerli mi (yoksa 404)."""
        run = _get_run(app.state.store, run_id)
        if not ID_RE.fullmatch(step) or phase not in PHASES:
            raise HTTPException(404, f"Adım bulunamadı: {step} ({phase})")
        return run

    def engine_action(request: Request, run: RunRow, user: str, action: str, detail: str,
                      call: Callable[[Engine], None]) -> RedirectResponse:
        """Senkron motor işlemi; hata 500 değil, tek kullanımlık bant. Başarıda işlem kaydı."""
        if app.state.worker.is_running(run.id):
            flash(request, LOCKED)
            return back(run.id)
        try:
            call(build_engine(paths, run.sid))
        except (EngineError, ServiceError) as exc:
            flash(request, str(exc))
            return back(run.id)
        app.state.webdb.audit(user, action, run.id, detail)
        return back(run.id)

    @app.post("/runs")
    def start(request: Request, sid: str = Form(""), user: str = Depends(require_csrf)):
        try:
            run_id = build_engine(paths, sid).start()
        except (EngineError, ServiceError) as exc:
            flash(request, f"Çalıştırma başlatılamadı: {exc}")
            return RedirectResponse("/runs", status_code=303)
        app.state.webdb.audit(user, "start", run_id, sid)
        return back(run_id)

    @app.post("/runs/{run_id}/advance")
    def advance(request: Request, run_id: int, user: str = Depends(require_csrf)):
        run = _get_run(app.state.store, run_id)
        if run.state not in ADVANCEABLE:
            flash(request, f"Bu durumda ilerletilemez: {STATE_NAMES.get(run.state, run.state)}")
        elif not app.state.worker.advance(run.id, user):
            flash(request, LOCKED)
        return back(run.id)

    @app.post("/runs/{run_id}/confirm-restore")
    def confirm_restore(request: Request, run_id: int, sid_confirm: str = Form(""),
                        user: str = Depends(require_csrf)):
        run = _get_run(app.state.store, run_id)
        if sid_confirm != run.sid:
            app.state.webdb.audit(user, "confirm_restore_rejected", run.id, sid_confirm[:50])
            flash(request, f"SID eşleşmiyor: onaylamak için {run.sid} yazın")
            return back(run.id)
        return engine_action(request, run, user, "confirm_restore", run.sid,
                             lambda e: e.confirm_restore(run.id))

    @app.post("/runs/{run_id}/steps/{step}/{phase}/done")
    def done(request: Request, run_id: int, step: str, phase: str, note: str = Form(""),
             user: str = Depends(require_csrf)):
        run = checked_step(run_id, step, phase)
        note = note.strip()
        detail = f"{step} ({phase})" + (f": {note}" if note else "")
        return engine_action(request, run, user, "done", detail,
                             lambda e: e.confirm_manual(run.id, step, phase, note))

    @app.post("/runs/{run_id}/steps/{step}/{phase}/retry")
    def retry(request: Request, run_id: int, step: str, phase: str,
              user: str = Depends(require_csrf)):
        run = checked_step(run_id, step, phase)
        return engine_action(request, run, user, "retry", f"{step} ({phase})",
                             lambda e: e.retry(run.id, step, phase))

    @app.post("/runs/{run_id}/steps/{step}/{phase}/skip")
    def skip(request: Request, run_id: int, step: str, phase: str, reason: str = Form(""),
             user: str = Depends(require_csrf)):
        run = checked_step(run_id, step, phase)
        reason = reason.strip()
        if not reason:
            flash(request, f"{step}: atlamak için gerekçe yazın")
            return back(run.id)
        row = next((r for r in app.state.store.steps(run.id, phase) if r.step_id == step), None)
        if row and row.status == "pending" and phase != CURRENT_PHASE.get(run.state):
            flash(request, f"{step}: sırası gelmemiş adım atlanamaz")
            return back(run.id)
        return engine_action(request, run, user, "skip", f"{step} ({phase}): {reason}",
                             lambda e: e.skip(run.id, step, phase, reason))

    # --- sistemler ---

    def system_page(request: Request, *, mode: str, values: dict, errors: dict | None = None,
                    sid: str | None = None, status_code: int = 200, extra: dict | None = None
                    ) -> Response:
        title = "Sistem ekle" if mode == "new" else f"Sistem: {sid}"
        ctx = {"title": title, "mode": mode, "sid": sid, "values": values,
               "field_errors": errors or {}, "labels": FIELD_LABELS, "form_fields": FORM_FIELDS,
               "editable_while_open": EDITABLE_WHILE_OPEN,
               "notices": app.state.notice.pop(_flash_key(request)),
               "errors": (["Kaydedilmedi: işaretli alanları düzeltin"] if errors else [])
               + app.state.flash.pop(_flash_key(request))}
        if mode == "edit":
            ctx.update(open_runs=open_runs(paths, sid), conn=connection_state(sid), result=None,
                       fetched_fp=None, hana={"db_user": "", "hostport": ""})
            change = host_change(sid)
            if change:
                ctx["warnings"] = [
                    f"Host son 24 saatte değiştirildi: {change.user}, {_fmt_time(change.at)}. "
                    "Parola girmeden önce bağlanılacak sunucuyu doğrulayın; eski sunucudaki "
                    "authorized_keys satırı elle silinmeli."]
        ctx.update(extra or {})
        return _render(request, "system_form.html", ctx, status_code=status_code)

    def host_change(sid: str):
        """Son 24 saatte bu sistemin host'unu değiştiren en yeni system_edit kaydı (yoksa None)."""
        since = app.state.now() - HOST_CHANGE_WINDOW
        for a in app.state.webdb.audit_rows(limit=_AUDIT_LIMIT):
            if a.action != "system_edit":
                continue
            try:
                if datetime.fromisoformat(a.at) < since:
                    return None  # kayıtlar yeniden eskiye
            except ValueError:
                continue
            m = _EDIT_DETAIL_RE.match(a.detail)
            if m and m.group(2) == sid and "host" in m.group(3).split(", "):
                return a
        return None

    def form_values(form) -> dict:
        return clean_form({k: v for k, v in form.items() if isinstance(v, str)})

    @app.get("/systems")
    def systems(request: Request, user: str = Depends(require_user)):
        items, errors = [], []
        for sid in list_sids(paths):
            try:
                items.append(load_system_for(paths, sid))
            except ServiceError as exc:
                errors.append(f"{sid}: {exc}")
        return _render(request, "systems.html", {
            "title": "Sistemler", "systems": items, "errors": errors,
            "notices": app.state.notice.pop(_flash_key(request))})

    @app.get("/systems/new")
    def system_new(request: Request, user: str = Depends(require_user)):
        return system_page(request, mode="new", values={k: "" for k in FORM_FIELDS})

    @app.post("/systems/new")
    async def system_add(request: Request, user: str = Depends(require_csrf)):
        values = form_values(await request.form())
        try:
            system = add_system(paths, values)
        except SystemFormError as exc:
            return system_page(request, mode="new", values=values, errors=exc.errors,
                               status_code=422)
        app.state.webdb.audit(user, "system_add", None,
                              f"{system.sid}: {', '.join(FORM_FIELDS)}")
        app.state.notice.add(_flash_key(request), f"Sistem eklendi: {system.sid}")
        return RedirectResponse(f"/systems/{system.sid}", status_code=303)

    def existing_system(sid: str) -> System:
        try:
            return load_system_for(paths, sid)
        except ServiceError:
            raise HTTPException(404, f"Sistem bulunamadı: {sid}") from None

    @app.get("/systems/{sid}")
    def system_edit(request: Request, sid: str, user: str = Depends(require_user)):
        system = existing_system(sid)
        return system_page(request, mode="edit", sid=system.sid,
                           values=form_from_system(system))

    @app.post("/systems/{sid}")
    async def system_update(request: Request, sid: str, user: str = Depends(require_csrf)):
        system = existing_system(sid)
        values = form_values(await request.form())
        try:
            new, changed = update_system(paths, system.sid, values)
        except LookupError:
            raise HTTPException(404, f"Sistem bulunamadı: {sid}") from None
        except SystemFormError as exc:
            return system_page(request, mode="edit", sid=system.sid, values=values,
                               errors=exc.errors, status_code=422)
        detail = f"{system.sid}: {', '.join(changed) or 'değişiklik yok'}"
        if new.sid != system.sid:
            detail = f"{system.sid} -> {new.sid}: {', '.join(changed)}"
        app.state.webdb.audit(user, "system_edit", None, detail)
        app.state.notice.add(_flash_key(request), f"Kaydedildi: {new.sid}")
        if new.host != system.host:
            forget_host(system.host)
            app.state.notice.add(_flash_key(request), (
                f"Host değişti ({system.host} -> {new.host}): yeni sunucunun parmak izini "
                f"onaylayın; eski sunucudaki ({system.host}) authorized_keys satırı elle "
                "silinmeli."))
        return RedirectResponse(f"/systems/{new.sid}", status_code=303)

    # --- katalog ---

    def catalog_state(exclude: str | None = None) -> dict:
        """Katalog ekranının verisi: sürüm + yerel katman, kilit, açılamama nedenleri."""
        errors: list[str] = []
        try:
            base = load_catalog(Path(paths.catalog))
        except CatalogError as exc:
            base = []
            errors.append(f"Sürüm kataloğu yüklenemedi: {exc}")
        try:
            local = cl.read_local(paths.local_catalog)
        except CatalogError as exc:
            local = cl.EMPTY
            errors.append(str(exc))
        merged = cl.merge(base, local)
        try:
            check_dependencies(merged.steps)
        except CatalogError as exc:
            errors.append(f"Birleşik katalog geçersiz: {exc}")
        rows = [{"step": s, "source": merged.sources[s.id],
                 "block": None if s.enabled else cl.enable_block(s, merged.sources[s.id])}
                for s in merged.steps]
        return {
            "groups": [(ph, [r for r in rows if ph in r["step"].phases]) for ph in PHASES],
            "after_options": [(ph, [s for s in merged.steps if s.enabled and ph in s.phases
                                    and s.id != exclude]) for ph in PHASES],
            "stale": merged.stale, "local": local, "lock_runs": open_runs_all(paths),
            "type_names": cl.TYPE_NAMES, "source_names": cl.SOURCE_NAMES,
            "catalog_phases": PHASES,
            "catalog_errors": errors}

    def catalog_page(request: Request, *, values: dict | None = None, errors: dict | None = None,
                     problems: list[str] | None = None, status_code: int = 200) -> Response:
        ctx = catalog_state()
        key = _flash_key(request)
        ctx.update(title="Katalog",
                   values=values or {"title": "", "phase": "post", "after": "",
                                     "instructions": ""},
                   field_errors=errors or {}, notices=app.state.notice.pop(key),
                   warnings=app.state.caution.pop(key),
                   errors=ctx["catalog_errors"] + (problems or [])
                   + (["Eklenmedi: işaretli alanları düzeltin"] if errors else []))
        return _render(request, "catalog.html", ctx, status_code=status_code)

    def local_step_page(request: Request, step: cl.LocalStep, *, values: dict | None = None,
                        errors: dict | None = None, problems: list[str] | None = None,
                        status_code: int = 200) -> Response:
        ctx = catalog_state(exclude=step.id)
        ctx.update(title=f"Yerel adım: {step.title}", step=step,
                   values=values or {"title": step.title, "phase": step.phase,
                                     "after": step.after or "",
                                     "instructions": step.instructions},
                   field_errors=errors or {},
                   errors=ctx["catalog_errors"] + (problems or [])
                   + (["Kaydedilmedi: işaretli alanları düzeltin"] if errors else []))
        return _render(request, "catalog_step.html", ctx, status_code=status_code)

    def catalog_done(request: Request, user: str, action: str, detail: str, notice: str,
                     warnings: list[str] = (), to: str = "/catalog") -> RedirectResponse:
        app.state.webdb.audit(user, action, None, detail)
        app.state.notice.add(_flash_key(request), notice)
        for w in warnings:
            app.state.caution.add(_flash_key(request), w)
        return RedirectResponse(to, status_code=303)

    def existing_local(step_id: str) -> cl.LocalStep:
        try:
            if not ID_RE.fullmatch(step_id):
                raise LookupError(step_id)
            return cl.local_step(cl.read_local(paths.local_catalog), step_id)
        except (LookupError, CatalogError):
            raise HTTPException(404, f"Yerel adım bulunamadı: {step_id}") from None

    def catalog_values(form) -> dict:
        return cl.clean_form({k: v for k, v in form.items() if isinstance(v, str)})

    @app.get("/catalog")
    def catalog(request: Request, user: str = Depends(require_user)):
        return catalog_page(request)

    @app.post("/catalog/steps/{step_id}/{action}")
    async def catalog_toggle(request: Request, step_id: str, action: str,
                             user: str = Depends(require_csrf)):
        if action not in ("enable", "disable") or not ID_RE.fullmatch(step_id):
            raise HTTPException(404, f"Adım bulunamadı: {step_id}")
        on = action == "enable"
        form = await request.form()
        # Dönüş yalnızca iki sabit hedeften biri (açık yönlendirme yok): Katalog ya da Dashboard;
        # Dashboard'da faz bilinen bir fazsa o faz açık gelir ve karta gidilir.
        back = None
        if form.get("donus") == "dashboard":
            faz = form.get("faz")
            back = f"/?faz={faz}#step-{faz}-{step_id}" if faz in PHASES else "/"
        try:
            warnings = edit_local_catalog(paths, lambda b, d: cl.set_enabled(b, d, step_id, on))
        except LookupError:
            raise HTTPException(404, f"Adım bulunamadı: {step_id}") from None
        except CatalogLocked as exc:
            if back:
                app.state.flash.add(_flash_key(request), str(exc))
                return RedirectResponse(back, status_code=303)
            return catalog_page(request, problems=[str(exc)], status_code=409)
        except (cl.CatalogEditError, CatalogError) as exc:
            if back:
                app.state.flash.add(_flash_key(request), str(exc))
                return RedirectResponse(back, status_code=303)
            return catalog_page(request, problems=[str(exc)], status_code=422)
        return catalog_done(request, user, f"catalog_{action}", step_id,
                            f"{'Açıldı' if on else 'Kapatıldı'}: {step_id}", warnings,
                            to=back or "/catalog")

    @app.post("/catalog/local")
    async def catalog_add(request: Request, user: str = Depends(require_csrf)):
        values = catalog_values(await request.form())
        try:
            step = edit_local_catalog(paths, lambda b, d: cl.add_step(b, d, values))
        except CatalogLocked as exc:
            return catalog_page(request, values=values, problems=[str(exc)], status_code=409)
        except cl.CatalogFormError as exc:
            return catalog_page(request, values=values, errors=exc.errors, status_code=422)
        except CatalogError as exc:
            return catalog_page(request, values=values, problems=[str(exc)], status_code=422)
        return catalog_done(request, user, "catalog_add", step.id, f"Elle adım eklendi: {step.id}")

    @app.get("/catalog/local/{step_id}")
    def catalog_local_page(request: Request, step_id: str, user: str = Depends(require_user)):
        return local_step_page(request, existing_local(step_id))

    @app.post("/catalog/local/{step_id}")
    async def catalog_edit(request: Request, step_id: str, user: str = Depends(require_csrf)):
        step = existing_local(step_id)
        values = catalog_values(await request.form())

        def change(base, data):
            return cl.update_step(base, data, step.id, values), None
        try:
            edit_local_catalog(paths, change)
        except LookupError:
            raise HTTPException(404, f"Yerel adım bulunamadı: {step_id}") from None
        except CatalogLocked as exc:
            return local_step_page(request, step, values=values, problems=[str(exc)],
                                   status_code=409)
        except cl.CatalogFormError as exc:
            return local_step_page(request, step, values=values, errors=exc.errors,
                                   status_code=422)
        except CatalogError as exc:
            return local_step_page(request, step, values=values, problems=[str(exc)],
                                   status_code=422)
        return catalog_done(request, user, "catalog_edit", step.id, f"Kaydedildi: {step.id}")

    @app.post("/catalog/local/{step_id}/delete")
    def catalog_delete(request: Request, step_id: str, user: str = Depends(require_csrf)):
        step = existing_local(step_id)
        try:
            edit_local_catalog(paths, lambda b, d: (cl.delete_step(d, step.id), None))
        except LookupError:
            raise HTTPException(404, f"Yerel adım bulunamadı: {step_id}") from None
        except CatalogLocked as exc:
            return local_step_page(request, step, problems=[str(exc)], status_code=409)
        except CatalogError as exc:
            return local_step_page(request, step, problems=[str(exc)], status_code=422)
        return catalog_done(request, user, "catalog_delete", step.id, f"Silindi: {step.id}")

    @app.post("/catalog/stale/clear")
    def catalog_clear(request: Request, user: str = Depends(require_csrf)):
        def change(base, data):
            return cl.clear_stale(base, data), [x.id for x in cl.merge(base, data).stale]
        try:
            ids = edit_local_catalog(paths, change)
        except CatalogLocked as exc:
            return catalog_page(request, problems=[str(exc)], status_code=409)
        except CatalogError as exc:
            return catalog_page(request, problems=[str(exc)], status_code=422)
        return catalog_done(request, user, "catalog_clear", ", ".join(ids) or "-",
                            f"Temizlendi: {', '.join(ids) or 'kayıt yok'}")

    # --- yönetim: kullanıcılar ve parola ---

    def form_strs(form) -> dict:
        return {k: v for k, v in form.items() if isinstance(v, str)}

    def users_page(request: Request, *, values: dict | None = None,
                   errors: dict | None = None, problems: list[str] | None = None,
                   status_code: int = 200) -> Response:
        now = app.state.now()
        key = _flash_key(request)
        rows = [{"u": u, "status": users.status(u, now)} for u in app.state.webdb.list_users()]
        return _render(request, "admin_users.html", {
            "title": "Kullanıcılar", "rows": rows, "status_names": users.STATUS_NAMES,
            "values": values or {"name": ""}, "field_errors": errors or {},
            "min_password": users.MIN_PASSWORD, "name_rule": users.NAME_RULE,
            "notices": app.state.notice.pop(key),
            "errors": (problems or []) + app.state.flash.pop(key)
            + (["Eklenmedi: işaretli alanları düzeltin"] if errors else [])},
            status_code=status_code)

    def existing_user(name: str):
        u = app.state.webdb.get_user(name) if users.USER_RE.fullmatch(name) else None
        if u is None:
            raise HTTPException(404, f"Kullanıcı bulunamadı: {name}")
        return u

    def user_page(request: Request, name: str, *, errors: dict | None = None,
                  problems: list[str] | None = None, status_code: int = 200) -> Response:
        u = existing_user(name)
        key = _flash_key(request)
        return _render(request, "admin_user.html", {
            "title": f"Kullanıcı: {u.name}", "u": u,
            "status": users.status(u, app.state.now()), "status_names": users.STATUS_NAMES,
            "field_errors": errors or {}, "min_password": users.MIN_PASSWORD,
            "notices": app.state.notice.pop(key),
            "errors": (problems or []) + app.state.flash.pop(key)
            + (["Kaydedilmedi: işaretli alanları düzeltin"] if errors else [])},
            status_code=status_code)

    def user_done(request: Request, actor: str, action: str, name: str, notice: str,
                  to: str | None = None) -> RedirectResponse:
        app.state.webdb.audit(actor, action, None, name)
        app.state.notice.add(_flash_key(request), notice)
        return RedirectResponse(to or f"/admin/users/{name}", status_code=303)

    @app.get("/admin")
    def admin(request: Request, user: str = Depends(require_user)):
        return RedirectResponse("/admin/users", status_code=303)

    @app.get("/admin/users")
    def admin_users(request: Request, user: str = Depends(require_user)):
        return users_page(request)

    @app.post("/admin/users")
    async def admin_user_add(request: Request, user: str = Depends(require_csrf)):
        form = form_strs(await request.form())
        name = form.get("name", "").strip()
        try:
            users.add_user(app.state.webdb, name, form.get("password", ""),
                           form.get("password2", ""), app.state.now())
        except users.FormError as exc:
            return users_page(request, values={"name": name}, errors=exc.errors,
                              status_code=422)
        return user_done(request, user, "user_add", name,
                         f"Kullanıcı eklendi: {name} (ilk girişte parolasını değiştirecek)",
                         to="/admin/users")

    @app.get("/admin/users/{name}")
    def admin_user(request: Request, name: str, user: str = Depends(require_user)):
        return user_page(request, name)

    @app.post("/admin/users/{name}/reset")
    async def admin_user_reset(request: Request, name: str, user: str = Depends(require_csrf)):
        existing_user(name)
        form = form_strs(await request.form())
        try:
            users.reset_password(app.state.webdb, user, name, form.get("password", ""),
                                 form.get("password2", ""))
        except users.FormError as exc:
            return user_page(request, name, errors=exc.errors, status_code=422)
        except users.UserError as exc:
            return user_page(request, name, problems=[str(exc)], status_code=409)
        return user_done(request, user, "user_reset", name,
                         f"Parola sıfırlandı: {name}; oturumları kapatıldı, ilk girişte "
                         "değiştirecek")

    @app.post("/admin/users/{name}/{action}")
    def admin_user_action(request: Request, name: str, action: str,
                          user: str = Depends(require_csrf)):
        if action not in ("disable", "enable", "unlock"):
            raise HTTPException(404, "Sayfa bulunamadı")
        existing_user(name)
        try:
            if action == "unlock":
                users.unlock(app.state.webdb, name)
            else:
                users.set_active(app.state.webdb, user, name, action == "enable")
        except users.UserError as exc:
            return user_page(request, name, problems=[str(exc)], status_code=409)
        notice = {"disable": f"Kapatıldı: {name}; oturumları kapatıldı",
                  "enable": f"Açıldı: {name}", "unlock": f"Kilit açıldı: {name}"}[action]
        return user_done(request, user, f"user_{action}", name, notice)

    def password_page(request: Request, *, errors: dict | None = None,
                      status_code: int = 200) -> Response:
        return _render(request, "password.html", {
            "title": "Parolamı değiştir", "field_errors": errors or {},
            "min_password": users.MIN_PASSWORD,
            "notices": app.state.notice.pop(_flash_key(request)),
            "errors": ["Değiştirilmedi: işaretli alanları düzeltin"] if errors else []},
            status_code=status_code)

    @app.get("/password")
    def password_get(request: Request, user: str = Depends(require_user)):
        return password_page(request)

    @app.post("/password")
    async def password_post(request: Request, user: str = Depends(require_csrf)):
        form = form_strs(await request.form())
        try:
            token, _ = users.change_password(app.state.webdb, user, form.get("current", ""),
                                             form.get("new", ""), form.get("new2", ""),
                                             app.state.now())
        except users.FormError as exc:
            return password_page(request, errors=exc.errors, status_code=422)
        app.state.flash.pop(_flash_key(request))
        app.state.webdb.audit(user, "password_change", None, user)
        response = RedirectResponse("/", status_code=303)
        _set_cookie(request, response, SESSION_COOKIE, token)
        new_key = hashlib.sha256(token.encode()).hexdigest()
        app.state.notice.add(new_key, "Parolanız değiştirildi; diğer oturumlarınız kapatıldı")
        return response

    # --- yönetim: güncelleme ---

    def update_page(request: Request, *, errors: dict | None = None,
                    problems: list[str] | None = None, sha: str = "",
                    status_code: int = 200) -> Response:
        collect_update_result()
        try:
            d = upd.updates_dir(paths.data)
            pend, last = upd.pending(d), upd.last_result(d)
        except (OSError, upd.UploadError) as exc:
            pend, last = None, None
            problems = (problems or []) + [f"Güncelleme dizini okunamadı: {exc}"]
        key = _flash_key(request)
        return _render(request, "admin_update.html", {
            "title": "Güncelleme", "available": upd.available(app.state.update_conf),
            "version": get_version(),
            "previous": upd.previous_version(app.state.install_prefix),
            "pending": pend, "last": last, "statuses": upd.STATUSES,
            "open_runs": open_runs_all(paths),
            "max_mb": app.state.update_max_size // (1024 * 1024),
            "sha": sha, "field_errors": errors or {},
            "notices": app.state.notice.pop(key),
            "errors": (problems or []) + app.state.flash.pop(key)
            + (["Yüklenmedi: işaretli alanları düzeltin"] if errors else [])},
            status_code=status_code)

    @app.get("/admin/update")
    def admin_update(request: Request, user: str = Depends(require_user)):
        return update_page(request)

    @app.post("/admin/update")
    async def admin_update_post(request: Request, user: str = Depends(require_user)):
        """Çok parçalı gövde akışla okunur (`update_request.receive`); CSRF belirteci formda
        dosyadan önce gelir ve dosya yazılmadan önce denetlenir."""
        if not upd.available(app.state.update_conf):
            return update_page(request, problems=["Arayüzden güncelleme bu kurulumda kapalı "
                                                  "(install.sh --web-update)"], status_code=409)
        max_size = app.state.update_max_size
        try:
            declared = int(request.headers.get("content-length", "0"))
        except ValueError:
            declared = 0
        if declared > max_size + upd.CHUNK_OVERHEAD:
            return update_page(request, problems=[f"Paket çok büyük (en çok "
                                                  f"{max_size // (1024 * 1024)} MB)"],
                               status_code=413)
        if not app.state.update_lock.acquire(blocking=False):
            return update_page(request, problems=["Başka bir yükleme sürüyor"], status_code=409)
        sha = ""
        try:
            d = upd.updates_dir(paths.data)

            async def before_file(fields: dict) -> None:
                nonlocal sha
                if not _same(fields.get("csrf"), request.state.csrf):
                    raise upd.UploadError("Güvenlik belirteci geçersiz; sayfayı yenileyip "
                                          "yeniden deneyin", 403)
                sha = fields.get("sha256", "")
                if upd.normalize_sha(sha) is None:
                    raise upd.UploadError("sha256 özeti 64 onaltılık karakter olmalı", 422,
                                          "sha256")
                if upd.pending(d):
                    raise upd.UploadError("Bekleyen bir güncelleme isteği var; sonucunu "
                                          "bekleyin", 409)
                if open_runs_all(paths):
                    raise upd.UploadError("Süren çalıştırma var; tamamlanınca yeniden "
                                          "deneyin", 409)
                problem = await run_in_threadpool(users.verify_current, app.state.webdb, user,
                                                  fields.get("password", ""), app.state.now())
                if problem:
                    raise upd.UploadError(problem.replace("Mevcut parola", "Parola"), 422,
                                          "password")

            upload = await upd.receive(request.stream(), request.headers.get("content-type", ""),
                                       d, before_file, max_size,
                                       app.state.update_time_limit)
            sha = upd.normalize_sha(upload.fields.get("sha256", "")) or ""
            upd.place_request(d, upload, sha, user, app.state.now())
        except upd.UploadError as exc:
            errors = {exc.field: str(exc)} if exc.field else None
            return update_page(request, errors=errors,
                               problems=None if errors else [str(exc)],
                               sha=sha if exc.field != "sha256" else sha[:80],
                               status_code=exc.status)
        finally:
            app.state.update_lock.release()
        app.state.webdb.audit(user, "update_request", None, sha)
        app.state.notice.add(_flash_key(request), "Güncelleme istendi: paket doğrulandı ve "
                             "kuruluma bırakıldı. Servis birkaç dakika kapanıp açılabilir; "
                             "sonucu bu sayfada görürsünüz.")
        return RedirectResponse("/admin/update", status_code=303)

    # --- bağlantı kurulumu ---

    def forget_host(host: str) -> None:
        """Host değişince eski host'un onayı silinir; başka bir sistem aynı host'u
        kullanıyorsa onun onayı korunur."""
        for other in list_sids(paths):
            try:
                if load_system_for(paths, other).host == host:
                    return
            except ServiceError:
                continue
        app.state.connector.forget(host)

    def attempt(user: str, system: System, action: str, call: Callable,
                ok_detail: str | Callable = ""):
        """Bağlantı işlemi: hız sınırı, sonra çağrı; başarı da hata da işlem kaydına yazılır
        (kullanıcı, SID, host, sonuç; parola yok). Döner: (değer, hata, durum kodu)."""
        who = f"{system.sid} {system.host}"
        if not app.state.limiter.allow(user, app.state.now()):
            app.state.webdb.audit(user, f"{action}_error", None, f"{who}: hata: hız sınırı")
            return None, ConnectError(RATE_LIMITED), 429
        try:
            value = call()
        except ConnectError as exc:
            app.state.webdb.audit(user, f"{action}_error", None, f"{who}: hata: {exc}")
            return None, exc, 200
        detail = ok_detail(value) if callable(ok_detail) else ok_detail
        app.state.webdb.audit(user, action, None, detail or f"{who}: tamam")
        return value, None, 200

    def connection_state(sid: str) -> dict:
        c: Connector = app.state.connector
        try:
            system = load_system_for(paths, sid)
        except ServiceError:
            return {}
        key = c.key_path(sid)
        return {"host": system.host, "known_fp": c.known_fingerprint(system.host),
                "key_exists": key.exists(), "key_path": str(key),
                "inventory_key_differs": system.ssh_key != str(key),
                "hdb_key": system.hdb_key}

    def connect_page(request: Request, system: System, result: dict,
                     status_code: int = 200) -> Response:
        hana = {"db_user": "", "hostport": "", **result.pop("hana", {})}
        return system_page(request, mode="edit", sid=system.sid,
                           values=form_from_system(system), status_code=status_code,
                           extra={"result": result, "hana": hana,
                                  "fetched_fp": result.pop("fetched_fp", None)})

    @app.post("/systems/{sid}/fingerprint")
    def fingerprint_fetch(request: Request, sid: str, user: str = Depends(require_csrf)):
        system = existing_system(sid)
        c: Connector = app.state.connector
        fp, err, code = attempt(user, system, "fingerprint_fetch",
                                lambda: c.fetch_fingerprint(system.host))
        if err:
            return connect_page(request, system, {"action": "fp", "ok": False,
                                                  "message": str(err)}, status_code=code)
        known = c.known_fingerprint(system.host)
        if known == fp:
            return connect_page(request, system, {
                "action": "fp", "ok": True,
                "message": f"Parmak izi değişmedi: {fp}"})
        if c.is_known(system.host):
            return connect_page(request, system, {
                "action": "fp", "ok": False, "changed": {"old": known or UNREADABLE, "new": fp},
                "message": "Sunucu anahtarı değişti: sunucunun verdiği parmak izi kayıtlı "
                           "olandan farklı. Sunucu yöneticisiyle doğrulamadan değiştirmeyin."})
        return connect_page(request, system, {"action": "fp", "ok": True, "fetched_fp": fp,
                                              "message": "Parmak izi getirildi; sunucu "
                                              "yöneticisinden aldığınız değerle karşılaştırın"})

    @app.post("/systems/{sid}/fingerprint/confirm")
    def fingerprint_confirm(request: Request, sid: str, fingerprint: str = Form(""),
                            user: str = Depends(require_csrf)):
        system = existing_system(sid)
        _, err, code = attempt(
            user, system, "known_host_add",
            lambda: app.state.connector.confirm_fingerprint(system.host, fingerprint),
            f"{system.sid} {system.host}: tamam ({fingerprint})")
        if err:
            return connect_page(request, system, {"action": "fp", "ok": False,
                                                  "message": str(err)}, status_code=code)
        app.state.notice.add(_flash_key(request), f"Parmak izi onaylandı: {system.host}")
        return RedirectResponse(f"/systems/{system.sid}", status_code=303)

    @app.post("/systems/{sid}/fingerprint/replace")
    def fingerprint_replace(request: Request, sid: str, fingerprint: str = Form(""),
                            old_fingerprint: str = Form(""), user: str = Depends(require_csrf)):
        system = existing_system(sid)
        _, err, code = attempt(
            user, system, "known_host_replace",
            lambda: app.state.connector.replace_fingerprint(system.host, fingerprint,
                                                            old_fingerprint),
            f"{system.sid} {system.host}: {old_fingerprint} -> {fingerprint}")
        if err:
            return connect_page(request, system, {"action": "fp", "ok": False,
                                                  "message": str(err)}, status_code=code)
        app.state.notice.add(_flash_key(request),
                             f"Sunucu anahtarı değiştirildi: {system.host} ({fingerprint})")
        return RedirectResponse(f"/systems/{system.sid}", status_code=303)

    @app.post("/systems/{sid}/ssh-key")
    def ssh_key(request: Request, sid: str, password: str = Form(""),
                user: str = Depends(require_csrf)):
        system = existing_system(sid)
        _, err, code = attempt(user, system, "ssh_key_install",
                               lambda: app.state.connector.install_key(system, password))
        if err:
            return connect_page(request, system, {"action": "ssh", "ok": False,
                                                  "message": str(err)}, status_code=code)
        return connect_page(request, system, {
            "action": "ssh", "ok": True,
            "message": "SSH anahtarı kuruldu; anahtarla bağlantı sınandı"})

    @app.post("/systems/{sid}/hana-key")
    def hana_key(request: Request, sid: str, db_user: str = Form(""),
                 hostport: str = Form(""), password: str = Form(""),
                 user: str = Depends(require_csrf)):
        system = existing_system(sid)
        db_user, hostport = db_user.strip(), hostport.strip()
        hana = {"db_user": db_user, "hostport": hostport}
        errors = hana_input_errors(db_user, hostport)
        if errors:
            return connect_page(request, system, {
                "action": "hana", "ok": False, "hana": {**hana, "errors": errors},
                "message": "Kurulmadı: işaretli alanları düzeltin"}, status_code=422)
        _, err, code = attempt(
            user, system, "hdb_key_install",
            lambda: app.state.connector.install_hdb_key(system, db_user, hostport, password),
            f"{system.sid} {system.host}: tamam ({system.hdb_key} {hostport} {db_user})")
        if err:
            return connect_page(request, system, {"action": "hana", "ok": False, "hana": hana,
                                                  "message": str(err),
                                                  "manual": getattr(err, "manual", None)},
                                status_code=code)
        return connect_page(request, system, {"action": "hana", "ok": True, "hana": hana,
                                              "message": f"HANA anahtarı kuruldu: "
                                              f"{system.hdb_key}"})

    @app.post("/systems/{sid}/test")
    def connection_test(request: Request, sid: str, user: str = Depends(require_csrf)):
        system = existing_system(sid)
        failed = lambda lines: [line.name for line in lines if not line.ok]  # noqa: E731
        lines, err, code = attempt(
            user, system, "connection_test", lambda: app.state.connector.test(system),
            lambda lines: f"{system.sid} {system.host}: "
                          + (f"hata: {', '.join(failed(lines))}" if failed(lines) else "tamam"))
        if err:
            return connect_page(request, system, {"action": "test", "ok": False,
                                                  "message": str(err)}, status_code=code)
        ok = all(line.ok for line in lines)
        return connect_page(request, system, {
            "action": "test", "ok": ok, "lines": lines,
            "message": "Bağlantı sınaması tamam" if ok else "Bağlantı sınamasında hata var"})

    return app
