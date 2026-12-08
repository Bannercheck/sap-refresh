"""Web arayüzü (FastAPI + Jinja2): giriş, çıkış ve salt okunur sayfalar.

Durum değiştiren her istek POST'tur ve CSRF belirteci ister (`require_csrf`). Girişsiz
istekler `/login`'e yönlenir; yalnızca `/login` ve `/static/*` girişsiz açıktır.
"""

import hmac
import re
import secrets
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from fastapi import Depends, FastAPI, Form, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.exceptions import HTTPException

from app.engine.catalog import ID_RE, PHASES
from app.engine.engine import Engine, EngineError
from app.engine.inventory import System
from app.engine.runner import Runner, SSHRunner
from app.engine.store import RUN_STATES, RunRow, Store
from app.service import (STATE_NAMES, NoConnection, Paths, ServiceError, list_sids,
                         load_catalog_safe, load_system_for, open_store, read_diff)
from app.steps import HANDLERS
from app.web.auth import authenticate
from app.web.webdb import WebDb

SESSION_COOKIE = "sr_session"
LOGIN_CSRF_COOKIE = "sr_csrf"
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


templates = Jinja2Templates(directory=_HERE / "templates")
templates.env.filters["fmt_time"] = _fmt_time
templates.env.globals.update(state_names=STATE_NAMES, phase_names=PHASE_NAMES,
                             step_status_names=STEP_STATUS_NAMES, run_states=RUN_STATES)


class LoginRequired(Exception):
    pass


# --- yardımcılar ---

def _render(request: Request, name: str, context: dict | None = None,
            status_code: int = 200, headers: dict | None = None) -> Response:
    ctx = {"user": getattr(request.state, "user", None),
           "csrf": getattr(request.state, "csrf", None)}
    ctx.update(context or {})
    return templates.TemplateResponse(request, name, ctx, status_code=status_code,
                                      headers=headers)


def _same(a: str | None, b: str | None) -> bool:
    return bool(a) and bool(b) and hmac.compare_digest(a.encode(), b.encode())


def _session(request: Request) -> tuple[str, str] | None:
    token = request.cookies.get(SESSION_COOKIE)
    if not token:
        return None
    st = request.app.state
    return st.webdb.get_session(token, st.now())


def require_user(request: Request) -> str:
    session = _session(request)
    if session is None:
        raise LoginRequired()
    request.state.user, request.state.csrf = session
    return session[0]


async def require_csrf(request: Request, user: str = Depends(require_user)) -> str:
    """Belirteç `X-CSRF-Token` başlığında (HTMX) ya da formdaki `csrf` alanında."""
    sent = request.headers.get(CSRF_HEADER)
    if not sent:
        sent = (await request.form()).get("csrf")
    if not isinstance(sent, str) or not _same(sent, request.state.csrf):
        raise HTTPException(403, "Güvenlik belirteci geçersiz; sayfayı yenileyip yeniden deneyin")
    return user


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


def _run_context(request: Request, run_id: int) -> dict:
    st = request.app.state
    run = _get_run(st.store, run_id)
    catalog, catalog_error = load_catalog_safe(st.paths)
    rows = st.store.steps(run.id)
    return {
        "run": run,
        "rows": rows,
        "phases": [(ph, [r for r in rows if r.phase == ph]) for ph in PHASES],
        "titles": {s.id: s.title for s in catalog},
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
               secure_cookies: bool = True, now: Callable[[], datetime] = _utcnow) -> FastAPI:
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    Path(paths.data).mkdir(parents=True, exist_ok=True)
    app.state.paths = paths
    app.state.runner_factory = runner_factory
    app.state.secure_cookies = secure_cookies
    app.state.now = now
    app.state.webdb = WebDb(Path(paths.data) / "web.db")
    app.state.store = open_store(paths)

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        response = await call_next(request)
        response.headers.update(SECURITY_HEADERS)
        return response

    @app.exception_handler(LoginRequired)
    async def login_required(request: Request, exc: LoginRequired):
        if request.headers.get("HX-Request"):
            return Response(status_code=401, headers={"HX-Redirect": "/login"})
        return RedirectResponse("/login", status_code=303)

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

    # --- giriş ve çıkış ---

    def login_page(request: Request, status_code: int = 200, errors: list[str] | None = None,
                   username: str = "") -> Response:
        token = request.cookies.get(LOGIN_CSRF_COOKIE, "")
        if not _TOKEN_RE.fullmatch(token):
            token = secrets.token_urlsafe(32)
        response = _render(request, "login.html",
                           {"title": "Giriş", "login_csrf": token, "username": username,
                            "errors": errors or []}, status_code=status_code)
        _set_cookie(request, response, LOGIN_CSRF_COOKIE, token)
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
        token, _ = db.create_session(username, app.state.now())
        db.audit(username, "login")
        response = RedirectResponse("/", status_code=303)
        _set_cookie(request, response, SESSION_COOKIE, token)
        _delete_cookie(request, response, LOGIN_CSRF_COOKIE)
        return response

    @app.post("/logout")
    def logout(request: Request, user: str = Depends(require_csrf)):
        app.state.webdb.delete_session(request.cookies[SESSION_COOKIE])
        app.state.webdb.audit(user, "logout")
        response = RedirectResponse("/login", status_code=303)
        _delete_cookie(request, response, SESSION_COOKIE)
        return response

    # --- görüntüleme ---

    @app.get("/")
    def runs(request: Request, user: str = Depends(require_user)):
        db: WebDb = app.state.webdb
        items = [{"run": r, "starter": _starter(db, r.id)} for r in app.state.store.list_runs()]
        return _render(request, "runs.html", {"title": "Çalıştırmalar", "runs": items,
                                              "sids": list_sids(paths)})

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
        return _render(request, "run.html", ctx)

    @app.get("/runs/{run_id}/steps")
    def run_steps(request: Request, run_id: int, user: str = Depends(require_user)):
        return _render(request, "_steps.html", _run_context(request, run_id))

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

    return app
