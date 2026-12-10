"""Arayüzden güncelleme: paket yükleme ve root tarafına istek bırakma (web tarafı).

Web servisi yetkisizdir ve root olamaz. Bu modül yalnızca:
  1. yüklenen paketi parça parça `<data>/updates/` altına yazar (bellekte tutmaz); 300 MB
     sınırı akış sırasında uygulanır (Content-Length'e güvenilmez), sha256 akışta hesaplanır,
  2. girilen özetle (sabit zamanlı karşılaştırma) uyuşursa paketi `<sha256>.tar.gz` adıyla
     saklar (dosya adı kullanıcıdan alınmaz) ve istek dosyasını (`request.json`) atomik ve
     dışlayıcı olarak (link) yazar,
  3. root tarafının (`sap-refresh-update --apply-request`, `sap-refresh-updater.path`)
     bıraktığı sonuç dosyasını (`result.json`) bir kez işlem kaydına işler.

Root tarafı bu dosyaların hiçbirine güvenmez: isteği katı biçimde ayrıştırır, paketi kendi
dizinine kopyalar ve özeti kopya üzerinde yeniden hesaplar.
"""

import asyncio
import hashlib
import hmac
import json
import os
import re
import secrets
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import AsyncIterator, Awaitable, Callable

from python_multipart.exceptions import MultipartParseError
from python_multipart.multipart import MultipartParser, parse_options_header

MAX_SIZE = 300 * 1024 * 1024
MAX_FIELD = 1024          # dosya dışı alan başına bayt
MAX_PARTS = 8
TIME_LIMIT = 10 * 60      # saniye: yüklemenin tamamı (yavaş/duran istemci bağlantıyı tutmasın)
PARTIAL_PREFIXES = (".upload-", ".request-", ".result-")
CHUNK_OVERHEAD = 64 * 1024  # çok parçalı gövdenin başlıkları ve alanları için pay
DIRNAME = "updates"
REQUEST = "request.json"
RESULT = "result.json"
LAST_RESULT = "last_result.json"
FIELDS = ("csrf", "sha256", "password")
FILE_FIELD = "package"
SHA_RE = re.compile(r"^[0-9a-f]{64}$")
STATUSES = {"basarili": "Başarılı", "geri_donuldu": "Geri dönüldü", "reddedildi": "Reddedildi"}
AUDIT_ACTIONS = {"basarili": "update_ok", "geri_donuldu": "update_reverted",
                 "reddedildi": "update_rejected"}
WEB_UPDATE_RE = re.compile(r'^: "\$\{SAP_REFRESH_WEB_UPDATE:=([01])\}"$', re.M)


class UploadError(Exception):
    """Yükleme reddi: mesaj kullanıcıya gösterilir (parola içermez)."""

    def __init__(self, message: str, status: int = 422, field: str | None = None):
        super().__init__(message)
        self.status, self.field = status, field


@dataclass(frozen=True)
class Upload:
    fields: dict[str, str]
    path: Path          # geçici dosya (updates dizininde, 600)
    sha256: str         # akışta hesaplanan
    size: int


def updates_dir(data: Path) -> Path:
    """`<data>/updates` (700); yoksa açılır, varsa izni daraltılır. Sembolik bağ reddedilir."""
    d = Path(data) / DIRNAME
    try:
        d.mkdir(mode=0o700)
    except FileExistsError:
        pass
    if d.is_symlink() or not d.is_dir():
        raise UploadError("Güncelleme dizini geçersiz (sembolik bağ ya da dizin değil)", 500)
    os.chmod(d, 0o700)
    return d


def clean_partial(directory: Path) -> None:
    """Açılışta: yarım kalan yükleme, istek ve sonuç geçici dosyaları silinir (bu süreçte henüz
    yükleme yokken çağrılır)."""
    for entry in os.scandir(directory):
        if entry.name.startswith(PARTIAL_PREFIXES):
            try:
                os.unlink(entry.path)
            except IsADirectoryError:
                pass


def normalize_sha(value: str) -> str | None:
    v = value.strip().lower()
    return v if SHA_RE.fullmatch(v) else None


def _open_new(path: Path) -> int:
    return os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)


async def receive(stream: AsyncIterator[bytes], content_type: str, directory: Path,
                  before_file: Callable[[dict[str, str]], Awaitable[None]],
                  max_size: int = MAX_SIZE, time_limit: float = TIME_LIMIT) -> Upload:
    """Çok parçalı gövdeyi akış halinde ayrıştırır. Dosya dışı alanlar (csrf, sha256,
    password) dosyadan ÖNCE gelmelidir: dosya başlarken `before_file(alanlar)` çağrılır
    (CSRF, parola, süren çalıştırma, bekleyen istek denetimi) ve hata verirse tek bayt
    yazılmadan durulur. Dosya `directory` içine rastgele adlı geçici dosyaya yazılır; hata
    olursa silinir. Yüklemenin tamamı `time_limit` saniyeyi aşarsa (duran istemci dahil) 408."""
    ctype, params = parse_options_header(content_type or "")
    boundary = params.get(b"boundary")
    if ctype != b"multipart/form-data" or not boundary:
        raise UploadError("Form biçimi geçersiz", 400)

    events: list[tuple[str, bytes]] = []

    def cb(kind):
        return lambda *a: events.append((kind, bytes(a[0][a[1]:a[2]]) if a else b""))
    parser = MultipartParser(boundary, {
        "on_part_begin": cb("begin"), "on_part_data": cb("data"), "on_part_end": cb("end"),
        "on_header_field": cb("hfield"), "on_header_value": cb("hvalue"),
        "on_header_end": cb("hend"), "on_headers_finished": cb("hdone")})

    fields: dict[str, str] = {}
    tmp = directory / f".upload-{secrets.token_hex(8)}"
    fd: int | None = None
    hasher = hashlib.sha256()
    size = total = parts = 0
    seen_file = False
    name = hfield = hvalue = b""
    headers: dict[bytes, bytes] = {}
    kind = ""
    buf = bytearray()
    deadline = time.monotonic() + time_limit
    chunks = stream.__aiter__()
    try:
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise UploadError("Yükleme çok uzun sürdü; yeniden deneyin", 408)
            try:
                chunk = await asyncio.wait_for(chunks.__anext__(), remaining)
            except StopAsyncIteration:
                break
            except asyncio.TimeoutError:
                raise UploadError("Yükleme çok uzun sürdü; yeniden deneyin", 408) from None
            total += len(chunk)
            if total > max_size + CHUNK_OVERHEAD:
                raise UploadError(f"Paket çok büyük (en çok {max_size // (1024 * 1024)} MB)", 413)
            try:
                parser.write(chunk)
            except MultipartParseError:
                raise UploadError("Form biçimi bozuk", 400) from None
            for ev, data in events:
                if ev == "begin":
                    parts += 1
                    if parts > MAX_PARTS:
                        raise UploadError("Formda beklenmeyen alanlar var", 400)
                    headers, hfield, hvalue, buf, kind = {}, b"", b"", bytearray(), ""
                elif ev == "hfield":
                    hfield += data
                elif ev == "hvalue":
                    hvalue += data
                elif ev == "hend":
                    headers[hfield.lower()] = hvalue
                    hfield, hvalue = b"", b""
                elif ev == "hdone":
                    _, disp = parse_options_header(headers.get(b"content-disposition", b""))
                    name = disp.get(b"name", b"")
                    if b"filename" in disp:
                        if name.decode("latin-1") != FILE_FIELD or seen_file:
                            raise UploadError("Formda beklenmeyen dosya var", 400)
                        seen_file = True
                        kind = "file"
                        await before_file(dict(fields))
                        fd = _open_new(tmp)
                    else:
                        key = name.decode("latin-1")
                        if key not in FIELDS or key in fields or seen_file:
                            raise UploadError("Formda beklenmeyen alanlar var", 400)
                        kind = "field"
                elif ev == "data":
                    if kind == "file":
                        size += len(data)
                        if size > max_size:
                            raise UploadError(
                                f"Paket çok büyük (en çok {max_size // (1024 * 1024)} MB)", 413)
                        hasher.update(data)
                        os.write(fd, data)
                    else:
                        buf += data
                        if len(buf) > MAX_FIELD:
                            raise UploadError("Form alanı çok uzun", 400)
                elif ev == "end" and kind == "field":
                    fields[name.decode("latin-1")] = buf.decode("utf-8", "replace")
            events.clear()
        try:
            parser.finalize()
        except MultipartParseError:
            raise UploadError("Form biçimi bozuk", 400) from None
        if not seen_file or fd is None:
            raise UploadError("Paket dosyası seçin", 422, "package")
        if size == 0:
            raise UploadError("Paket dosyası boş", 422, "package")
        os.fsync(fd)
        os.close(fd)
        fd = None
        return Upload(fields, tmp, hasher.hexdigest(), size)
    except BaseException:
        if fd is not None:
            os.close(fd)
        tmp.unlink(missing_ok=True)
        raise


def _request_line(req_id: str, sha: str, user: str, now: datetime) -> str:
    """Kökteki ayrıştırıcının beklediği tek satır: anahtar sırası sabit, ek alan yok."""
    data = {"format": 1, "id": req_id, "package": f"{sha}.tar.gz", "sha256": sha,
            "user": user,
            "time": now.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}
    return json.dumps(data, separators=(",", ":"), ensure_ascii=True) + "\n"


def place_request(directory: Path, upload: Upload, expected_sha: str, user: str,
                  now: datetime) -> str:
    """Özet uyuşursa paketi `<sha>.tar.gz` yapar ve isteği yazar; döner: istek kimliği.
    Uyuşmazsa geçici dosya silinir ve UploadError. Bekleyen istek varsa UploadError (409)."""
    if not hmac.compare_digest(upload.sha256.encode(), expected_sha.encode()):
        upload.path.unlink(missing_ok=True)
        raise UploadError("sha256 özeti uyuşmuyor; paket silindi. Özeti ve dosyayı "
                          "denetleyin", 422, "sha256")
    target = directory / f"{expected_sha}.tar.gz"
    os.replace(upload.path, target)
    req_id = secrets.token_hex(16)
    tmp = directory / f".request-{secrets.token_hex(8)}"
    fd = _open_new(tmp)
    try:
        os.write(fd, _request_line(req_id, expected_sha, user, now).encode("ascii"))
        os.fsync(fd)
    finally:
        os.close(fd)
    try:
        os.link(tmp, directory / REQUEST)   # dışlayıcı: var olan isteğin üzerine yazmaz
    except FileExistsError:
        target.unlink(missing_ok=True)
        raise UploadError("Bekleyen bir güncelleme isteği var; sonucunu bekleyin", 409) from None
    except OSError as exc:
        target.unlink(missing_ok=True)
        raise UploadError(f"Güncelleme isteği yazılamadı: {exc.strerror or exc}", 500) from None
    finally:
        tmp.unlink(missing_ok=True)
    return req_id


def _read_json(path: Path, limit: int = 64 * 1024) -> dict | None:
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except OSError:
        return None
    try:
        raw = os.read(fd, limit + 1)
    finally:
        os.close(fd)
    if len(raw) > limit:
        return None
    try:
        data = json.loads(raw.decode("utf-8", "replace"))
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def pending(directory: Path) -> dict | None:
    """Bekleyen istek (gösterim için) ya da None. Bozuk dosya da bekleyen sayılır."""
    path = directory / REQUEST
    if not os.path.lexists(path):
        return None
    return _read_json(path, 4096) or {"user": "?", "time": None}


def _clean_result(data: dict | None) -> dict | None:
    if not data or data.get("status") not in STATUSES:
        return None
    log = data.get("log")
    return {"id": str(data.get("id", ""))[:64], "status": data["status"],
            "user": str(data.get("user", ""))[:64], "sha256": str(data.get("sha256", ""))[:64],
            "old_version": str(data.get("old_version", ""))[:128],
            "version": str(data.get("version", ""))[:128],
            "finished": str(data.get("finished", ""))[:40],
            "log": [str(x)[:500] for x in log[-40:]] if isinstance(log, list) else []}


def collect_result(directory: Path, audit: Callable[[str, str, str], None]) -> None:
    """Root tarafının yazdığı sonucu bir kez işlem kaydına işler ve `last_result.json`
    yapar. Önce atomik olarak sahiplenilir (rename): eşzamanlı iki istek çift kayıt yazmaz."""
    src = directory / RESULT
    if not os.path.lexists(src):
        return
    claim = directory / f".result-{secrets.token_hex(8)}"
    try:
        os.rename(src, claim)
    except OSError:
        return
    if claim.is_symlink():
        claim.unlink(missing_ok=True)
        return
    data = _clean_result(_read_json(claim))
    if data is None:
        claim.unlink(missing_ok=True)
        return
    detail = f"{data['old_version'] or '-'} -> {data['version'] or '-'}"
    audit(data["user"] or "-", AUDIT_ACTIONS[data["status"]], detail)
    os.replace(claim, directory / LAST_RESULT)


def last_result(directory: Path) -> dict | None:
    return _clean_result(_read_json(directory / LAST_RESULT))


def available(conf: Path | None) -> bool:
    """install.sh, systemd birimleriyle kurduysa conf'a SAP_REFRESH_WEB_UPDATE=1 yazar."""
    if conf is None:
        return False
    try:
        text = Path(conf).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return False
    m = WEB_UPDATE_RE.search(text)
    return bool(m and m.group(1) == "1")


def previous_version(prefix: Path | None) -> str | None:
    """Root gerektirmeden: <prefix>/previous bağının hedefi (releases/<sürüm>)."""
    if prefix is None:
        return None
    try:
        target = os.readlink(Path(prefix) / "previous")
    except OSError:
        return None
    return os.path.basename(target) or None


def now_utc() -> datetime:
    return datetime.now(timezone.utc)
