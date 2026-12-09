"""Bağlantı kurulumu (app.connect): yerel sahte SSH sunucusuna karşı uçtan uca."""

import logging
import shlex
import stat
from dataclasses import replace
from pathlib import Path

import asyncssh
import pytest

from app.connect import ConnectError, Connector, hana_manual_command
from app.engine.inventory import System
from app.engine.runner import SSHRunner
from tests.sshfake import PASSWORD, USER, FakeServer

SYSTEM = System(sid="XYZ", host="127.0.0.1", instance_no="00", schema="SAPHANADB",
                client="100", ssh_user=USER, ssh_key="/yok", hdb_key="XYZKEY",
                work_dir="/usr/sap/XYZ/refresh", neighbors=(), forbidden_sids=())


@pytest.fixture
def server(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    s = FakeServer(home).start()
    yield s
    s.stop()


@pytest.fixture
def conn(tmp_path, server):
    return Connector(known_hosts=tmp_path / "data" / "known_hosts",
                     keys_dir=tmp_path / "data" / "keys", port=server.port, timeout=10)


def mode(p: Path) -> int:
    return stat.S_IMODE(p.stat().st_mode)


def trust(conn, server):
    fp = conn.fetch_fingerprint(SYSTEM.host)
    conn.confirm_fingerprint(SYSTEM.host, fp)


# --- parmak izi ---

def test_fetch_fingerprint_is_sha256_and_not_written(conn, server):
    fp = conn.fetch_fingerprint(SYSTEM.host)
    assert fp == server.fingerprint and fp.startswith("SHA256:")
    assert not conn.known_hosts.exists()
    assert not conn.is_known(SYSTEM.host)


def test_confirm_writes_known_hosts_600(conn, server):
    trust(conn, server)
    assert conn.is_known(SYSTEM.host)
    assert mode(conn.known_hosts) == 0o600
    line = conn.known_hosts.read_text().strip()
    assert line.startswith(f"[127.0.0.1]:{server.port} ssh-ed25519 ")
    trust(conn, server)  # ikinci onay çoğaltmaz
    assert len(conn.known_hosts.read_text().splitlines()) == 1


def test_confirm_with_wrong_fingerprint_rejected(conn, server):
    with pytest.raises(ConnectError, match="değişti"):
        conn.confirm_fingerprint(SYSTEM.host, "SHA256:baska")
    assert not conn.is_known(SYSTEM.host)


def test_unconfirmed_host_refused_with_password_and_key(conn, server):
    with pytest.raises(ConnectError, match="parmak izi"):
        conn.install_key(SYSTEM, PASSWORD)
    with pytest.raises(ConnectError, match="parmak izi"):
        conn.test(SYSTEM)
    with pytest.raises(ConnectError, match="parmak izi"):
        conn.install_hdb_key(SYSTEM, "SYSTEM", "127.0.0.1:30015", "x")
    assert server.commands == [] and server.password_logins == 0


def test_changed_host_key_refused(conn, server, tmp_path):
    other = asyncssh.generate_private_key("ssh-ed25519").export_public_key("openssh").decode()
    conn.known_hosts.parent.mkdir(parents=True)
    conn.known_hosts.write_text(f"[127.0.0.1]:{server.port} {other}")
    with pytest.raises(ConnectError):
        conn.install_key(SYSTEM, PASSWORD)
    assert server.password_logins == 0


# --- SSH anahtarı ---

def test_install_key_creates_pair_and_authorized_keys(conn, server):
    trust(conn, server)
    conn.install_key(SYSTEM, PASSWORD)
    key = conn.key_path(SYSTEM.sid)
    assert key == conn.keys_dir / "XYZ_ed25519"
    assert mode(conn.keys_dir) == 0o700 and mode(key) == 0o600
    pub = Path(str(key) + ".pub").read_text().split()[:2]
    lines = server.authorized_keys.read_text().splitlines()
    assert [line.split()[:2] for line in lines] == [pub]
    assert mode(server.authorized_keys) == 0o600 and mode(server.authorized_keys.parent) == 0o700
    assert server.password_logins == 1 and server.key_logins >= 1
    assert server.commands[-1].endswith("true")


def test_install_key_twice_does_not_duplicate(conn, server):
    trust(conn, server)
    server.authorized_keys.parent.mkdir(mode=0o700)
    server.authorized_keys.write_text("ssh-ed25519 AAAAbaskaanahtar diger")  # sonda \n yok
    conn.install_key(SYSTEM, PASSWORD)
    first = conn.key_path(SYSTEM.sid).read_bytes()
    conn.install_key(SYSTEM, PASSWORD)
    assert conn.key_path(SYSTEM.sid).read_bytes() == first  # anahtar yeniden üretilmez
    lines = server.authorized_keys.read_text().splitlines()
    assert len(lines) == 2 and lines[0] == "ssh-ed25519 AAAAbaskaanahtar diger"


def test_wrong_password_error_without_password(conn, server, caplog):
    trust(conn, server)
    secret = "Yanlis-Parola-987"
    caplog.set_level(logging.DEBUG)
    with pytest.raises(ConnectError) as exc:
        conn.install_key(SYSTEM, secret)
    assert "parola" in str(exc.value).lower()
    assert secret not in str(exc.value) and secret not in repr(exc.value.__cause__)
    assert secret not in caplog.text
    assert not server.authorized_keys.exists()


def test_password_never_in_commands(conn, server):
    trust(conn, server)
    conn.install_key(SYSTEM, PASSWORD)
    assert not any(PASSWORD in c for c in server.commands)


# --- HANA anahtarı ---

def test_install_hdb_key_password_via_stdin_pty(conn, server):
    trust(conn, server)
    conn.install_key(SYSTEM, PASSWORD)
    secret = "Hana-Gizli-1;rm -rf /"
    conn.install_hdb_key(SYSTEM, "SYSTEM", "hana01.ornek:30015", secret)
    cmd = server.commands[-1]
    assert "hdbuserstore SET XYZKEY hana01.ornek:30015 SYSTEM" in cmd
    assert secret not in cmd and not any(secret in c for c in server.commands)
    assert server.stdin[-1].rstrip("\r\n") == secret
    assert server.ptys[-1] is True


def test_install_hdb_key_failure_gives_manual_command_without_password(conn, server):
    trust(conn, server)
    conn.install_key(SYSTEM, PASSWORD)
    server.hdbuserstore_exit = 1
    secret = "Hana-Gizli-2"
    with pytest.raises(ConnectError) as exc:
        conn.install_hdb_key(SYSTEM, "SYSTEM", "hana01:30015", secret)
    assert secret not in str(exc.value)
    assert exc.value.manual == "hdbuserstore SET XYZKEY hana01:30015 SYSTEM"
    assert hana_manual_command(SYSTEM, "SYSTEM", "hana01:30015") == exc.value.manual


@pytest.mark.parametrize("db_user,hostport", [
    ("SYSTEM; rm -rf /", "h:30015"), ("$(id)", "h:30015"), ("", "h:30015"),
    ("SYSTEM", "h;id:30015"), ("SYSTEM", "h:99999"), ("SYSTEM", "h"), ("SYSTEM", "h:30015 x"),
    ("SYS TEM", "h:30015"), ("SYSTEM", "-oProxy:1"),
])
def test_hdb_key_injection_inputs_rejected(conn, server, db_user, hostport):
    trust(conn, server)
    with pytest.raises(ConnectError):
        conn.install_hdb_key(SYSTEM, db_user, hostport, "x")
    assert not any("hdbuserstore" in c for c in server.commands)


# --- bağlantı sınaması ---

def test_connection_test_reports_each_check(conn, server):
    trust(conn, server)
    conn.install_key(SYSTEM, PASSWORD)
    results = conn.test(SYSTEM)
    assert [(r.name, r.ok) for r in results] == [("sapcontrol", True), ("hdbsql", True)]
    assert any("sapcontrol -nr 00 -function GetProcessList" in c for c in server.commands)
    inner = [shlex.split(c)[-1] for c in server.commands if c.startswith("bash -lc")]
    assert "hdbsql -U XYZKEY -x -a 'SELECT 1 FROM DUMMY'" in inner


def test_connection_test_failures_shown(conn, server):
    trust(conn, server)
    conn.install_key(SYSTEM, PASSWORD)
    server.sapcontrol_exit = 4
    server.hdbsql_out = "x" * 2000
    sap, hdb = conn.test(SYSTEM)
    assert not sap.ok and "4" in sap.text
    assert not hdb.ok and len(hdb.text) <= 600


def test_connection_test_without_key_fails_clearly(conn, server):
    trust(conn, server)
    with pytest.raises(ConnectError, match="anahtar"):
        conn.test(SYSTEM)


# --- SSHRunner ---

def test_ssh_runner_known_hosts_optional(tmp_path):
    assert SSHRunner(SYSTEM)._known_hosts() == ()
    missing = SSHRunner(SYSTEM, known_hosts=tmp_path / "yok")
    assert missing._known_hosts() == ()
    kh = tmp_path / "known_hosts"
    pub = asyncssh.generate_private_key("ssh-ed25519").export_public_key("openssh").decode()
    kh.write_text(f"127.0.0.1 {pub}")
    known = SSHRunner(SYSTEM, known_hosts=kh)._known_hosts()
    assert isinstance(known, asyncssh.SSHKnownHosts)
    assert known.match("127.0.0.1", "127.0.0.1", 22)[0]


def test_runner_works_with_tool_known_hosts(conn, server):
    trust(conn, server)
    conn.install_key(SYSTEM, PASSWORD)
    system = replace(SYSTEM, ssh_key=str(conn.key_path(SYSTEM.sid)))
    runner = SSHRunner(system, known_hosts=conn.known_hosts, port=server.port)
    assert runner.run("echo merhaba").stdout == "merhaba\n"


def test_default_runner_factory_uses_tool_known_hosts(tmp_path):
    from app.service import Paths, with_known_hosts
    paths = Paths(tmp_path / "inv", tmp_path / "steps", tmp_path / "data")
    factory = with_known_hosts(SSHRunner, paths)
    runner = factory(SYSTEM)
    assert isinstance(runner, SSHRunner) and runner._known_hosts_file == paths.known_hosts
    custom = lambda system: "x"  # noqa: E731
    assert with_known_hosts(custom, paths) is custom


# --- gizleme (önce gizle, sonra kırp) ---

def test_scrub_before_truncate_and_stripped_password():
    from app.connect import _clean
    from app.steps.check import STDOUT_LIMIT
    secret = "  Gizli-Parola-1  "
    text = "x" * (STDOUT_LIMIT - 5) + "Gizli-Parola-1 sonu"
    out = _clean(text, secret)
    assert "Gizli" not in out and "***" in out
    assert "Gizli-Parola-1" not in _clean("hata: Gizli-Parola-1", secret)
    assert _clean("hata: tamam", "abc") == ""  # kısa parola: çıktı tümüyle bastırılır
    assert _clean("satır1\nsatır2", None) == "satır1 | satır2"


def test_short_password_does_not_mangle_messages(conn, server):
    trust(conn, server)
    with pytest.raises(ConnectError) as exc:
        conn.install_key(SYSTEM, "ar")
    # Sabit metin gizlemeyle bozulmaz ("başarısız" içinde "ar" var).
    assert "kimlik doğrulama başarısız" in str(exc.value)


def test_ensure_key_race_uses_existing(conn, monkeypatch):
    path = conn.ensure_key(SYSTEM.sid)
    first = path.read_bytes()
    monkeypatch.setattr(Path, "exists", lambda self: False)
    assert conn.ensure_key(SYSTEM.sid) == path
    assert path.read_bytes() == first


# --- parmak izi değişimi ---

def _write_other_key(conn, server):
    other = asyncssh.generate_private_key("ssh-ed25519").export_public_key("openssh").decode()
    conn.known_hosts.parent.mkdir(parents=True, exist_ok=True)
    conn.known_hosts.write_text(f"10.0.0.5 {other}[127.0.0.1]:{server.port} {other}")
    return asyncssh.import_public_key(other).get_fingerprint("sha256")


def test_confirm_on_known_host_with_different_fingerprint_errors(conn, server):
    old_fp = _write_other_key(conn, server)
    with pytest.raises(ConnectError, match="Sunucu anahtarı değişti"):
        conn.confirm_fingerprint(SYSTEM.host, server.fingerprint)
    assert conn.known_fingerprint(SYSTEM.host) == old_fp


def test_replace_fingerprint_rewrites_atomically(conn, server):
    old_fp = _write_other_key(conn, server)
    with pytest.raises(ConnectError):
        conn.replace_fingerprint(SYSTEM.host, "SHA256:sahte", old_fp)
    with pytest.raises(ConnectError, match="Kayıtlı"):
        conn.replace_fingerprint(SYSTEM.host, server.fingerprint, "SHA256:baska-eski")
    conn.replace_fingerprint(SYSTEM.host, server.fingerprint, old_fp)
    assert conn.known_fingerprint(SYSTEM.host) == server.fingerprint
    lines = conn.known_hosts.read_text().splitlines()
    assert len(lines) == 2 and lines[0].startswith("10.0.0.5 ")
    assert mode(conn.known_hosts) == 0o600
    assert not list(conn.known_hosts.parent.glob(".known_hosts*"))


def test_forget_host_removes_only_that_entry(conn, server):
    _write_other_key(conn, server)
    conn.forget(SYSTEM.host)
    assert not conn.is_known(SYSTEM.host)
    assert conn.known_hosts.read_text().startswith("10.0.0.5 ")


def test_connector_ignores_user_ssh_config():
    c = Connector(known_hosts=Path("/k"), keys_dir=Path("/d"))
    opts = c._opts(SYSTEM)
    assert opts["config"] == [] and opts["agent_path"] is None
    assert opts["known_hosts"] == "/k"


# --- SSHRunner yalıtımı ---

def test_ssh_runner_uses_only_tool_known_hosts(tmp_path, monkeypatch):
    home = tmp_path / "home"
    (home / ".ssh").mkdir(parents=True)
    pub = asyncssh.generate_private_key("ssh-ed25519").export_public_key("openssh").decode()
    (home / ".ssh" / "known_hosts").write_text(f"10.0.0.9 {pub}")
    monkeypatch.setenv("HOME", str(home))
    kh = tmp_path / "known_hosts"
    kh.write_text(f"127.0.0.1 {pub}")
    runner = SSHRunner(SYSTEM, known_hosts=kh)
    known = runner._known_hosts()
    assert known.match("127.0.0.1", "127.0.0.1", 22)[0]
    assert not known.match("10.0.0.9", "10.0.0.9", 22)[0]
    opts = runner._options()
    assert opts["agent_path"] is None and opts["config"] == []
    plain = SSHRunner(SYSTEM, known_hosts=tmp_path / "yok")._options()
    assert "agent_path" not in plain and "config" not in plain and plain["known_hosts"] == ()


def test_replace_accepts_unreadable_known_entry(conn, server):
    from app.connect import UNREADABLE
    conn.known_hosts.parent.mkdir(parents=True, exist_ok=True)
    conn.known_hosts.write_text(f"10.0.0.5 bozuk\n[127.0.0.1]:{server.port} ssh-ed25519 bozuk!!\n")
    assert conn.is_known(SYSTEM.host) and conn.known_fingerprint(SYSTEM.host) is None
    conn.replace_fingerprint(SYSTEM.host, server.fingerprint, UNREADABLE)
    assert conn.known_fingerprint(SYSTEM.host) == server.fingerprint
    assert conn.known_hosts.read_text().startswith("10.0.0.5 bozuk\n")


def test_concurrent_append_and_rewrite_lose_no_lines(conn, monkeypatch):
    import threading
    import time
    conn.known_hosts.parent.mkdir(parents=True, exist_ok=True)
    conn.known_hosts.write_text("")
    real_lines = Connector._lines

    def slow_lines(self):
        lines = real_lines(self)
        time.sleep(0.02)  # okuma ile yazma arasına başka yazım girsin
        return lines
    monkeypatch.setattr(Connector, "_lines", slow_lines)
    hosts = [f"10.0.1.{i}" for i in range(20)]
    entry = conn._entry("10.9.9.9")

    def append(i, h):
        time.sleep(0.005 * i)  # yeniden yazımlar okurken araya girsin
        conn._append_line(f"{h} ssh-ed25519 AAAA{i}")
    threads = [threading.Thread(target=conn._rewrite, args=("10.9.9.9", f"{entry} x {i}"))
               for i in range(5)]
    threads += [threading.Thread(target=append, args=(i, h)) for i, h in enumerate(hosts)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    first = {line.split()[0] for line in conn.known_hosts.read_text().splitlines()}
    assert first == set(hosts) | {entry}
    assert len(conn.known_hosts.read_text().splitlines()) == 21
