import shlex

import pytest

from app.steps.hdbsql import build_query_command, parse_rows


def test_build_query_command():
    cmd = build_query_command("K", "SAPHANADB", "T000")
    assert cmd == "hdbsql -U K -x -j " + shlex.quote('SELECT * FROM "SAPHANADB"."T000"')


def test_build_query_command_with_where_and_slash():
    cmd = build_query_command("K", "SAPHANADB", "/ABC/T", "MANDT = '100'")
    parts = shlex.split(cmd)
    assert parts[:5] == ["hdbsql", "-U", "K", "-x", "-j"]
    assert parts[5] == 'SELECT * FROM "SAPHANADB"."/ABC/T" WHERE MANDT = \'100\''
    assert len(parts) == 6


def test_parse_rows_quoting():
    # Review Focus 2: virgül, çift tırnak, tırnak içinde satır sonu
    out = 'ID,TEXT,N\n"1","a,b",5\n"2","de ""ki""",6\n"3","satır\nsonu",7\n'
    columns, rows = parse_rows(out)
    assert columns == ["ID", "TEXT", "N"]
    assert rows == [
        {"ID": "1", "TEXT": "a,b", "N": "5"},
        {"ID": "2", "TEXT": 'de "ki"', "N": "6"},
        {"ID": "3", "TEXT": "satır\nsonu", "N": "7"},
    ]


def test_parse_rows_header_only():
    assert parse_rows("A,B\n") == (["A", "B"], [])


def test_parse_rows_null_kept_as_question_mark():
    _, rows = parse_rows('A,B\n"x",?\n')
    assert rows == [{"A": "x", "B": "?"}]


def test_parse_rows_column_count_mismatch():
    with pytest.raises(ValueError):
        parse_rows('A,B\n"x"\n')
