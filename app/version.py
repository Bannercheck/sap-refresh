"""Uygulama sürümü: paket kökündeki VERSION dosyası (derlemede yazılır), yoksa pyproject + "-dev"."""

import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def get_version() -> str:
    try:
        text = (ROOT / "VERSION").read_text(encoding="utf-8").strip()
        if text:
            return text
    except OSError:
        pass
    try:
        with open(ROOT / "pyproject.toml", "rb") as f:
            return tomllib.load(f)["project"]["version"] + "-dev"
    except (OSError, KeyError, tomllib.TOMLDecodeError):
        return "0+unknown"
