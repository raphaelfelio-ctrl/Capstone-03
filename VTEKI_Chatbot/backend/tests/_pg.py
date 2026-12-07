"""Menyiapkan database PostgreSQL sementara untuk pengujian.

Setiap file uji membuat schema acak (mis. `vteki_test_ab12cd34`) di database yang ditunjuk
TEST_DATABASE_URL (atau DATABASE_URL bila tidak diisi), lalu menghapusnya saat uji selesai,
sehingga data aplikasi di schema `public` tidak tersentuh.

Modul ini harus diimpor SEBELUM modul `app` mana pun.
"""
import atexit
import os
import secrets

from dotenv import load_dotenv

load_dotenv()

URL = (os.getenv("TEST_DATABASE_URL") or os.getenv("DATABASE_URL") or "").strip()
if not URL:
    raise SystemExit("Isi TEST_DATABASE_URL (atau DATABASE_URL) dengan alamat PostgreSQL sebelum menjalankan uji.")

import psycopg  # noqa: E402

SCHEMA = f"vteki_test_{secrets.token_hex(4)}"

with psycopg.connect(URL, autocommit=True) as _con:
    _con.execute(f"CREATE SCHEMA {SCHEMA}")

os.environ["DATABASE_URL"] = URL
os.environ["DATABASE_SCHEMA"] = SCHEMA


@atexit.register
def _drop_schema() -> None:
    try:
        from app.db import close_pool

        close_pool()
    except Exception:
        pass
    with psycopg.connect(URL, autocommit=True) as con:
        con.execute(f"DROP SCHEMA IF EXISTS {SCHEMA} CASCADE")
