"""hdbsql ile salt okunur tablo sorgusu: komut üretimi ve CSV çıktısının ayrıştırılması.

Bayraklar (-x: ek bilgi yok, -j: sayfalama yok) Faz 0'da doğrulanacak;
değişirse yalnızca bu dosya değişir.
"""

import csv
import io
import shlex


def build_query_command(hdb_key: str, schema: str, table: str, where: str | None = None) -> str:
    sql = f'SELECT * FROM "{schema}"."{table}"'
    if where:
        sql += f" WHERE {where}"
    return f"hdbsql -U {hdb_key} -x -j {shlex.quote(sql)}"


def build_scalar_command(hdb_key: str, sql: str) -> str:
    """Tek değerli sorgu (ör. bağlantı sınaması): -a başlık satırı yazdırmaz."""
    return f"hdbsql -U {hdb_key} -x -a {shlex.quote(sql)}"


def parse_rows(stdout: str) -> tuple[list[str], list[dict[str, str]]]:
    """İlk satır kolon adları, sonrası virgülle ayrılmış değerler (metinler çift tırnaklı).

    NULL değeri hdbsql'in yazdığı gibi ("?") saklanır.
    """
    records = [r for r in csv.reader(io.StringIO(stdout, newline="")) if r]
    if not records:
        return [], []
    columns = records[0]
    rows: list[dict[str, str]] = []
    for n, rec in enumerate(records[1:], start=2):
        if len(rec) != len(columns):
            raise ValueError(
                f"hdbsql çıktısı ayrıştırılamadı: {n}. kayıtta {len(rec)} değer var, "
                f"{len(columns)} kolon bekleniyordu"
            )
        rows.append(dict(zip(columns, rec)))
    return columns, rows
