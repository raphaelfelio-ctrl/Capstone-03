"""Memindahkan data lama dari file SQLite (vteki.db) ke database PostgreSQL di DATABASE_URL.

Cukup dijalankan SEKALI, dari folder backend:

    python -m scripts.migrate_sqlite_to_postgres                 # memakai ./vteki.db
    python -m scripts.migrate_sqlite_to_postgres path/ke/vteki.db
    python -m scripts.migrate_sqlite_to_postgres --force         # timpa data yang sudah ada

Langkahnya: membuat skema di PostgreSQL, mengosongkan tabel tujuan (dengan --force bila
sudah berisi data), menyalin seluruh baris tabel demi tabel, lalu menyetel ulang penghitung
ID otomatis agar data baru melanjutkan nomor terakhir. Kolom yang hanya ada di salah satu
sisi dilewati. File SQLite tidak diubah sama sekali.
"""
from __future__ import annotations

import argparse
import sqlite3
import sys
from pathlib import Path

from app.db import TABLES, close_pool, connect, create_schema


def _sqlite_columns(src: sqlite3.Connection, table: str) -> list[str]:
    return [r[1] for r in src.execute(f"PRAGMA table_info({table})")]


def _pg_columns(c, table: str) -> dict[str, str]:
    rows = c.execute(
        """SELECT column_name, data_type FROM information_schema.columns
           WHERE table_schema = current_schema() AND table_name = ?""",
        (table,),
    ).fetchall()
    return {r["column_name"]: r["data_type"] for r in rows}


def _convert(value, pg_type: str):
    # SQLite tidak ketat soal tipe data; samakan nilainya dengan tipe kolom PostgreSQL.
    if value is None:
        return None
    if pg_type in ("bigint", "integer", "smallint"):
        if isinstance(value, str):
            value = value.strip()
            return int(float(value)) if value else None
        return int(value)
    if pg_type in ("double precision", "real", "numeric"):
        return float(value) if value != "" else None
    if pg_type == "text":
        if isinstance(value, bytes):
            return value.decode("utf-8", errors="replace")
        return str(value)
    return value


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("sqlite_path", nargs="?", default="vteki.db", help="lokasi file SQLite lama (default: ./vteki.db)")
    ap.add_argument("--force", action="store_true", help="kosongkan tabel PostgreSQL yang sudah berisi data")
    args = ap.parse_args()

    path = Path(args.sqlite_path)
    if not path.is_file():
        print(f"File SQLite tidak ditemukan: {path.resolve()}")
        return 1

    src = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    src_tables = {r[0] for r in src.execute("SELECT name FROM sqlite_master WHERE type='table'")}

    with connect() as c:
        create_schema(c)

        filled = [t for t in TABLES if c.execute(f"SELECT 1 FROM {t} LIMIT 1").fetchone()]
        if filled and not args.force:
            print("Tabel PostgreSQL berikut sudah berisi data: " + ", ".join(filled))
            print("Jalankan ulang dengan --force untuk menimpanya (data di PostgreSQL akan dihapus).")
            return 1
        c.execute("TRUNCATE " + ", ".join(TABLES) + " RESTART IDENTITY CASCADE")

        for table in TABLES:
            if table not in src_tables:
                print(f"  - {table:<20} (tidak ada di SQLite, dilewati)")
                continue
            pg_cols = _pg_columns(c, table)
            cols = [col for col in _sqlite_columns(src, table) if col in pg_cols]
            rows = src.execute(f"SELECT {', '.join(cols)} FROM {table}").fetchall()
            if rows:
                placeholders = ", ".join("?" for _ in cols)
                c.executemany(
                    f"INSERT INTO {table} ({', '.join(cols)}) VALUES ({placeholders})",
                    [[_convert(v, pg_cols[col]) for v, col in zip(row, cols)] for row in rows],
                )
            print(f"  - {table:<20} {len(rows)} baris")

            if "id" in pg_cols and c.execute("SELECT pg_get_serial_sequence(?, 'id')", (table,)).fetchone()[0]:
                c.execute(
                    f"SELECT setval(pg_get_serial_sequence(?, 'id'), COALESCE(MAX(id), 0) + 1, false) FROM {table}",
                    (table,),
                )

    src.close()
    close_pool()
    print("Selesai. Data SQLite sudah dipindahkan ke PostgreSQL.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
