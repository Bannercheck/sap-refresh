import hashlib
import json
import re

import pytest

from app.steps.diff import TableDiff, diff_tables, mask_rows


def test_mask_rows_hashes_value():
    rows = [{"U": "a", "P": "gizli123"}, {"U": "b", "P": "gizli123"}]
    out = mask_rows(["U", "P"], rows, ["P"])
    expected = "sha256:" + hashlib.sha256(b"gizli123").hexdigest()[:12]
    assert out[0]["P"] == expected
    assert re.fullmatch(r"sha256:[0-9a-f]{12}", out[0]["P"])
    assert out[0]["P"] == out[1]["P"]
    assert out[0]["U"] == "a"
    assert "gizli123" not in json.dumps(out)
    assert rows[0]["P"] == "gizli123"   # girdi değişmez


def test_mask_rows_unknown_column():
    with pytest.raises(ValueError):
        mask_rows(["U"], [{"U": "a"}], ["PASWORD"])


def test_diff_added_removed_changed():
    pre = [{"K": "1", "V": "a"}, {"K": "2", "V": "b"}, {"K": "3", "V": "c"}]
    post = [{"K": "1", "V": "a"}, {"K": "2", "V": "B"}, {"K": "4", "V": "d"}]
    d = diff_tables(pre, post, ["K"])
    assert d.added == [{"K": "4", "V": "d"}]
    assert d.removed == [{"K": "3", "V": "c"}]
    assert d.changed == [{"key": {"K": "2"}, "columns": {"V": ["b", "B"]}}]
    assert not d.is_empty


def test_diff_empty_empty():
    d = diff_tables([], [], ["K"])
    assert d == TableDiff(added=[], removed=[], changed=[])
    assert d.is_empty


def test_diff_empty_pre_all_added():
    post = [{"K": "1"}, {"K": "2"}]
    d = diff_tables([], post, ["K"])
    assert d.added == post and d.removed == [] and d.changed == []


def test_diff_no_keys_uses_all_columns():
    pre = [{"A": "1", "B": "x"}]
    post = [{"A": "1", "B": "y"}]
    d = diff_tables(pre, post, [])
    assert d.changed == []
    assert d.added == [{"A": "1", "B": "y"}]
    assert d.removed == [{"A": "1", "B": "x"}]


def test_diff_no_keys_duplicates_counted():
    row = {"A": "1"}
    d = diff_tables([row], [row, row], [])
    assert d.added == [row] and d.removed == []
