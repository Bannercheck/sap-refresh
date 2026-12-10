"""SAP NW RFC SDK kontrolü: kurulu mu, yüklenebiliyor mu, sürümü ne?

Arama sırası: `SAPNWRFC_HOME` ortam değişkeni, sonra DEFAULT_HOME; erişilemeyen (izin) aday
sıradakine geçmeden "bozuk" döner. detect() istisna fırlatmaz. Kütüphane web sürecine hiç
yüklenmez: yükleme ayrı, kısa ömürlü bir alt süreçte (`sys.executable -c`, LD_LIBRARY_PATH=
<yol>/lib, zaman aşımı TIMEOUT sn) denenir. Sonuç web arayüzünde CACHE_SECONDS boyunca bellekte
tutulur (CachedDetector), böylece her sayfa açılışında süreç başlamaz.
"""

import json
import os
import stat
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

DEFAULT_HOME = Path("/usr/local/sap/nwrfcsdk")
LIB = Path("lib") / "libsapnwrfc.so"
TIMEOUT = 5
CACHE_SECONDS = 60
REASON_MAX = 300
STATUS_NAMES = {"kurulu": "Kurulu", "eksik": "Eksik", "bozuk": "Bozuk"}

# Alt süreçte çalışır: kütüphaneyi yükler, sürümü RfcGetVersion(&major, &minor, &patch) ile okur.
_PROBE = r"""
import ctypes, json, sys
try:
    lib = ctypes.CDLL(sys.argv[1])
except OSError as exc:
    print(json.dumps({"ok": False, "error": str(exc)}))
    sys.exit(0)
version = ""
try:
    fn = lib.RfcGetVersion
    fn.restype = ctypes.c_void_p
    major, minor, patch = ctypes.c_uint(), ctypes.c_uint(), ctypes.c_uint()
    fn(ctypes.byref(major), ctypes.byref(minor), ctypes.byref(patch))
    version = f"{major.value}.{minor.value}.{patch.value}"
except Exception:
    version = ""
print(json.dumps({"ok": True, "version": version}))
"""


@dataclass(frozen=True)
class SdkStatus:
    durum: str   # kurulu | eksik | bozuk
    yol: str
    surum: str
    neden: str

    @property
    def name(self) -> str:
        return STATUS_NAMES.get(self.durum, self.durum)


Probe = Callable[[Path, float], tuple[bool, str, str]]


def _short(text: str) -> str:
    return " ".join(str(text).split())[:REASON_MAX]


def subprocess_probe(lib: Path, timeout: float) -> tuple[bool, str, str]:
    """(yüklendi mi, sürüm, neden). Kütüphane yalnızca alt süreçte yüklenir."""
    env = {k: v for k, v in os.environ.items() if k in ("PATH", "LANG", "LC_ALL")}
    env["LD_LIBRARY_PATH"] = str(lib.parent)
    try:
        done = subprocess.run([sys.executable, "-I", "-c", _PROBE, str(lib)], env=env,
                              capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return False, "", f"yükleme denemesi {timeout:g} sn içinde bitmedi"
    except OSError as exc:
        return False, "", f"denetim süreci başlatılamadı: {exc}"
    try:
        data = json.loads(done.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        return False, "", f"denetim süreci beklenmedik biçimde bitti (çıkış {done.returncode})"
    if data.get("ok"):
        return True, str(data.get("version") or ""), ""
    return False, "", str(data.get("error") or "kütüphane yüklenemedi")


def _candidates(environ) -> list[Path]:
    out = []
    env = (environ.get("SAPNWRFC_HOME") or "").strip()
    if env:
        out.append(Path(env))
    if Path(DEFAULT_HOME) not in out:
        out.append(Path(DEFAULT_HOME))
    return out


def access_reason(home: Path) -> str:
    """İzin sorunu için tek satır neden ve düzeltme komutu (üst klasör yoldan türetilir)."""
    return _short(f"SDK klasörüne erişilemiyor (izin): {home}. Servis kullanıcısının okuyabilmesi "
                  f"için: chmod a+rX {home.parent} && chmod -R a+rX {home}")


def failure(exc: BaseException, environ=None) -> SdkStatus:
    """Beklenmedik hata için "bozuk" durum (CLI ve web çökmesin)."""
    environ = os.environ if environ is None else environ
    try:
        yol = str(_candidates(environ)[0])
    except Exception:
        yol = str(DEFAULT_HOME)
    return SdkStatus("bozuk", yol, "", _short(f"denetim hatası: {exc}") or "denetim hatası")


def _check(home: Path) -> str:
    """"yok" | "izin" | "var"; başka OSError dışarı çıkar."""
    lib = home / LIB
    try:
        st = os.stat(lib)
    except (FileNotFoundError, NotADirectoryError):
        return "yok"
    except PermissionError:
        return "izin"
    if not stat.S_ISREG(st.st_mode):
        return "yok"
    return "var" if os.access(lib, os.R_OK) else "izin"


def detect(environ=None, probe: Probe | None = None) -> SdkStatus:
    try:
        return _detect(environ, probe)
    except Exception as exc:  # hiçbir koşulda istisna dışarı çıkmaz
        return failure(exc, environ)


def _detect(environ=None, probe: Probe | None = None) -> SdkStatus:
    environ = os.environ if environ is None else environ
    probe = probe or subprocess_probe
    homes = _candidates(environ)
    home = None
    for h in homes:
        try:
            found = _check(h)
        except OSError as exc:
            return SdkStatus("bozuk", str(h), "", _short(f"{h / LIB} denetlenemedi: {exc}"))
        if found == "izin":
            return SdkStatus("bozuk", str(h), "", access_reason(h))
        if found == "var":
            home = h
            break
    if home is None:
        return SdkStatus("eksik", str(homes[0]), "",
                         f"{LIB} bulunamadı: " + ", ".join(str(h) for h in homes))
    try:
        ok, version, reason = probe(home / LIB, TIMEOUT)
    except Exception as exc:
        ok, version, reason = False, "", f"denetim hatası: {exc}"
    if ok:
        return SdkStatus("kurulu", str(home), _short(version), "")
    return SdkStatus("bozuk", str(home), "", _short(reason) or "kütüphane yüklenemedi")


class CachedDetector:
    """detect() sonucunu ttl saniye bellekte tutar. Alt süreç kilit dışında çalışır: süresi
    dolunca tek istek yeniler, o sürerken diğerleri eski değeri hemen alır. Henüz hiç değer
    yoksa (ilk denetim) diğerleri ilk denetimin bitmesini bekler."""

    def __init__(self, ttl: float = CACHE_SECONDS, detect: Callable[[], SdkStatus] | None = None,
                 clock: Callable[[], float] = time.monotonic):
        self.ttl, self._detect, self._clock = ttl, detect, clock
        self._value: SdkStatus | None = None
        self._at = 0.0
        self._refreshing = False
        self._cond = threading.Condition()

    def get(self) -> SdkStatus:
        with self._cond:
            while True:
                if self._value is not None and (self._refreshing
                                                or self._clock() - self._at < self.ttl):
                    return self._value
                if not self._refreshing:
                    self._refreshing = True
                    break
                self._cond.wait()   # ilk denetim sürüyor
        value = None
        try:
            try:
                value = (self._detect or detect)()
            except Exception as exc:   # sayfa açılsın; hata önbelleğe alınmaz, sonraki istek yeniler
                return failure(exc)
            return value
        finally:
            with self._cond:
                if value is not None:
                    self._value, self._at = value, self._clock()
                self._refreshing = False
                self._cond.notify_all()
