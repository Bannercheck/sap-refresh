# SAP Refresh Motoru ve Adımlar – Uygulama Planı (Plan 1/2)

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Refresh'in ABAP tarafını (ön hazırlık, restore onayı, post process, kontrol) komut satırından uçtan uca yürüten, kaldığı yerden devam eden motor ve adım türleri.

**Architecture:** Motor SAP'nin dışında çalışır; durum SQLite'ta, kayıtlar dosyada. SAP'ye tek kapı `Runner` arayüzüdür (gerçekte SSH, testte sahte). Adım türleri (`snapshot`, `export`, `import`, `manual`, `check`) YAML katalogdan okunur ve `Handler` arayüzüyle çalışır.

**Tech Stack:** Python 3.12+, PyYAML, asyncssh, sqlite3 (stdlib), argparse (stdlib), pytest.

**Spec:** `docs/superpowers/specs/2026-12-08-sap-refresh-design.md`

Kapsam: tasarımın Faz 1, 2, 3 ve Faz 5'in `manual`/`check` kısmı. Web arayüzü ve teslim raporu Plan 2'dedir. Faz 0 (gerçek sistemde keşif) ve Faz 6 (pilot) erişim gerektirir, bu planda yoktur.

## Global Constraints

- Okuma yalnızca `hdbsql` ile, salt okunur. Yazma yalnızca `R3trans`. DB'ye doğrudan INSERT/UPDATE/DELETE üreten kod yazılmaz.
- `writes = True` olan her handler'dan önce SID koruması çalışır; SID uyuşmazsa ya da yasak listedeyse adım çalışmaz.
- Parola saklanmaz, loglanmaz: SSH anahtar dosyası ve `hdbuserstore` anahtarı kullanılır. Depoya sır girmez.
- `mask` kolonlarının değeri diske `sha256:<ilk 12 hex>` olarak yazılır; ham değer hiçbir dosyaya ya da mesaja girmez.
- Katalogdan gelen tablo/kolon adları `^[A-Z0-9_/]+$` ile doğrulanır; uymayan katalog yüklenmez.
- Kullanıcıya görünen metinler Türkçe. Terimler: Ön hazırlık, Restore bekleniyor, Post process, Kontrol.
- Gerçek sisteme bağlanan kod yalnızca `SSHRunner`'dır; testler `FakeRunner` kullanır, ağ erişimi yapmaz.
- Her task TDD: önce başarısız test, sonra kod. Test komutu: `python -m pytest -q`.
- Commit mesajları şu iki satırla biter:
  `Co-Authored-By: Claude Fable 5.2 <noreply@anthropic.com>`
  `Claude-Session: https://claude.ai/code/session_014hDRsfojMdSoZoF7fqJtjA`

## Review Focus

1. Katalogdaki tablo sistemde yok (hdbsql hata döner) → adım `failed`, mesajda tablo adı ve stderr; akış durur, kullanıcı gerekçe yazarak `skip` edebilir. (Task 5)
2. Değerlerde virgül, çift tırnak, satır sonu var → satırlar doğru ayrışır, kolon kayması olmaz. (Task 5)
3. Süreç adım ortasında öldü, adım `running` kaldı → sonraki `advance` adımı sessizce yeniden çalıştırmaz; `failed` + "yarıda kesildi" yapar, kullanıcı `retry` der. (Task 4)
4. Restore onayı yanlış anda (ön hazırlıkta `failed`/`waiting`/`pending` adım varken ya da durum `WAIT_RESTORE` değilken) → reddedilir. (Task 4)
5. Katalogda `mask` ya da `keys` içinde tabloda olmayan kolon adı (yazım hatası) → adım `failed`; veri maskesiz yazılmaz. (Task 5)

## Dosya yapısı

```
pyproject.toml
app/__init__.py
app/engine/__init__.py
app/engine/inventory.py   System, load_system
app/engine/catalog.py     StepDef, load_catalog
app/engine/runner.py      CommandResult, Runner, FakeRunner, SSHRunner
app/engine/guard.py       verify_sid
app/engine/store.py       Store (SQLite)
app/engine/handler.py     Ctx, StepResult, Handler
app/engine/engine.py      Engine
app/steps/__init__.py     HANDLERS kaydı
app/steps/hdbsql.py       build_query_command, parse_rows
app/steps/diff.py         mask_rows, diff_tables
app/steps/snapshot.py     SnapshotHandler
app/steps/r3trans.py      ExportHandler, ImportHandler
app/steps/manual.py       ManualHandler
app/steps/check.py        CheckHandler
app/cli.py
inventory/ORNEK.yaml
steps/10_on_hazirlik.yaml, 20_post_process.yaml, 30_kontrol.yaml
tests/…                   her modül için test_<modül>.py
```

---

### Task 1: İskelet, envanter ve katalog

**Files:** Create `pyproject.toml`, `.gitignore` (`data/`, `__pycache__/`, `.pytest_cache/`), `app/__init__.py`, `app/engine/__init__.py`, `app/engine/inventory.py`, `app/engine/catalog.py`, `tests/test_inventory.py`, `tests/test_catalog.py`

**Interfaces – Produces:**

```python
# inventory.py
class InventoryError(Exception): ...
@dataclass(frozen=True)
class System:
    sid: str; host: str; instance_no: str; schema: str; client: str
    ssh_user: str; ssh_key: str; hdb_key: str; work_dir: str
    neighbors: tuple[str, ...]; forbidden_sids: tuple[str, ...]
def load_system(path: Path) -> System

# catalog.py
class CatalogError(Exception): ...
PHASES = ("pre", "post", "check")
TYPES = ("snapshot", "export", "import", "manual", "check")
@dataclass(frozen=True)
class StepDef:
    id: str; title: str; type: str; phases: tuple[str, ...]; params: dict
def load_catalog(directory: Path) -> list[StepDef]
```

- [x] **Step 1: Başarısız testler.** `test_inventory.py`: geçerli YAML → alanlar eşleşir, `instance_no` ve `client` string kalır (`"00"`, `"100"`); eksik alan → `InventoryError` mesajında alan adı; `sid` `forbidden_sids` içindeyse → `InventoryError`; `sid` `^[A-Z][A-Z0-9]{2}$` değilse → `InventoryError`. `test_catalog.py`: dizindeki `*.yaml` dosyaları ad sırasıyla, dosya içi sırayla yüklenir; yinelenen `id` → `CatalogError`; bilinmeyen `type`/`phase` → `CatalogError`; `params.tables[].name`, `keys`, `mask` değerlerinden biri `^[A-Z0-9_/]+$` dışındaysa → `CatalogError`; `id` `^[a-z0-9_]+$` değilse → `CatalogError`.
- [x] **Step 2:** `python -m pytest -q` → FAIL (modül yok).
- [x] **Step 3: Uygula.** `pyproject.toml`: proje adı `sap-refresh`, `requires-python >=3.12`, bağımlılıklar `pyyaml`, `asyncssh`; dev: `pytest`. Katalog dosya biçimi: en üstte `steps:` listesi; her öğe `id, title, type, phases, params`. `phases` verilmezse hata.
- [x] **Step 4:** `python -m pytest -q` → PASS.
- [x] **Step 5:** Commit `feat: envanter ve adım kataloğu`.

### Task 2: Runner ve SID koruması

**Files:** Create `app/engine/runner.py`, `app/engine/guard.py`, `tests/test_runner.py`, `tests/test_guard.py`

**Interfaces – Consumes:** `System`. **Produces:**

```python
# runner.py
@dataclass(frozen=True)
class CommandResult:
    exit_code: int; stdout: str = ""; stderr: str = ""
class Runner(Protocol):
    def run(self, command: str, *, stdin: str | None = None) -> CommandResult: ...
class FakeRunner:
    def __init__(self, responder: Callable[[str, str | None], CommandResult]): ...
    calls: list[tuple[str, str | None]]      # (command, stdin), çağrı sırasıyla
class SSHRunner:
    def __init__(self, system: System): ...   # asyncssh; host=system.host, username=system.ssh_user, client_keys=[system.ssh_key]

# guard.py
class SidMismatch(Exception): ...
SID_COMMAND = "echo $SAPSYSTEMNAME"
def verify_sid(system: System, runner: Runner) -> None
```

- [x] **Step 1: Başarısız testler.** `FakeRunner` çağrıları `calls`'a yazar ve responder sonucunu döner. `verify_sid`: stdout `"C4Q\n"` ve `system.sid == "C4Q"` → hata yok; stdout `"C4P\n"` → `SidMismatch`, mesajda her iki SID; exit_code ≠ 0 → `SidMismatch`; stdout boş → `SidMismatch`; dönen SID `forbidden_sids` içindeyse → `SidMismatch`.
- [x] **Step 2:** FAIL doğrula.
- [x] **Step 3: Uygula.** `SSHRunner.run`: her çağrıda `asyncio.run` ile bağlan, komutu `bash -lc <shlex.quote(command)>` olarak çalıştır (sidadm ortam değişkenleri için), `known_hosts` denetimi açık kalır. `SSHRunner` için birim testi yazılmaz; Faz 0'da gerçek sistemde doğrulanır.
- [x] **Step 4:** PASS.
- [x] **Step 5:** Commit `feat: runner ve SID koruması`.

### Task 3: Store (SQLite)

**Files:** Create `app/engine/store.py`, `tests/test_store.py`

**Interfaces – Produces:**

```python
RUN_STATES = ("PRE", "WAIT_RESTORE", "POST", "CHECK", "DONE")
STEP_STATUSES = ("pending", "running", "ok", "failed", "waiting", "skipped")
@dataclass(frozen=True)
class RunRow: id: int; sid: str; state: str; created_at: str
@dataclass(frozen=True)
class StepRow:
    run_id: int; step_id: str; phase: str; seq: int
    status: str; message: str; started_at: str | None; finished_at: str | None
class Store:
    def __init__(self, path: Path): ...
    def create_run(self, sid: str, steps: list[tuple[str, str]]) -> int   # (step_id, phase), seq = liste sırası; state "PRE", hepsi "pending"
    def get_run(self, run_id: int) -> RunRow                              # yoksa KeyError
    def list_runs(self) -> list[RunRow]                                   # yeni → eski
    def set_run_state(self, run_id: int, state: str) -> None
    def steps(self, run_id: int, phase: str | None = None) -> list[StepRow]  # seq sırasıyla
    def set_step(self, run_id: int, step_id: str, phase: str, status: str, message: str = "") -> None
```

- [x] **Step 1: Başarısız testler.** Oluştur-oku döngüsü; `set_step` `running`'de `started_at`, `ok/failed/skipped/waiting`'de `finished_at` doldurur; geçersiz state/status → `ValueError`; aynı dosya yeniden açılınca veriler durur (kalıcılık); olmayan adımda `set_step` → `KeyError`.
- [x] **Step 2:** FAIL. - [ ] **Step 3:** Uygula (zamanlar UTC ISO 8601). - [ ] **Step 4:** PASS.
- [x] **Step 5:** Commit `feat: çalıştırma durumu deposu`.

### Task 4: Motor

**Files:** Create `app/engine/handler.py`, `app/engine/engine.py`, `tests/test_engine.py`

**Interfaces – Consumes:** Task 1–3. **Produces:**

```python
# handler.py
@dataclass(frozen=True)
class Ctx:
    system: System; runner: Runner; run_dir: Path; run_id: int
    phase: str; step: StepDef
@dataclass(frozen=True)
class StepResult:
    status: str            # "ok" | "failed" | "waiting"
    message: str = ""
class Handler(Protocol):
    writes: bool
    def commands(self, ctx: Ctx) -> list[str]: ...   # dry-run için; hiçbir şey çalıştırmaz
    def run(self, ctx: Ctx) -> StepResult: ...

# engine.py
class EngineError(Exception): ...
class Engine:
    def __init__(self, store: Store, system: System, catalog: list[StepDef],
                 runner: Runner, data_dir: Path, handlers: dict[str, Handler]): ...
    def start(self) -> int
    def advance(self, run_id: int) -> str                  # dönen: run state
    def confirm_restore(self, run_id: int) -> None
    def confirm_manual(self, run_id: int, step_id: str, phase: str, note: str = "") -> None
    def retry(self, run_id: int, step_id: str, phase: str) -> None
    def skip(self, run_id: int, step_id: str, phase: str, reason: str) -> None
    def plan(self) -> list[tuple[str, str, list[str]]]     # (step_id, phase, komutlar)
```

Davranış kuralları:
- `start`: katalogdaki her adımın her fazı için satır açar; sıra: tüm `pre`, sonra `post`, sonra `check`, faz içinde katalog sırası. `run_dir = data_dir/"runs"/str(run_id)`.
- `advance`: önce `running` kalmış adımları `failed` + `"yarıda kesildi"` yapar. `WAIT_RESTORE` ve `DONE` durumunda hiçbir şey çalıştırmaz. Geçerli fazın (`PRE→pre`, `POST→post`, `CHECK→check`) `pending` adımlarını sırayla çalıştırır; ilk `failed` ya da `waiting` sonucunda durur. Fazdaki tüm adımlar `ok`/`skipped` ise: `PRE→WAIT_RESTORE` (durur), `POST→CHECK` (devam eder), `CHECK→DONE`.
- Handler `writes` ise önce `verify_sid`; `SidMismatch` → adım `failed`, handler çağrılmaz.
- Handler istisna fırlatırsa adım `failed`, mesaj istisna metni; motor çökmez.
- `confirm_restore`: durum `WAIT_RESTORE` değilse `EngineError`; `WAIT_RESTORE` ise `POST` yapar.
- `confirm_manual`: adım `waiting` değilse `EngineError`; `ok` yapar, mesaj = note.
- `retry`: yalnızca `failed` → `pending`. `skip`: `failed`/`waiting`/`pending` → `skipped`; `reason` boşsa `EngineError`.
- `plan`: `start` ile aynı sırada her adım için `handler.commands(ctx)`; runner çağrılmaz.

- [x] **Step 1: Başarısız testler** (sahte handler'larla): mutlu yol `PRE→WAIT_RESTORE→POST→CHECK→DONE` ve adım çalışma sırası; `failed` adımda durma, `retry` sonrası devam; `waiting` adımda durma, `confirm_manual` sonrası devam; Review Focus 3 (`running` kalan adım `failed` "yarıda kesildi" olur ve handler yeniden çağrılmaz); Review Focus 4 (`PRE`'de `failed` varken `confirm_restore` → `EngineError`; `WAIT_RESTORE`'da `advance` hiçbir handler çağırmaz); `writes=True` + yanlış SID → `failed`, handler çağrılmadı; handler istisnası → `failed`; `skip` boş gerekçe → `EngineError`; `plan` runner'ı hiç çağırmaz (`FakeRunner.calls == []`); yeni `Engine` nesnesiyle aynı `Store` üzerinden devam edilebilir (kaldığı yerden devam).
- [x] **Step 2:** FAIL. - [ ] **Step 3:** Uygula. - [ ] **Step 4:** PASS.
- [x] **Step 5:** Commit `feat: çalıştırma motoru`.

### Task 5: hdbsql okuma, fark ve snapshot

**Files:** Create `app/steps/__init__.py`, `app/steps/hdbsql.py`, `app/steps/diff.py`, `app/steps/snapshot.py`, `tests/test_hdbsql.py`, `tests/test_diff.py`, `tests/test_snapshot.py`

**Interfaces – Consumes:** `Ctx`, `StepResult`, `Runner`. **Produces:**

```python
# hdbsql.py
def build_query_command(hdb_key: str, schema: str, table: str, where: str | None = None) -> str
def parse_rows(stdout: str) -> tuple[list[str], list[dict[str, str]]]   # (kolonlar, satırlar)

# diff.py
def mask_rows(columns: list[str], rows: list[dict], mask: list[str]) -> list[dict]
@dataclass(frozen=True)
class TableDiff:
    added: list[dict]; removed: list[dict]
    changed: list[dict]      # {"key": {...}, "columns": {kolon: [eski, yeni]}}
    @property
    def is_empty(self) -> bool
def diff_tables(pre: list[dict], post: list[dict], keys: list[str]) -> TableDiff

# snapshot.py
class SnapshotHandler:      # writes = False
```

Kararlar:
- Komut: `hdbsql -U <hdb_key> -x -j <shlex.quote(sql)>`, `sql = SELECT * FROM "<schema>"."<table>"` (+ ` WHERE <where>`). Çıktı: ilk satır kolon adları, sonrası virgülle ayrılmış, metinler çift tırnaklı; `csv` modülüyle ayrıştırılır. Bu bayraklar Faz 0'da doğrulanacak; değişirse yalnızca bu dosya değişir.
- `params`: `tables: [{name, keys: [...], mask: [...], where: "..."}]`, `expect_no_diff: bool` (varsayılan `false`).
- Adımın `phases` listesindeki ilk faz "öncesi", ikinci faz "sonrası"dır. Öncesi: `run_dir/snapshot/<step_id>/pre/<tablo>.json` yazılır (`{"columns": [...], "rows": [...]}`, maskelenmiş). Sonrası: `post/<tablo>.json` yazılır, `run_dir/snapshot/<step_id>/diff.json` (`{tablo: {added, removed, changed}}`) yazılır; mesaj `"<tablo>: N değişti, N eksik, N yeni"` (tablolar `; ` ile). `expect_no_diff` ve fark varsa `failed`, yoksa `ok`.
- `keys` boşsa tüm kolonlar anahtar sayılır (yalnızca added/removed çıkar).
- Tablo adındaki `/` dosya adında `_` olur.
- Sonrası fazında `pre` dosyası yoksa `failed` ("ön hazırlık kaydı yok").

- [x] **Step 1: Başarısız testler.** `parse_rows`: Review Focus 2 (`"a,b"`, `"de ""ki"""`, tırnak içinde satır sonu); yalnızca başlık satırı → boş satır listesi; `NULL` değeri `?` olarak gelir, olduğu gibi saklanır. `mask_rows`: değer `sha256:` + 12 hex olur, aynı girdi aynı çıktıyı verir, ham değer çıktıda yoktur. `diff_tables`: added/removed/changed; boş-boş → `is_empty`; boş pre + dolu post → hepsi `added`. `SnapshotHandler`: pre ve post dosyaları ve `diff.json`; Review Focus 1 (exit_code 1, stderr `"invalid table name"` → `failed`, mesajda tablo adı); Review Focus 5 (`mask: [PASWORD]` tabloda yok → `failed`, pre dosyası yazılmamış); `expect_no_diff` + fark → `failed`; `commands()` runner çağırmadan komut listesini döner.
- [x] **Step 2:** FAIL. - [ ] **Step 3:** Uygula. - [ ] **Step 4:** PASS.
- [x] **Step 5:** Commit `feat: snapshot ve fark`.

### Task 6: R3trans export / import

**Files:** Create `app/steps/r3trans.py`, `tests/test_r3trans.py`

**Interfaces – Consumes:** `Ctx`, `StepResult`. **Produces:** `ExportHandler` (`writes = False`), `ImportHandler` (`writes = True`).

Kararlar:
- `params`: `name` (dosya kökü, `^[a-z0-9_]+$`), `tables: [ad, ...]` (yalnızca export'ta).
- Uzak dizin: `<work_dir>/<run_id>/`; dosyalar `<name>.dat`, `<name>_exp.ctl`, `<name>_exp.log`, `<name>_imp.ctl`, `<name>_imp.log`.
- Export kontrol dosyası (satır satır): `export`, `client = <client>`, `file = '<dat>'`, her tablo için `select * from <TABLO>`. Import kontrol dosyası: `import`, `file = '<dat>'`.
- Komut sırası: `mkdir -p <dizin>`; `cat > <ctl>` (içerik stdin ile); `R3trans -w <log> <ctl>`. R3trans çıkış kodu 0 ve 4 → `ok` (4 ise mesaj "uyarılarla tamamlandı"); diğerleri → `failed`, mesaja `tail -n 20 <log>` çıktısı eklenir.
- Import önce `test -s <dat>` çalıştırır; başarısızsa R3trans çağrılmaz, `failed` ("export dosyası yok").
- Bu sözdizimi ve import'un eski satırları silip silmediği Faz 0'da doğrulanacak; doğrulama kontrol fazındaki `expect_no_diff` snapshot'ı ile de yakalanır.

- [x] **Step 1: Başarısız testler.** Export: `FakeRunner.calls` sırası ve kontrol dosyası içeriği birebir (12 tablo); rc 0 → `ok`; rc 4 → `ok` + uyarı mesajı; rc 8 → `failed` ve log kuyruğu mesajda. Import: dat yok → `failed`, `R3trans` çağrısı yok; rc 0 → `ok`; `ImportHandler.writes is True`, `ExportHandler.writes is False`; `commands()` runner çağırmaz.
- [x] **Step 2:** FAIL. - [ ] **Step 3:** Uygula. - [ ] **Step 4:** PASS.
- [x] **Step 5:** Commit `feat: R3trans export ve import`.

### Task 7: manual ve check

**Files:** Create `app/steps/manual.py`, `app/steps/check.py`, Modify `app/steps/__init__.py`, Create `tests/test_manual_check.py`

**Interfaces – Produces:** `ManualHandler`, `CheckHandler` (ikisi de `writes = False`);

```python
# app/steps/__init__.py
HANDLERS: dict[str, Handler] = {"snapshot": SnapshotHandler(), "export": ExportHandler(),
    "import": ImportHandler(), "manual": ManualHandler(), "check": CheckHandler()}
```

Kararlar:
- `manual` `params`: `instructions` (zorunlu metin). `run` → `StepResult("waiting", instructions)`. `commands` → `[]`.
- `check` `params`: `command` (zorunlu), `expect_exit` (varsayılan 0), `expect_regex` (isteğe bağlı, stdout'ta `re.search`). `command` içinde `{sid} {instance_no} {schema} {client} {hdb_key}` yer tutucuları `str.format` ile doldurulur. Eşleşmezse `failed`; mesajda beklenen ve gelen çıkış kodu ile stdout'un ilk 500 karakteri.

- [x] **Step 1: Başarısız testler.** manual: `waiting` + talimat, runner çağrısı yok. check: `expect_exit: 3` ve exit 3 → `ok`; exit 4 → `failed`; `expect_regex` eşleşir/eşleşmez; yer tutucular doldurulur (`sapcontrol -nr {instance_no}` → `-nr 00`); `HANDLERS` beş türü de içerir.
- [x] **Step 2:** FAIL. - [ ] **Step 3:** Uygula. - [ ] **Step 4:** PASS.
- [x] **Step 5:** Commit `feat: manual ve check adımları`.

### Task 8: Komut satırı, pilot kataloğu, uçtan uca test

**Files:** Create `app/cli.py`, `inventory/ORNEK.yaml`, `steps/10_on_hazirlik.yaml`, `steps/20_post_process.yaml`, `steps/30_kontrol.yaml`, `README.md`, `tests/test_cli.py`, `tests/test_catalog_files.py`, `tests/test_e2e.py`

**Interfaces – Consumes:** hepsi. **Produces:**

```python
def main(argv: list[str] | None = None, runner_factory: Callable[[System], Runner] = SSHRunner) -> int
```

Komutlar (`python -m app.cli [--inventory inventory] [--catalog steps] [--data data] <komut>`):
`plan --sid SID` · `start --sid SID` · `advance RUN` · `status RUN` · `confirm-restore RUN` · `done RUN STEP PHASE [--note]` · `retry RUN STEP PHASE` · `skip RUN STEP PHASE --reason METİN` · `diff RUN STEP`

- `status` her adımı `faz  durum  id  başlık  mesaj` olarak, başta durum adını Türkçe basar (PRE=Ön hazırlık, WAIT_RESTORE=Restore bekleniyor, POST=Post process, CHECK=Kontrol, DONE=Tamamlandı).
- `advance` sonunda `status` çıktısını basar. `EngineError`/`InventoryError`/`CatalogError` → stderr'e mesaj, çıkış kodu 2.
- `plan` hiçbir bağlantı açmaz; `runner_factory` çağrılmaz.

Pilot kataloğu (tablo adlarında `# Faz 0'da doğrulanacak` yorumu olanlar tasarım dokümanındaki doğrulanmamış varsayımlardır):

| id | type | phases | içerik |
|---|---|---|---|
| `sistem_ayakta` | check | pre, post | `sapcontrol -nr {instance_no} -function GetProcessList`, `expect_exit: 3` |
| `versiyonlar` | snapshot | pre, post | `CVERS` keys `COMPONENT` |
| `ldap` | snapshot | pre, post | `LDAPSERVER`, `LDAPGATEW` |
| `zbct_systems` | snapshot | pre, post | `ZBCT_SYSTEMS` (keys boş) |
| `httpurlloc` | snapshot | pre, post | `HTTPURLLOC` |
| `stms` | snapshot | pre, post | `TMSCSYS`, `TMSCDOM` |
| `rsa1_source_system` | snapshot | pre, post | `RSBASIDOC`, `RSLOGSYSDEST` |
| `rz12_logon_grup` | snapshot | pre, post | `RZLLITAB` |
| `al11_dizinler` | snapshot | pre, post | `USER_DIR` |
| `dbcon` | snapshot | pre, post | `DBCON` keys `CON_NAME`, mask `PASSWORD` |
| `rfc_tablolari` | snapshot | pre, check | 12 RFC tablosu, `expect_no_diff: true`; `RFCDES` keys `RFCDEST` |
| `rfc_export` | export | pre | `name: rfc`, 12 tablo: RFCDES, RFCDOC, RFCDESSECU, RFCATTRIB, RFCCHECK, RFCGO, RFCTA, RFCCMC, RFCSTXTAB, RFCSYSACL, RFCTRUST, RFCTYPE |
| `spnego`, `strustsso2`, `saml2_export`, `uconcockpit`, `papm` | manual | pre | Yapılacak işin kısa talimatı |
| `secstore_temizlik` | manual | post | |
| `rfc_import` | import | post | `name: rfc` (`secstore_temizlik`'ten sonra) |
| `saml2_import`, `sda_baglanti`, `uconcockpit_kontrol`, `papm_kontrol` | manual | post | |
| `komsu_rfc_testleri` | manual | check | C4Q, C4R, C4S, B4Q bağlantı testi |

`inventory/ORNEK.yaml`: tüm alanlar örnek değerlerle (`sid: XYZ`, `host: ornek-host`, `forbidden_sids: [PRD]`); gerçek host/anahtar içermez.

- [x] **Step 1: Başarısız testler.** `test_catalog_files.py`: depodaki `steps/` `load_catalog` ile hatasız yüklenir, tablodaki tüm id'ler vardır, `rfc_export` 12 tabloyu bu sırayla içerir, `post` fazında `secstore_temizlik` `rfc_import`'tan önce gelir; `inventory/ORNEK.yaml` `load_system` ile yüklenir. `test_cli.py`: `plan` `runner_factory`'yi çağırmaz ve `R3trans` içeren satır basar; bilinmeyen SID → çıkış 2; `skip` gerekçesiz → çıkış 2. `test_e2e.py`: depodaki katalog + tablo başına sabit hdbsql çıktısı veren `FakeRunner` ile `start → advance → (manual'lar done) → confirm-restore → advance → … → DONE`; sonunda `rfc_tablolari` `ok`, `data/runs/<id>/snapshot/dbcon/pre/DBCON.json` içinde ham parola yok; ikinci senaryo: restore sonrası `RFCDES` çıktısı farklı → `rfc_tablolari` `failed`, durum `CHECK`.
- [x] **Step 2:** FAIL. - [ ] **Step 3:** Uygula. `README.md`: kurulum, komutlar, bir refresh'in baştan sona akışı (Türkçe, kısa).
- [x] **Step 4:** `python -m pytest -q` → tümü PASS; `python -m app.cli --inventory inventory plan --sid XYZ` komut dökümünü basar.
- [x] **Step 5:** Commit `feat: komut satırı ve pilot kataloğu`.
