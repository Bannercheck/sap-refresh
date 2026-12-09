"""Maskeleme ve iki tablo görüntüsü arasındaki fark."""

import hashlib
from dataclasses import dataclass


def _mask_value(value) -> str:
    return "sha256:" + hashlib.sha256(str(value).encode("utf-8")).hexdigest()[:12]


def mask_rows(columns: list[str], rows: list[dict], mask: list[str]) -> list[dict]:
    """mask kolonlarının değerini sha256:<ilk 12 hex> yapar; girdiyi değiştirmez."""
    unknown = [c for c in mask if c not in columns]
    if unknown:
        raise ValueError(f"tabloda olmayan mask kolonu: {', '.join(unknown)}")
    return [{k: (_mask_value(v) if k in mask else v) for k, v in row.items()} for row in rows]


@dataclass(frozen=True)
class TableDiff:
    added: list[dict]
    removed: list[dict]
    changed: list[dict]      # {"key": {...}, "columns": {kolon: [eski, yeni]}}

    @property
    def is_empty(self) -> bool:
        return not (self.added or self.removed or self.changed)


def diff_tables(pre: list[dict], post: list[dict], keys: list[str]) -> TableDiff:
    """keys boşsa tüm kolonlar anahtar sayılır (yalnızca added/removed çıkar)."""

    def key_cols(row: dict) -> list[str]:
        return list(keys) if keys else sorted(row)

    def key_of(row: dict) -> tuple:
        cols = key_cols(row)
        return tuple((c, row.get(c)) for c in cols)

    post_groups: dict[tuple, list[dict]] = {}
    for row in post:
        post_groups.setdefault(key_of(row), []).append(row)

    added: list[dict] = []
    removed: list[dict] = []
    changed: list[dict] = []
    for row in pre:
        group = post_groups.get(key_of(row))
        if not group:
            removed.append(row)
            continue
        new = group.pop(0)
        kc = key_cols(row)
        cols = [c for c in dict.fromkeys([*row, *new]) if c not in kc]
        delta = {c: [row.get(c), new.get(c)] for c in cols if row.get(c) != new.get(c)}
        if delta:
            changed.append({"key": {c: row.get(c) for c in kc}, "columns": delta})
    for row in post:
        group = post_groups.get(key_of(row))
        if group and group[0] is row:
            added.append(group.pop(0))
    return TableDiff(added=added, removed=removed, changed=changed)
