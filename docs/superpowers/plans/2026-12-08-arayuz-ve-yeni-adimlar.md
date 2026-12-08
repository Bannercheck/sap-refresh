# Web Arayüzü ve Yeni Adımlar – Uygulama Planı (Plan 2/2)

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Mevcut motorun üstüne giriş korumalı web arayüzü (izleme, onay, fark, teslim raporu, işlem kaydı) ve kataloğa `capture` adım türü, `enabled` ve `show` alanları.

**Architecture:** FastAPI uygulaması motoru (`Engine`) ve depoyu (`Store`) değiştirmeden çağırır. Ortak yardımcılar `app/service.py`'de; kullanıcı, oturum ve işlem kaydı ayrı bir SQLite dosyasında (`data/web.db`). `advance` arka plan iş parçacığında çalışır; sayfa 2 saniyede bir HTMX ile yoklar.

**Tech Stack:** Python 3.12+, FastAPI, Jinja2, HTMX (depoya gömülü), uvicorn, sqlite3, hashlib.scrypt, pytest + FastAPI TestClient, Playwright (görsel doğrulama).

**Spec:** `docs/superpowers/specs/2026-12-08-arayuz-ve-yeni-adimlar-design.md` (ilk tasarım: `docs/superpowers/specs/2026-12-08-sap-refresh-design.md`)

## Global Constraints

- Motorun güvenlik davranışı değişmez: SID koruması, çalıştırma kilidi, maskeleme, "yarıda kesildi" kuralı. `app/engine/engine.py` ve `app/engine/store.py` yalnızca Task 1'in açıkça istediği yerde değişir.
- Maskelenmiş değerlerin ham hali hiçbir sayfada, mesajda, logda görünmez. Komut stdout'u hata mesajına girmez (yalnızca stderr, en çok 500 karakter).
- Parola hiçbir yerde düz saklanmaz, loglanmaz, argüman olarak alınmaz. Özet: `hashlib.scrypt` (n=2**14, r=8, p=1, 16 bayt rastgele tuz).
- Girişsiz hiçbir sayfa ya da işlem erişilebilir değildir (`/login` ve `/static/*` hariç). Durum değiştiren her istek POST'tur ve CSRF belirteci ister.
- Durum değiştiren her işlem kullanıcı adıyla işlem kaydına yazılır.
- Dış kaynak yok: betik, stil, yazı tipi ve ikonlar depodan sunulur (CDN yok).
- Kullanıcıya görünen metinler Türkçe. Terimler: Ön hazırlık, Restore bekleniyor, Post process, Kontrol, Tamamlandı, İlerle, Tekrar dene, Atla, İşlem kaydı, Teslim raporu, Fark.
- Arayüz: Liquid Glass; WCAG AA kontrast; etkileşimli öğeler en az 44×44 px; 360 px genişlikte yatay kaydırma yok; emoji ikon yok (satır içi SVG); klavye ile tam kullanım, görünür odak.
- Testler ağa çıkmaz: `FakeRunner` ve `TestClient`. Test komutu: `python3 -m pytest -q`, çıktı uyarısız.
- Her task TDD. Commit mesajı: kodu yazan modelin `Co-Authored-By:` satırı, ardından `Claude-Session: https://claude.ai/code/session_014hDRsfojMdSoZoF7fqJtjA`.

## Review Focus

1. Oturumu düşmüş ya da CSRF belirteci eski bir sekmeden POST → işlem yapılmaz, giriş sayfasına yönlenir ya da 403; yarım işlem kalmaz. (Task 2, 4)
2. İki kullanıcı aynı anda "İlerle"ye basar → biri çalışır, diğeri "başka bir işlem bu çalıştırmada çalışıyor" bandını görür; adım iki kez çalışmaz. (Task 4)
3. Arka plan iş parçacığında beklenmeyen istisna (ör. SSH kopması) → sunucu ayakta kalır, hata işlem kaydına ve sayfadaki banda düşer. (Task 4)
4. Adım mesajında ya da fark verisinde HTML özel karakterleri (`<script>`, `&`, tırnak) → sayfada metin olarak görünür, çalışmaz. (Task 3)
5. Katalog, çalıştırma sürerken bozuk hale geldi → çalıştırma sayfası yine açılır (başlıksız), işlem düğmeleri hata bandı verir, 500 dönmez. (Task 3, 4)

## Dosya yapısı

```
app/engine/catalog.py     enabled, show, capture doğrulaması       (değişir)
app/engine/engine.py      _ordered kapalı adımları atlar            (değişir)
app/steps/capture.py      CaptureHandler                            (yeni)
app/steps/__init__.py     HANDLERS'a capture                        (değişir)
app/service.py            ortak yardımcılar                         (yeni)
app/cli.py                service kullanır; user add; serve         (değişir)
app/web/webdb.py          users, sessions, audit                    (yeni)
app/web/auth.py           parola, oturum, CSRF                      (yeni)
app/web/worker.py         arka plan advance                         (yeni)
app/web/main.py           create_app, rotalar                       (yeni)
app/web/templates/*.html  base, login, runs, run, _steps, diff, report, audit
app/web/static/           app.css, htmx.min.js, icons.svg
steps/*.yaml              yeni adımlar                              (değişir)
tests/test_capture.py, test_service.py, test_webdb.py, test_auth.py,
tests/test_web_views.py, test_web_actions.py, test_web_e2e.py
scripts/ui_check.py       Playwright görsel ve erişilebilirlik denetimi
```

---

### Task 1: Katalogda `enabled` ve `show`, `capture` adım türü, yeni katalog adımları

**Files:** Modify `app/engine/catalog.py`, `app/engine/engine.py`, `app/steps/__init__.py`, `app/cli.py`, `steps/10_on_hazirlik.yaml`, `steps/20_post_process.yaml`, `steps/30_kontrol.yaml`, `README.md`; Create `app/steps/capture.py`, `tests/test_capture.py`; Modify ilgili testler (`tests/test_catalog.py`, `test_engine.py`, `test_catalog_files.py`, `test_cli.py`).

**Interfaces – Produces:**

```python
# catalog.py
TYPES = ("snapshot", "export", "import", "manual", "check", "capture")
@dataclass(frozen=True)
class StepDef:
    id: str; title: str; type: str; phases: tuple[str, ...]; params: dict
    enabled: bool = True
# capture.py
class CaptureHandler:      # writes = False
```

Kararlar:
- `enabled`: YAML'da isteğe bağlı, yalnızca `true`/`false` (başka tür → `CatalogError`). `load_catalog` kapalı adımları da döndürür ve onları da doğrular. Açık bir `import`, aynı `name` ile açık bir `export` ister.
- `Engine._ordered` kapalı adımları atlar; böylece `start`, `advance`, `plan` onları içermez. CLI `plan`, komut dökümünden sonra kapalı adımları `kapalı  <id>  <başlık>` satırlarıyla listeler.
- `capture` `params`: `command` (zorunlu, `check` ile aynı yer tutucular: `{sid} {instance_no} {schema} {client} {hdb_key}`), `expect_no_diff` (varsayılan `false`). Faz kuralı `snapshot` ile aynı (1–2 ayrı faz, sırada).
- `capture` dosya düzeni `snapshot` ile aynıdır, tablo adı sabit `OUTPUT`, tek kolon `LINE`: `run_dir/snapshot/<id>/pre/OUTPUT.json` = `{"columns": ["LINE"], "rows": [{"LINE": "<satır>"}, …]}`; sonrası fazında `post/OUTPUT.json` ve `diff.json` = `{"OUTPUT": {added, removed, changed}}` (`diff_tables(pre, post, [])` ile). Mesajlar `snapshot` ile aynı biçimde. Böylece mevcut `diff` komutu ve arayüzün fark ekranı değişmeden çalışır.
- Komut çıkış kodu ≠ 0 → `failed`; mesajda yalnızca stderr (en çok 500 karakter), stderr boşsa stdout bayt sayısı. Şablon hatası → `failed`, komut çalışmaz.
- `manual` `params.show`: isteğe bağlı liste; her öğe katalogda var olan, türü `snapshot` ya da `capture` olan bir adım id'si olmalı, yoksa `CatalogError`.
- Yeni katalog adımları (hepsi `enabled: false`, `# Faz 0'da doğrulanacak` yorumuyla):
  - `cors_parametre`: capture, phases `[pre, check]`, `expect_no_diff: true`, `command: "sappfpar pf=/usr/sap/{sid}/SYS/profile/DEFAULT.PFL PARAMETRE_ADI"` (parametre adı kullanıcıdan bekleniyor).
  - `strustsso2_tablolari`: snapshot `[pre, check]`, `expect_no_diff: true`, tablolar `SSF_PSE_H`, `SSF_PSE_D`, `TWPSSO2ACL`, `SNCSYSACL`.
  - `strustsso2_export` (pre, `name: strustsso2`, aynı dört tablo), `strustsso2_import` (post, `rfc_import`'tan sonra).
  - SPNEGO için adım eklenmez: tablo adları bilinmiyor; mevcut `spnego` manual adımı kalır.
- Mevcut manual adımlara `show` eklenir: `uconcockpit_kontrol` → `[httpurlloc]`, `komsu_rfc_testleri` → `[rfc_tablolari]`.

- [ ] **Step 1: Başarısız testler.** Katalog: `enabled: false` adım yüklenir ve `enabled is False`; `enabled: "hayır"` → `CatalogError`; açık import + kapalı export → `CatalogError`; `show` bilinmeyen id / `manual` türünde id → `CatalogError`; `capture` komutsuz ya da 3 fazlı → `CatalogError`. Motor: kapalı adım için `start` satır açmaz, `plan` onu içermez. Capture: pre dosyası ve içerik; post + `diff.json` (eklenen/eksilen satır); `expect_no_diff` + fark → `failed`; exit 1, stderr boş, stdout'ta gizli değer → mesajda gizli değer yok; `commands()` runner çağırmaz. Depo kataloğu: yeni id'ler var ve `enabled is False`; `HANDLERS` altı türü içerir. CLI `plan` çıktısında `kapalı` satırları.
- [ ] **Step 2:** `python3 -m pytest -q` → yeni testler FAIL.
- [ ] **Step 3:** Uygula. README'ye `enabled`, `capture`, `show` için kısa bölüm.
- [ ] **Step 4:** `python3 -m pytest -q` → tümü PASS.
- [ ] **Step 5:** Commit `feat: capture adımı, katalogda enabled ve show`.

### Task 2: Ortak servis katmanı, web veritabanı, kimlik doğrulama

**Files:** Create `app/service.py`, `app/web/__init__.py`, `app/web/webdb.py`, `app/web/auth.py`, `tests/test_service.py`, `tests/test_webdb.py`, `tests/test_auth.py`; Modify `app/cli.py`, `tests/test_cli.py`, `pyproject.toml` (bağımlılıklar: `fastapi`, `uvicorn`, `jinja2`, `python-multipart`; dev: `httpx`).

**Interfaces – Produces:**

```python
# service.py
STATE_NAMES: dict[str, str]          # PRE→"Ön hazırlık", WAIT_RESTORE→"Restore bekleniyor", POST→"Post process", CHECK→"Kontrol", DONE→"Tamamlandı"
class ServiceError(Exception): ...
@dataclass(frozen=True)
class Paths: inventory: Path; catalog: Path; data: Path
class NoConnection:                                   # run() çağrılırsa hata fırlatan runner
def list_sids(paths: Paths) -> list[str]              # inventory/*.yaml içinden geçerli SID adları (ORNEK hariç), sıralı
def load_system_for(paths: Paths, sid: str) -> System # dosya yok / sid uyuşmuyor → ServiceError
def load_catalog_safe(paths: Paths) -> tuple[list[StepDef], str | None]   # (katalog, hata metni)
def open_store(paths: Paths) -> Store                 # data/state.db
def build_engine(paths: Paths, sid: str, runner: Runner | None = None) -> Engine   # runner None → NoConnection
def read_diff(paths: Paths, run_id: int, step_id: str) -> dict | None     # diff.json; yoksa None; bozuksa ServiceError
def read_pre(paths: Paths, run_id: int, step_id: str) -> dict[str, dict]  # tablo adı → {"columns","rows"}; yoksa {}

# webdb.py
@dataclass(frozen=True)
class User: name: str; locked_until: str | None
@dataclass(frozen=True)
class AuditRow: id: int; at: str; user: str; run_id: int | None; action: str; detail: str
class WebDb:
    def __init__(self, path: Path): ...
    def add_user(self, name: str, password_hash: str) -> None          # var ise ValueError
    def set_password(self, name: str, password_hash: str) -> None      # yoksa KeyError
    def get_password_hash(self, name: str) -> str | None
    def list_users(self) -> list[User]
    def record_failure(self, name: str, now: datetime) -> None         # 5. hatada locked_until = now + 15 dk
    def clear_failures(self, name: str) -> None
    def is_locked(self, name: str, now: datetime) -> bool
    def create_session(self, name: str, now: datetime) -> tuple[str, str]   # (oturum belirteci, csrf belirteci)
    def get_session(self, token: str, now: datetime) -> tuple[str, str] | None  # (kullanıcı, csrf); 8 saat hareketsizlikte None; erişimde son kullanım güncellenir
    def delete_session(self, token: str) -> None
    def audit(self, user: str, action: str, run_id: int | None = None, detail: str = "") -> None
    def audit_rows(self, run_id: int | None = None, limit: int = 200) -> list[AuditRow]   # yeni → eski

# auth.py
def hash_password(password: str) -> str               # "scrypt$<tuz hex>$<özet hex>"
def verify_password(password: str, stored: str) -> bool    # sabit zamanlı karşılaştırma
def authenticate(db: WebDb, name: str, password: str, now: datetime) -> bool
```

Kararlar:
- `cli.py` kendi `_load_system`, `_NoConnection`, `STATE_NAMES`, fark okuma mantığını `service`'ten kullanır; CLI davranışı ve çıktısı değişmez (mevcut CLI testleri aynen geçer).
- Yeni CLI komutları: `user add AD` (parola `getpass.getpass` ile iki kez sorulur; eşleşmezse ya da 12 karakterden kısaysa hata, çıkış 2), `user passwd AD`, `user list`. `--data` altında `web.db` kullanılır. Kullanıcı adı `^[a-z0-9_.-]{2,32}$`.
- `authenticate`: kullanıcı yoksa da bir özet hesaplanır (zamanlama farkı vermemek için) ve `False` döner; kilitliyse doğru parolayla bile `False`; başarıda hata sayacı sıfırlanır.
- Oturum belirteci `secrets.token_urlsafe(32)`; veritabanında belirtecin `sha256` özeti saklanır.

- [ ] **Step 1: Başarısız testler.** service: `list_sids` ORNEK'i ve geçersiz adları atlar; `load_system_for` yanlış sid → `ServiceError`; `load_catalog_safe` bozuk katalogda `([], "<mesaj>")`; `read_diff` yok → `None`, bozuk → `ServiceError`; `read_pre` snapshot ve capture dosyalarını döndürür. webdb: kullanıcı ekle/çift ekleme hatası; 4 hata kilitlemez, 5. kilitler, 15 dk sonra açılır; oturum oluştur/oku, 8 saat sonra `None`, silince `None`, veritabanında ham belirteç yok; audit sırası ve `run_id` süzgeci. auth: özet biçimi, doğru/yanlış parola, aynı parola iki farklı özet verir; `authenticate` kilitliyken `False`. CLI: `user add` (getpass monkeypatch) kullanıcıyı ekler, kısa parola → 2, eşleşmeyen → 2; parola çıktıda görünmez.
- [ ] **Step 2:** FAIL doğrula. - [ ] **Step 3:** Uygula. - [ ] **Step 4:** PASS (mevcut testler dahil).
- [ ] **Step 5:** Commit `feat: servis katmanı, web veritabanı ve kimlik doğrulama`.

### Task 3: Web uygulaması – giriş ve görüntüleme sayfaları

**Files:** Create `app/web/main.py`, `app/web/templates/{base,login,runs,run,_steps,diff,report,audit}.html`, `app/web/static/{app.css,htmx.min.js,icons.svg}`, `tests/test_web_views.py`; Modify `app/cli.py` (`serve` komutu), `README.md`.

**Interfaces – Consumes:** Task 2. **Produces:**

```python
# main.py
def create_app(paths: Paths, runner_factory: Callable[[System], Runner] = SSHRunner,
               secure_cookies: bool = True, now: Callable[[], datetime] = ...) -> FastAPI
```

Rotalar (bu task): `GET /login`, `POST /login`, `POST /logout`, `GET /` (çalıştırmalar), `GET /plan/{sid}` (komut dökümü), `GET /runs/{id}`, `GET /runs/{id}/steps` (HTMX parçası; sayfa bunu 2 sn'de bir yoklar, durum `DONE` ise yoklama durur), `GET /runs/{id}/diff/{step}`, `GET /runs/{id}/report`, `GET /runs/{id}/audit`.

Kararlar:
- Oturum çerezi adı `sr_session`: `HttpOnly`, `SameSite=Strict`, `Path=/`, `Secure` = `secure_cookies`. Girişsiz HTML isteği `303 /login`; HTMX isteği (`HX-Request` başlığı) `401` + `HX-Redirect: /login`.
- Her yanıtta: `Content-Security-Policy: default-src 'self'; frame-ancestors 'none'`, `X-Content-Type-Options: nosniff`, `Referrer-Policy: same-origin`. Satır içi betik ve stil yok.
- Giriş hatasında tek mesaj: "Kullanıcı adı ya da parola hatalı" (kilit durumunu ayırt etmez). Başarılı giriş ve çıkış işlem kaydına yazılır.
- CSRF: belirteç oturumda; her formda gizli alan `csrf`, HTMX isteklerinde `X-CSRF-Token` başlığı (`<body hx-headers>` ile). Eşleşmeyen POST → 403. `/login` POST'u da bir ön-oturum CSRF çerezi (`sr_csrf`, çift gönderim) ile korunur.
- Çalıştırma sayfası: faz şeridi (beş durum, geçerli olan `aria-current="step"`), faz başına adım listesi (durum rozeti: metin + ikon, yalnızca renge dayanmaz; mesaj; başlangıç/bitiş), kapalı katalog adımları ayrı "Kapalı adımlar" bölümünde. Katalog yüklenemezse başlık yerine adım id'si gösterilir ve uyarı bandı çıkar (Review Focus 5).
- Fark sayfası: tablo başına Değişen (anahtar, kolon, eski → yeni), Eksik, Yeni. Fark kaydı yoksa açıklayıcı boş durum. Dar ekranda satırlar kart düzenine geçer.
- Teslim raporu: çalıştırma özeti (SID, durum, başlangıç/bitiş, başlatan), faz bazında tüm adımlar ve mesajları, atlanan adımlar gerekçeleriyle, farkı olan adımların özeti, işlem kaydı. `@media print` ile yazdırılabilir.
- Jinja2 otomatik kaçış açık; hiçbir yerde `|safe` kullanılmaz (Review Focus 4).
- HTMX sürümü 2.x'in `htmx.min.js` dosyası depoya konur (`pip download`/CDN'den bir kez indirilip `static/` altına; çalışma anında dış istek yok). İndirme mümkün değilse yoklama için 30 satırlık `static/poll.js` yazılır ve HTMX kullanılmaz; hangisinin yapıldığı raporda belirtilir.
- `python -m app.cli serve [--host 127.0.0.1] [--port 8080] [--insecure-cookies]`: uvicorn'u başlatır. `--host` `127.0.0.1` değilse ve `--insecure-cookies` verilmişse hata verip çıkar (düz HTTP ile ağa açılmaz).
- Bu task'ta stil yalnızca yapısal ve okunur düzeyde (anlamlı HTML, temel yerleşim); görsel tasarım Task 5'te.

- [ ] **Step 1: Başarısız testler** (`TestClient`, geçici dizinde envanter + depo kataloğu + elle hazırlanmış çalıştırma): girişsiz `GET /` → 303 `/login`; girişsiz HTMX → 401 + `HX-Redirect`; yanlış parola → aynı hata metni, 5 hatadan sonra doğru parola da reddedilir; doğru giriş → çerez bayrakları (`HttpOnly`, `SameSite=Strict`, `Secure`); CSRF'siz `POST /logout` → 403; güvenlik başlıkları her yanıtta; çalıştırmalar listesi SID ve Türkçe durum adını gösterir; çalıştırma sayfası beş faz adını ve adım başlıklarını içerir; `/runs/999` → 404 sayfası; adım mesajı `<script>alert(1)</script>` → yanıtta `&lt;script&gt;` (Review Focus 4); bozuk katalogla `/runs/{id}` → 200 + uyarı bandı (Review Focus 5); fark sayfası değişen/eksik/yeni satırları gösterir, maskeli değer `sha256:` özetidir; rapor atlanan adımın gerekçesini ve işlem kaydını içerir; `serve --host 0.0.0.0 --insecure-cookies` → çıkış 2.
- [ ] **Step 2:** FAIL. - [ ] **Step 3:** Uygula. - [ ] **Step 4:** PASS.
- [ ] **Step 5:** Commit `feat: web arayüzü – giriş ve görüntüleme`.

### Task 4: Web uygulaması – işlemler ve arka plan çalıştırma

**Files:** Create `app/web/worker.py`, `tests/test_web_actions.py`, `tests/test_web_e2e.py`; Modify `app/web/main.py`, şablonlar (`run.html`, `_steps.html`, `runs.html`).

**Interfaces – Produces:**

```python
# worker.py
class Worker:
    def __init__(self, paths: Paths, runner_factory, db: WebDb): ...
    def advance(self, run_id: int, user: str) -> bool     # iş parçacığı başlatır; bu çalıştırma için zaten çalışan varsa False
    def is_running(self, run_id: int) -> bool
    def wait(self, run_id: int, timeout: float = 10) -> None   # testler için
```

Rotalar: `POST /runs` (alan `sid`), `POST /runs/{id}/advance`, `POST /runs/{id}/confirm-restore` (alan `sid_confirm`), `POST /runs/{id}/steps/{step}/{phase}/done` (alan `note`), `…/retry`, `…/skip` (alan `reason`). Hepsi başarıda `303 /runs/{id}`.

Kararlar:
- `advance` iş parçacığı: `build_engine(paths, sid, runner_factory(system)).advance(run_id)`. `EngineError`, `ServiceError` ve diğer tüm istisnalar yakalanır; işlem kaydına `action="advance_error"`, `detail=<mesaj>` yazılır. Başarıda `action="advance"`, `detail=<son durum>`. İstisna iş parçacığının dışına çıkmaz (Review Focus 3).
- Çalıştırma sayfası, son `advance`/`advance_error` kaydı hata ise ve ondan sonra başarılı bir `advance` yoksa hata bandını gösterir. `Worker.advance` `False` dönerse ya da motor `LOCKED` verirse bant "başka bir işlem bu çalıştırmada çalışıyor" olur (Review Focus 2).
- `confirm-restore`: `sid_confirm` çalıştırmanın SID'iyle birebir aynı değilse işlem yapılmaz, sayfa "SID eşleşmiyor" bandıyla döner; işlem kaydına `confirm_restore_rejected` yazılır.
- Senkron işlemler (`done`, `retry`, `skip`, `confirm-restore`, `start`) `EngineError`/`ServiceError` verirse 500 değil, çalıştırma sayfasında hata bandı (mesaj tek kullanımlık, oturuma bağlı "flash" olarak saklanır).
- Düğmelerin görünürlüğü: İlerle → durum `PRE`/`POST`/`CHECK` ve iş parçacığı çalışmıyor; Restore tamamlandı → `WAIT_RESTORE`; Tekrar dene → adım `failed`; Atla → `failed`/`waiting`/`pending`; Tamamlandı → `waiting`. İş parçacığı çalışırken tüm işlem düğmeleri devre dışı ve "çalışıyor" göstergesi görünür.
- İşlem kaydı eylem adları: `login`, `logout`, `start`, `advance`, `advance_error`, `confirm_restore`, `confirm_restore_rejected`, `done`, `retry`, `skip`.
- Manual adım `waiting` iken talimat metni ve `params.show` içindeki adımların ön hazırlık kaydı (`read_pre`) adımın altında tablo olarak gösterilir.

- [ ] **Step 1: Başarısız testler.** actions: `POST /runs` çalıştırma açar ve işlem kaydına `start` + kullanıcı adı yazar; bilinmeyen SID → hata bandı; `advance` sonrası (`worker.wait`) adımlar ilerler; `confirm-restore` yanlış SID → durum değişmez + `confirm_restore_rejected`; doğru SID → `POST`; `skip` gerekçesiz → hata bandı, adım değişmez; `done` `waiting` olmayan adımda → hata bandı; CSRF'siz her POST → 403 ve durum değişmez (Review Focus 1); çalışan bir `advance` varken ikinci `advance` → bant, handler bir kez çağrılır (Review Focus 2; bir `threading.Event` ile bekletilen sahte runner); runner `RuntimeError` fırlatır → sunucu yanıt vermeye devam eder, `advance_error` kaydı ve bant (Review Focus 3); manual adım `waiting` iken `show` adımının ön hazırlık satırları sayfada. e2e: depodaki katalog ve tablo başına çıktı veren `FakeRunner` ile HTTP üzerinden giriş → başlat → ilerle → manual onaylar → restore onayı → ilerle … → sayfada "Tamamlandı"; rapor sayfası 200 ve tüm adımları içerir; `DBCON` parolasının ham değeri ziyaret edilen hiçbir sayfada yok.
- [ ] **Step 2:** FAIL. - [ ] **Step 3:** Uygula. - [ ] **Step 4:** PASS.
- [ ] **Step 5:** Commit `feat: web arayüzü – işlemler ve arka plan çalıştırma`.

### Task 5: Liquid Glass tasarım, erişilebilirlik, görsel doğrulama

**Files:** Modify `app/web/static/app.css`, `icons.svg`, şablonlar (yalnızca sınıf/yapı; rota ve mantık değişmez); Create `scripts/ui_check.py`, `scripts/seed_demo.py`.

Kararlar:
- Uygulayıcı işe başlamadan `ui-ux-pro-max` becerisini yükler ve uygular.
- Liquid Glass: yarı saydam katmanlı paneller (`backdrop-filter: blur() saturate()`), ince parlak kenar, yumuşak gölge, arkada sakin renk geçişi. `@supports not (backdrop-filter: blur(1px))` ve `@media (prefers-reduced-transparency: reduce)` için düz, opak yedek. `prefers-reduced-motion` desteklenir.
- Renkler CSS değişkeni olarak `:root`'ta; koyu tema `@media (prefers-color-scheme: dark)`. Durum renkleri (bekliyor, çalışıyor, tamam, hatalı, onay bekliyor, atlandı) her iki temada cam yüzey üstünde AA kontrastı sağlar; rozetlerde ikon + metin birlikte.
- Tipografi sistem yazı tipi yığını (dış yazı tipi yok). Sayısal sütunlarda `tabular-nums`.
- Yerleşim: masaüstünde faz şeridi üstte, adımlar faz kartlarında; 360 px'te tek sütun, tablolar kart düzeni, yatay kaydırma yok. Tüm düğme ve bağlantı hedefleri ≥ 44×44 px. Görünür odak halkası.
- `scripts/seed_demo.py`: geçici bir veri dizininde demo kullanıcı ve `FakeRunner` ile farklı durumlarda (çalışan, restore bekleyen, hatalı adımı olan, tamamlanmış) çalıştırmalar üretir; gerçek sistem gerekmez. Demo parolası betik çalışırken rastgele üretilir ve yalnızca betiğin çıktısına yazılır.
- `scripts/ui_check.py` (Playwright, `chromium.launch()`): demo veriye karşı çalışan sunucuda giriş → çalıştırmalar → çalıştırma → fark → rapor sayfalarını 1280 ve 360 px genişlikte, açık ve koyu temada dolaşır; her sayfada şunları ölçer ve ihlalde sıfır olmayan kodla çıkar: (a) `document.documentElement.scrollWidth <= innerWidth`, (b) görünür her `a, button, input, select, textarea` için sınırlayıcı kutu ≥ 44×44, (c) görünür metin öğelerinde hesaplanan metin/arka plan kontrastı ≥ 4.5 (büyük metinde 3) — yarı saydam arka planlar atalarla birleştirilerek hesaplanır, (d) sayfada emoji karakteri yok. Ekran görüntülerini verilen çıktı dizinine `deviceScaleFactor: 2` ile kaydeder.

- [ ] **Step 1:** `scripts/seed_demo.py` ve `scripts/ui_check.py` yazılır; mevcut (stilsiz) arayüze karşı çalıştırılır → ihlallerle FAIL (kanıt rapora).
- [ ] **Step 2:** Tasarım uygulanır.
- [ ] **Step 3:** `python3 scripts/ui_check.py --out <dizin>` → 0 ihlal, çıkış 0; ekran görüntüleri üretilir.
- [ ] **Step 4:** `python3 -m pytest -q` → tümü PASS (şablon değişiklikleri testleri bozmamış).
- [ ] **Step 5:** Commit `feat: Liquid Glass arayüz ve erişilebilirlik denetimi`.
