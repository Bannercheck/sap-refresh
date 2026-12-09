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
