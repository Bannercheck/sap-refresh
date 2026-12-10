"""Kurulum betiklerinin yol denetimi (valid_path): bash ile, betiklerden çıkarılan işlevle."""

import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ["packaging/install.sh", "packaging/sap-refresh-update", "packaging/uninstall.sh"]


def valid(script: str, value: str) -> bool:
    prog = ('source <(sed -n -e "/^die()/p" -e "/^valid_path()/,/^}/p" "$1"); '
            'valid_path YOL "$2"')
    r = subprocess.run(["bash", "-c", prog, "x", str(ROOT / script), value],
                       capture_output=True, text=True)
    return r.returncode == 0


@pytest.mark.parametrize("script", SCRIPTS)
@pytest.mark.parametrize("value,ok", [
    ("/opt/sap-refresh", True),
    ("/opt/a%b", False),             # systemd özel ifadesi (%h, %i ...)
    ("/var/lib/sap%h", False),
    ("/opt/a b", False),
    ("opt/goreli", False),
])
def test_valid_path(script, value, ok):
    assert valid(script, value) is ok
