"""RFC SDK kontrolü: eksik / bozuk / kurulu, arama sırası, önbellek ve CLI (gerçek SDK yok)."""

import ctypes.util
import threading
import shutil
import subprocess
from pathlib import Path

import pytest

from app import rfcsdk
from app.cli import main

ROOT = Path(__file__).resolve().parent.parent


def sdk_dir(base: Path, content: bytes | None = b"bu bir ELF degil") -> Path:
    """<base>/lib/libsapnwrfc.so; content None ise dosya yok."""
    (base / "lib").mkdir(parents=True)
    if content is not None:
        (base / "lib" / "libsapnwrfc.so").write_bytes(content)
    return base


def never(lib, timeout):
    raise AssertionError("dosya yokken alt süreç başlamamalı")


def test_missing_when_no_env_and_no_default(tmp_path, monkeypatch):
    monkeypatch.setattr(rfcsdk, "DEFAULT_HOME", tmp_path / "yok")
    st = rfcsdk.detect(environ={}, probe=never)
    assert st.durum == "eksik" and st.surum == ""
    assert st.yol == str(tmp_path / "yok")
    assert "libsapnwrfc.so" in st.neden


def test_missing_when_lib_absent(tmp_path, monkeypatch):
    monkeypatch.setattr(rfcsdk, "DEFAULT_HOME", tmp_path / "yok")
    home = sdk_dir(tmp_path / "sdk", content=None)
    st = rfcsdk.detect(environ={"SAPNWRFC_HOME": str(home)}, probe=never)
    assert st.durum == "eksik" and st.yol == str(home)


def test_broken_with_invalid_so_real_subprocess(tmp_path):
    home = sdk_dir(tmp_path / "sdk")
    st = rfcsdk.detect(environ={"SAPNWRFC_HOME": str(home)})
    assert st.durum == "bozuk" and st.yol == str(home) and st.surum == ""
    assert st.neden and "\n" not in st.neden and len(st.neden) <= rfcsdk.REASON_MAX


def test_installed_with_injected_probe(tmp_path):
    home = sdk_dir(tmp_path / "sdk")
    seen = []

    def probe(lib, timeout):
        seen.append((lib, timeout))
        return True, "7500.0.11", ""
    st = rfcsdk.detect(environ={"SAPNWRFC_HOME": str(home)}, probe=probe)
    assert (st.durum, st.surum, st.neden) == ("kurulu", "7500.0.11", "")
    assert seen == [(home / "lib" / "libsapnwrfc.so", rfcsdk.TIMEOUT)]
    assert rfcsdk.TIMEOUT == 5


def test_env_first_then_default(tmp_path, monkeypatch):
    default = sdk_dir(tmp_path / "varsayilan")
    monkeypatch.setattr(rfcsdk, "DEFAULT_HOME", default)
    ok = lambda lib, timeout: (True, "", "")  # noqa: E731
    # Ortamdaki yolda kütüphane yoksa varsayılan yola bakılır.
    st = rfcsdk.detect(environ={"SAPNWRFC_HOME": str(tmp_path / "bos")}, probe=ok)
    assert st.durum == "kurulu" and st.yol == str(default)
    env_home = sdk_dir(tmp_path / "ortam")
    st = rfcsdk.detect(environ={"SAPNWRFC_HOME": str(env_home)}, probe=ok)
    assert st.yol == str(env_home)


def test_timeout_is_broken(tmp_path, monkeypatch):
    home = sdk_dir(tmp_path / "sdk")

    def slow(*a, **kw):
        raise subprocess.TimeoutExpired("python", 5)
    monkeypatch.setattr(rfcsdk.subprocess, "run", slow)
    st = rfcsdk.detect(environ={"SAPNWRFC_HOME": str(home)})
    assert st.durum == "bozuk" and "5 sn" in st.neden


def test_subprocess_probe_loads_real_library(tmp_path):
    """Yüklenebilen gerçek bir paylaşımlı kütüphane (libc kopyası): kurulu, sürüm boş."""
    found = ctypes.util.find_library("c")
    libc = next((p for d in ("/lib/x86_64-linux-gnu", "/lib64", "/usr/lib64", "/lib")
                 if found and (p := Path(d) / found).is_file()), None)
    if libc is None:
        pytest.skip("libc bulunamadı")
    home = sdk_dir(tmp_path / "sdk", content=None)
    shutil.copy(libc, home / "lib" / "libsapnwrfc.so")
    st = rfcsdk.detect(environ={"SAPNWRFC_HOME": str(home)})
    assert (st.durum, st.surum) == ("kurulu", "")


def test_subprocess_gets_ld_library_path(tmp_path, monkeypatch):
    home = sdk_dir(tmp_path / "sdk")
    calls = []

    def fake_run(cmd, **kw):
        calls.append((cmd, kw))
        return subprocess.CompletedProcess(cmd, 0, '{"ok": true, "version": "7.50.11"}\n', "")
    monkeypatch.setattr(rfcsdk.subprocess, "run", fake_run)
    st = rfcsdk.detect(environ={"SAPNWRFC_HOME": str(home), "PATH": "/usr/bin"})
    assert (st.durum, st.surum) == ("kurulu", "7.50.11")
    cmd, kw = calls[0]
    assert cmd[0] == rfcsdk.sys.executable and "-c" in cmd
    assert kw["timeout"] == 5 and kw["env"]["LD_LIBRARY_PATH"] == str(home / "lib")


def test_cache_reuses_result_within_ttl(tmp_path):
    clock = [100.0]
    calls = []

    def fake_detect():
        calls.append(clock[0])
        return rfcsdk.SdkStatus("eksik", "/x", "", "yok")
    cache = rfcsdk.CachedDetector(ttl=60, detect=fake_detect, clock=lambda: clock[0])
    assert cache.get().durum == "eksik"
    clock[0] += 59
    cache.get()
    assert len(calls) == 1
    clock[0] += 2
    cache.get()
    assert len(calls) == 2
    assert rfcsdk.CACHE_SECONDS == 60


def test_cache_refresh_does_not_block_other_callers():
    """Süresi dolunca tek istek yeniler; o sürerken diğerleri eski değeri hemen alır."""
    clock = [0.0]
    old = rfcsdk.SdkStatus("eksik", "/x", "", "yok")
    new = rfcsdk.SdkStatus("kurulu", "/x", "1.2.3", "")
    started, release = threading.Event(), threading.Event()
    results = iter([old, new])
    calls = []

    def slow_detect():
        value = next(results)
        calls.append(value)
        if value is new:
            started.set()
            assert release.wait(10)
        return value
    cache = rfcsdk.CachedDetector(ttl=60, detect=slow_detect, clock=lambda: clock[0])
    assert cache.get() is old
    clock[0] += 61
    out = {}
    t = threading.Thread(target=lambda: out.setdefault("a", cache.get()))
    t.start()
    assert started.wait(10)
    got = []
    t2 = threading.Thread(target=lambda: got.append(cache.get()))
    t2.start()
    t2.join(2)
    assert not t2.is_alive() and got == [old]     # beklemedi, eski değer
    release.set()
    t.join(10)
    assert out["a"] is new and cache.get() is new and len(calls) == 2


def test_cache_retries_after_detect_error():
    calls = []

    def flaky():
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("geçici")
        return rfcsdk.SdkStatus("eksik", "/x", "", "yok")
    cache = rfcsdk.CachedDetector(ttl=60, detect=flaky, clock=lambda: 0.0)
    st = cache.get()                       # istisna dışarı çıkmaz: Bozuk + neden
    assert st.durum == "bozuk" and "geçici" in st.neden
    assert cache.get().durum == "eksik"    # hata önbelleğe alınmaz, sonraki istek yeniler


def test_cli_rfcsdk_missing_exit_1(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(rfcsdk, "DEFAULT_HOME", tmp_path / "yok")
    monkeypatch.delenv("SAPNWRFC_HOME", raising=False)
    assert main(["rfcsdk"]) == 1
    out = capsys.readouterr().out
    assert "RFC SDK: Eksik" in out and str(tmp_path / "yok") in out


def test_cli_rfcsdk_installed_exit_0(monkeypatch, capsys):
    monkeypatch.setattr(rfcsdk, "detect",
                        lambda: rfcsdk.SdkStatus("kurulu", "/opt/sdk", "7.50.11", ""))
    assert main(["rfcsdk"]) == 0
    out = capsys.readouterr().out
    assert "RFC SDK: Kurulu (sürüm 7.50.11)" in out and "/opt/sdk" in out


def test_cli_rfcsdk_broken_exit_1(tmp_path, monkeypatch, capsys):
    home = sdk_dir(tmp_path / "sdk")
    monkeypatch.setenv("SAPNWRFC_HOME", str(home))
    assert main(["rfcsdk"]) == 1
    assert "RFC SDK: Bozuk" in capsys.readouterr().out


# --- erişilemeyen SDK klasörü (izin) ---

def lock(tmp_path, monkeypatch, locked: Path):
    """locked dizinine girilemesin: root değilsek gerçekten 000, root isek os.stat/os.access yaması."""
    import os
    if os.geteuid() != 0:
        locked.chmod(0)
        return lambda: locked.chmod(0o755)
    real_stat, real_access = os.stat, os.access

    def inside(p):
        try:
            return Path(os.fsdecode(p)).is_relative_to(locked) and Path(os.fsdecode(p)) != locked
        except TypeError:
            return False

    def fake_stat(p, *a, **kw):
        if inside(p):
            raise PermissionError(13, "Permission denied", str(p))
        return real_stat(p, *a, **kw)

    def fake_access(p, mode, *a, **kw):
        if inside(p):
            return False
        return real_access(p, mode, *a, **kw)
    monkeypatch.setattr(os, "stat", fake_stat)
    monkeypatch.setattr(os, "access", fake_access)
    return lambda: None


@pytest.fixture
def locked_sdk(tmp_path, monkeypatch):
    """<tmp>/sap (girilemez)/nwrfcsdk/lib/libsapnwrfc.so"""
    home = sdk_dir(tmp_path / "sap" / "nwrfcsdk")
    unlock = lock(tmp_path, monkeypatch, tmp_path / "sap")
    yield home
    unlock()


def test_permission_denied_is_broken_not_exception(locked_sdk, tmp_path, monkeypatch):
    monkeypatch.setattr(rfcsdk, "DEFAULT_HOME", locked_sdk)
    st = rfcsdk.detect(environ={}, probe=never)
    assert st.durum == "bozuk" and st.yol == str(locked_sdk) and st.surum == ""
    assert st.neden.startswith(f"SDK klasörüne erişilemiyor (izin): {locked_sdk}.")
    assert f"chmod a+rX {tmp_path / 'sap'} && chmod -R a+rX" in st.neden
    assert "\n" not in st.neden and len(st.neden) <= rfcsdk.REASON_MAX


def test_access_reason_default_path_full_command():
    reason = rfcsdk.access_reason(Path("/usr/local/sap/nwrfcsdk"))
    assert reason == ("SDK klasörüne erişilemiyor (izin): /usr/local/sap/nwrfcsdk. Servis "
                      "kullanıcısının okuyabilmesi için: chmod a+rX /usr/local/sap && "
                      "chmod -R a+rX /usr/local/sap/nwrfcsdk")
    assert len(reason) <= rfcsdk.REASON_MAX
    assert "chmod a+rX /opt/sap && chmod -R a+rX /opt/sap/nwrfcsdk" in \
        rfcsdk.access_reason(Path("/opt/sap/nwrfcsdk"))


def test_permission_denied_first_candidate_stops_search(locked_sdk, tmp_path, monkeypatch):
    """İlk aday erişilemezse sonraki (sağlam) adaya sessizce geçilmez."""
    monkeypatch.setattr(rfcsdk, "DEFAULT_HOME", sdk_dir(tmp_path / "varsayilan"))
    st = rfcsdk.detect(environ={"SAPNWRFC_HOME": str(locked_sdk)}, probe=never)
    assert st.durum == "bozuk" and st.yol == str(locked_sdk) and "izin" in st.neden


def test_unreadable_library_is_permission_broken(tmp_path, monkeypatch):
    import os
    home = sdk_dir(tmp_path / "sdk")
    lib = home / "lib" / "libsapnwrfc.so"
    monkeypatch.setattr(os, "access", lambda p, m, *a, **k: False)
    st = rfcsdk.detect(environ={"SAPNWRFC_HOME": str(home)}, probe=never)
    assert st.durum == "bozuk" and "izin" in st.neden and str(lib) not in st.yol


def test_probe_oserror_and_unexpected_errors_do_not_escape(tmp_path):
    home = sdk_dir(tmp_path / "sdk")

    def boom(lib, timeout):
        raise PermissionError(13, "Permission denied", str(lib))
    st = rfcsdk.detect(environ={"SAPNWRFC_HOME": str(home)}, probe=boom)
    assert st.durum == "bozuk" and "Permission denied" in st.neden

    def weird(lib, timeout):
        raise ValueError("garip")
    st = rfcsdk.detect(environ={"SAPNWRFC_HOME": str(home)}, probe=weird)
    assert st.durum == "bozuk" and "garip" in st.neden


def test_other_oserror_on_stat_is_broken(tmp_path, monkeypatch):
    import os
    home = sdk_dir(tmp_path / "sdk")

    def eio(p, *a, **kw):
        raise OSError(5, "Input/output error", str(p))
    monkeypatch.setattr(os, "stat", eio)
    st = rfcsdk.detect(environ={"SAPNWRFC_HOME": str(home)}, probe=never)
    assert st.durum == "bozuk" and "Input/output error" in st.neden


def test_cli_rfcsdk_permission_denied_no_traceback(locked_sdk, monkeypatch, capsys):
    monkeypatch.setattr(rfcsdk, "DEFAULT_HOME", locked_sdk)
    monkeypatch.delenv("SAPNWRFC_HOME", raising=False)
    assert main(["rfcsdk"]) == 1
    cap = capsys.readouterr()
    assert "RFC SDK: Bozuk" in cap.out and "SDK klasörüne erişilemiyor (izin)" in cap.out
    assert "chmod -R a+rX" in cap.out
    assert "Traceback" not in cap.out + cap.err


def test_cli_rfcsdk_unexpected_detect_error(monkeypatch, capsys):
    def boom():
        raise RuntimeError("beklenmedik")
    monkeypatch.setattr(rfcsdk, "detect", boom)
    assert main(["rfcsdk"]) == 1
    cap = capsys.readouterr()
    assert "RFC SDK: Bozuk" in cap.out and "beklenmedik" in cap.out
    assert "Traceback" not in cap.out + cap.err
