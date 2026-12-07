"""Pengelolaan koneksi, pembuatan skema tabel, dan data awal database PostgreSQL.

Koneksi dibuka lewat *connection pool* (psycopg 3 + psycopg_pool) ke alamat di DATABASE_URL,
misalnya database Neon. Kode aplikasi tetap menulis query dengan placeholder `?`; fungsi
`_translate` di bawah mengubahnya menjadi `%s` sesuai format psycopg sebelum query dikirim.
"""
from __future__ import annotations

import re
import threading
from contextlib import contextmanager
from decimal import Decimal
from functools import lru_cache

import psycopg
from psycopg.adapt import Dumper
from psycopg.types.numeric import NumericLoader
from psycopg_pool import ConnectionPool

from .config import DATABASE_POOL_MAX, DATABASE_POOL_MIN, DATABASE_SCHEMA, DATABASE_URL

# Diekspor agar modul lain bisa menangkap pelanggaran constraint (UNIQUE, FK, dll.)
# tanpa perlu mengimpor psycopg secara langsung.
IntegrityError = psycopg.IntegrityError
DatabaseError = psycopg.Error


# Baris hasil query dibuat mirip sqlite3.Row: bisa diakses dengan indeks (`row[0]`)
# maupun nama kolom (`row["id"]`), dan bisa diubah menjadi dict lewat `dict(row)`.
class Row(tuple):
    __slots__ = ()
    _index: dict  # diisi per kelas oleh _row_factory

    def __getitem__(self, key):
        if isinstance(key, str):
            return tuple.__getitem__(self, self._index[key])
        return tuple.__getitem__(self, key)

    def keys(self):
        return list(self._index)

    def get(self, key, default=None):
        i = self._index.get(key)
        return default if i is None else tuple.__getitem__(self, i)


def _row_factory(cursor):
    desc = cursor.description
    if desc is None:
        return tuple
    index = {}
    for i, col in enumerate(desc):
        index.setdefault(col.name, i)
    cls = type("Row", (Row,), {"__slots__": (), "_index": index})
    return lambda values: cls(values)


# PostgreSQL mengembalikan SUM()/AVG() bertipe NUMERIC (Decimal di Python). Agar perilakunya
# sama dengan sebelumnya dan aman di-serialisasi ke JSON, nilai bulat dijadikan int, selain itu float.
class _NumberLoader(NumericLoader):
    def load(self, data):
        value = super().load(data)
        if isinstance(value, Decimal):
            if value == value.to_integral_value():
                return int(value)
            return float(value)
        return value


# Kolom penanda (flagged, is_read, dst.) bertipe BIGINT berisi 0/1, jadi nilai bool Python
# dikirim sebagai angka 0/1 agar bisa langsung disimpan ataupun dibandingkan.
class _BoolAsIntDumper(Dumper):
    oid = psycopg.adapters.types["int8"].oid

    def dump(self, obj):
        return b"1" if obj else b"0"


_PLACEHOLDER_RE = re.compile(r"'(?:[^']|'')*'|\?|%")


# Mengubah placeholder `?` menjadi `%s` (kecuali di dalam string literal) dan menggandakan
# tanda `%` (mis. pada pola LIKE 'CAS-%') karena psycopg memakai `%` sebagai penanda parameter.
@lru_cache(maxsize=1024)
def _translate(sql: str) -> str:
    def repl(m: re.Match) -> str:
        tok = m.group(0)
        if tok == "?":
            return "%s"
        if tok == "%":
            return "%%"
        return tok.replace("%", "%%")

    return _PLACEHOLDER_RE.sub(repl, sql)


class Connection:
    """Pembungkus tipis koneksi psycopg dengan antarmuka `execute()` seperti sqlite3."""

    def __init__(self, raw: psycopg.Connection):
        self.raw = raw

    def execute(self, sql: str, params=()):
        cur = self.raw.cursor()
        cur.execute(_translate(sql), tuple(params or ()))
        return cur

    def executemany(self, sql: str, seq):
        cur = self.raw.cursor()
        cur.executemany(_translate(sql), [tuple(p) for p in seq])
        return cur

    def executescript(self, sql: str) -> None:
        """Menjalankan beberapa perintah SQL sekaligus (tanpa parameter)."""
        self.raw.execute(sql)

    def commit(self) -> None:
        self.raw.commit()

    def rollback(self) -> None:
        self.raw.rollback()


def _configure(conn: psycopg.Connection) -> None:
    conn.row_factory = _row_factory
    conn.adapters.register_loader("numeric", _NumberLoader)
    conn.adapters.register_dumper(bool, _BoolAsIntDumper)


_pool: ConnectionPool | None = None
_pool_lock = threading.Lock()


def _get_pool() -> ConnectionPool:
    global _pool
    if _pool is None:
        with _pool_lock:
            if _pool is None:
                if not DATABASE_URL:
                    raise RuntimeError(
                        "DATABASE_URL belum diisi. Tambahkan alamat PostgreSQL (mis. dari Neon) ke backend/.env"
                    )
                kwargs: dict = {
                    "autocommit": False,
                    # prepare_threshold=None: aman dipakai lewat pooler PgBouncer (mis. URL -pooler Neon).
                    "prepare_threshold": None,
                }
                if DATABASE_SCHEMA:
                    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", DATABASE_SCHEMA):
                        raise RuntimeError("DATABASE_SCHEMA hanya boleh berisi huruf, angka, dan garis bawah.")
                    kwargs["options"] = f"-c search_path={DATABASE_SCHEMA}"
                _pool = ConnectionPool(
                    DATABASE_URL,
                    min_size=DATABASE_POOL_MIN,
                    max_size=DATABASE_POOL_MAX,
                    kwargs=kwargs,
                    configure=_configure,
                    check=ConnectionPool.check_connection,
                    open=True,
                    name="vteki",
                )
    return _pool


def close_pool() -> None:
    global _pool
    with _pool_lock:
        if _pool is not None:
            _pool.close()
            _pool = None


# Fungsi ini meminjam satu koneksi dari pool sebagai context manager. Jika blok selesai tanpa
# error, transaksi di-commit; jika terjadi error, transaksi di-rollback lalu error diteruskan.
@contextmanager
def connect():
    with _get_pool().connection() as raw:
        con = Connection(raw)
        try:
            yield con
            raw.commit()
        except BaseException:
            raw.rollback()
            raise


# menyimpan dan membaca pengaturan internal
# maupun penanda status migrasi aplikasi di dalam tabel app_meta.
def get_meta(c, key: str, default=None):
    row = c.execute("SELECT value FROM app_meta WHERE key=?", (key,)).fetchone()
    return row["value"] if row else default


def set_meta(c, key: str, value) -> None:
    c.execute(
        "INSERT INTO app_meta(key,value) VALUES(?,?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (key, str(value)),
    )


# Waktu disimpan sebagai teks UTC berformat 'YYYY-MM-DD HH:MM:SS' (sama seperti sebelumnya),
# sehingga perbandingan dan parsing tanggal di kode Python tidak perlu diubah.
SCHEMA_SQL = """
CREATE OR REPLACE FUNCTION utc_now_text() RETURNS TEXT
  LANGUAGE sql STABLE
  AS $$ SELECT to_char(timezone('UTC', now()), 'YYYY-MM-DD HH24:MI:SS') $$;

CREATE TABLE IF NOT EXISTS users (
  id BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
  email TEXT UNIQUE NOT NULL,
  name TEXT NOT NULL,
  role TEXT NOT NULL CHECK(role IN ('admin','customer')),
  password_hash TEXT NOT NULL,
  created_at TEXT DEFAULT utc_now_text(),
  guardrail_strikes BIGINT NOT NULL DEFAULT 0,
  ai_suspended BIGINT NOT NULL DEFAULT 0,
  phone TEXT DEFAULT '',
  txn_pin_hash TEXT DEFAULT '',
  pin_failed BIGINT NOT NULL DEFAULT 0,
  pin_locked_until TEXT,
  is_guest BIGINT NOT NULL DEFAULT 0,
  staff_role TEXT DEFAULT ''
);

CREATE TABLE IF NOT EXISTS sessions (
  token TEXT PRIMARY KEY,
  user_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  created_at TEXT DEFAULT utc_now_text(),
  al2_until TEXT,
  al3_until TEXT,
  otp_fail_streak BIGINT NOT NULL DEFAULT 0,
  otp_locked_until TEXT,
  channel TEXT NOT NULL DEFAULT 'web'
);

CREATE TABLE IF NOT EXISTS cases (
  id TEXT PRIMARY KEY,
  user_id BIGINT NOT NULL REFERENCES users(id),
  subject TEXT NOT NULL DEFAULT 'Percakapan baru',
  intent TEXT NOT NULL DEFAULT 'Inquiry',
  status TEXT NOT NULL DEFAULT 'Baru',
  priority TEXT NOT NULL DEFAULT 'Normal',
  risk BIGINT NOT NULL DEFAULT 0,
  created_at TEXT DEFAULT utc_now_text(),
  updated_at TEXT DEFAULT utc_now_text(),
  flagged BIGINT NOT NULL DEFAULT 0,
  ai_locked BIGINT NOT NULL DEFAULT 0,
  handoff_reason TEXT DEFAULT '',
  verified_level BIGINT NOT NULL DEFAULT 1,
  channel TEXT NOT NULL DEFAULT 'web',
  intent_code TEXT DEFAULT '',
  intent_confidence DOUBLE PRECISION DEFAULT 0,
  sentiment TEXT DEFAULT 'netral',
  urgency TEXT DEFAULT 'rendah',
  clarify_count BIGINT NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS messages (
  id BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
  case_id TEXT NOT NULL REFERENCES cases(id) ON DELETE CASCADE,
  sender TEXT NOT NULL,
  content TEXT NOT NULL,
  created_at TEXT DEFAULT utc_now_text(),
  meta TEXT DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS knowledge_documents (
  id BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
  title TEXT NOT NULL,
  filename TEXT NOT NULL,
  file_type TEXT NOT NULL DEFAULT 'md',
  sha256 TEXT NOT NULL,
  version BIGINT NOT NULL DEFAULT 1,
  status TEXT NOT NULL DEFAULT 'Aktif',
  chunk_count BIGINT NOT NULL DEFAULT 0,
  source_url TEXT DEFAULT '',
  checked_at TEXT DEFAULT '',
  raw_text TEXT NOT NULL DEFAULT '',
  uploaded_by TEXT DEFAULT '',
  created_at TEXT DEFAULT utc_now_text(),
  updated_at TEXT DEFAULT utc_now_text(),
  org_name TEXT DEFAULT ''
);

CREATE TABLE IF NOT EXISTS knowledge (
  id BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
  title TEXT NOT NULL,
  category TEXT NOT NULL DEFAULT 'FAQ',
  keywords TEXT DEFAULT '',
  body TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'Aktif',
  updated_at TEXT DEFAULT utc_now_text(),
  document_id BIGINT REFERENCES knowledge_documents(id) ON DELETE CASCADE,
  section TEXT DEFAULT '',
  kind TEXT NOT NULL DEFAULT 'fakta',
  source_url TEXT DEFAULT '',
  validity TEXT DEFAULT 'umum',
  checked_at TEXT DEFAULT '',
  position BIGINT NOT NULL DEFAULT 0,
  rev BIGINT NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS notifications (
  id BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
  user_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  case_id TEXT,
  message TEXT NOT NULL,
  is_read BIGINT NOT NULL DEFAULT 0,
  created_at TEXT DEFAULT utc_now_text()
);

CREATE TABLE IF NOT EXISTS audit (
  id BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
  user_email TEXT NOT NULL,
  action TEXT NOT NULL,
  created_at TEXT DEFAULT utc_now_text()
);

CREATE TABLE IF NOT EXISTS guardrail_events (
  id BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
  case_id TEXT,
  user_id BIGINT REFERENCES users(id) ON DELETE CASCADE,
  stage TEXT NOT NULL,
  score DOUBLE PRECISION NOT NULL DEFAULT 0,
  reasons TEXT NOT NULL DEFAULT '[]',
  message TEXT NOT NULL DEFAULT '',
  action TEXT NOT NULL DEFAULT '',
  reviewed BIGINT NOT NULL DEFAULT 0,
  reviewed_by TEXT DEFAULT '',
  verdict TEXT DEFAULT '',
  created_at TEXT DEFAULT utc_now_text()
);

CREATE TABLE IF NOT EXISTS app_meta (
  key TEXT PRIMARY KEY,
  value TEXT
);

CREATE TABLE IF NOT EXISTS otp_challenges (
  id BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
  user_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  session_token TEXT NOT NULL,
  code_hash TEXT NOT NULL,
  salt TEXT NOT NULL,
  expires_at TEXT NOT NULL,
  attempts BIGINT NOT NULL DEFAULT 0,
  used BIGINT NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL,
  target_user_id BIGINT
);

CREATE TABLE IF NOT EXISTS tickets (
  id TEXT PRIMARY KEY,
  case_id TEXT NOT NULL REFERENCES cases(id) ON DELETE CASCADE,
  user_id BIGINT NOT NULL,
  intent_code TEXT NOT NULL,
  category TEXT NOT NULL,
  agent TEXT DEFAULT '',
  priority TEXT NOT NULL DEFAULT 'Normal',
  status TEXT NOT NULL DEFAULT 'Baru',
  sentiment TEXT DEFAULT 'netral',
  urgency TEXT DEFAULT 'rendah',
  confidence DOUBLE PRECISION DEFAULT 0,
  channel TEXT DEFAULT 'web',
  assigned_to TEXT DEFAULT '',
  sla_target_min BIGINT NOT NULL DEFAULT 960,
  sla_due_at TEXT,
  first_response_due_at TEXT,
  first_response_at TEXT,
  paused_since TEXT,
  paused_total_min BIGINT NOT NULL DEFAULT 0,
  resolved_at TEXT,
  reopened_count BIGINT NOT NULL DEFAULT 0,
  root_cause TEXT DEFAULT '',
  closure TEXT DEFAULT '{}',
  resolution_note TEXT DEFAULT '',
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS ticket_events (
  id BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
  ticket_id TEXT NOT NULL REFERENCES tickets(id) ON DELETE CASCADE,
  from_status TEXT,
  to_status TEXT NOT NULL,
  actor TEXT NOT NULL,
  note TEXT DEFAULT '',
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS handoffs (
  id BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
  case_id TEXT NOT NULL REFERENCES cases(id) ON DELETE CASCADE,
  ticket_id TEXT,
  reason TEXT NOT NULL,
  package TEXT NOT NULL,
  created_at TEXT NOT NULL,
  accepted_by TEXT,
  accepted_at TEXT
);

CREATE TABLE IF NOT EXISTS evidence (
  id BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
  case_id TEXT NOT NULL REFERENCES cases(id) ON DELETE CASCADE,
  user_id BIGINT NOT NULL,
  filename TEXT NOT NULL,
  mime TEXT NOT NULL,
  size BIGINT NOT NULL,
  sha256 TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'Karantina',
  scanner TEXT DEFAULT '',
  scan_result TEXT DEFAULT '',
  storage_key TEXT NOT NULL,
  text_excerpt TEXT DEFAULT '',
  reviewed_by TEXT DEFAULT '',
  created_at TEXT NOT NULL,
  scanned_at TEXT
);

CREATE TABLE IF NOT EXISTS qa_reviews (
  id BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
  case_id TEXT NOT NULL REFERENCES cases(id) ON DELETE CASCADE,
  reviewer TEXT NOT NULL,
  scores TEXT NOT NULL,
  total DOUBLE PRECISION NOT NULL,
  notes TEXT DEFAULT '',
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS cards (
  id BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
  user_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  card_masked TEXT NOT NULL,
  kind TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'Aktif',
  daily_limit BIGINT NOT NULL DEFAULT 10000000,
  blocked_at TEXT,
  blocked_reason TEXT DEFAULT ''
);

CREATE TABLE IF NOT EXISTS bank_accounts (
  id BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
  user_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  account_number TEXT NOT NULL,
  product TEXT NOT NULL,
  holder_name TEXT NOT NULL,
  balance BIGINT NOT NULL DEFAULT 0,
  currency TEXT NOT NULL DEFAULT 'IDR',
  status TEXT NOT NULL DEFAULT 'Aktif',
  updated_at TEXT
);

CREATE TABLE IF NOT EXISTS bank_transactions (
  id BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
  account_id BIGINT NOT NULL REFERENCES bank_accounts(id) ON DELETE CASCADE,
  posted_at TEXT NOT NULL,
  description TEXT NOT NULL,
  amount BIGINT NOT NULL
);

CREATE TABLE IF NOT EXISTS telegram_bridge (
  chat_id BIGINT PRIMARY KEY,
  user_id BIGINT NOT NULL,
  last_sent_msg_id BIGINT DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_sessions_user ON sessions(user_id);
CREATE INDEX IF NOT EXISTS idx_cases_user ON cases(user_id);
CREATE INDEX IF NOT EXISTS idx_tickets_case ON tickets(case_id);
CREATE INDEX IF NOT EXISTS idx_evidence_case ON evidence(case_id);
CREATE INDEX IF NOT EXISTS idx_knowledge_doc ON knowledge(document_id);
CREATE INDEX IF NOT EXISTS idx_messages_case ON messages(case_id);
CREATE INDEX IF NOT EXISTS idx_guard_case ON guardrail_events(case_id);
"""


# Urutan tabel mengikuti ketergantungan foreign key (tabel induk lebih dulu).
TABLES = [
    "users", "sessions", "cases", "messages", "knowledge_documents", "knowledge",
    "notifications", "audit", "guardrail_events", "app_meta", "otp_challenges", "tickets",
    "ticket_events", "handoffs", "evidence", "qa_reviews", "cards", "bank_accounts",
    "bank_transactions", "telegram_bridge",
]


def create_schema(c) -> None:
    # Kunci advisory mencegah dua proses (mis. backend dan bot Telegram) membuat skema
    # bersamaan. Skema mencakup akun pengguna, sesi login, percakapan (cases & messages),
    # basis pengetahuan, log keamanan guardrail, sistem tiket CRM beserta lampiran bukti
    # dan audit QA, hingga tabel kartu dan rekening fiktif untuk kebutuhan simulasi.
    c.execute("SELECT pg_advisory_xact_lock(?)", (727_001,))
    c.executescript(SCHEMA_SQL)


def init_db() -> None:
    with connect() as c:
        create_schema(c)

        # artikel knowledge lama yang belum terhubung ke dokumen induk,
        # statusnya dipindahkan menjadi Draf (Arsip lama) agar tidak tercampur
        # dengan dokumen knowledge Nusantara Prima Bank yang aktif.
        if get_meta(c, "kb_v2_migrated") is None:
            c.execute(
                """UPDATE knowledge SET status='Draf', category='Arsip lama',
                   updated_at=utc_now_text() WHERE document_id IS NULL"""
            )
            set_meta(c, "kb_v2_migrated", "1")

        # sistem menyiapkan akun demo bawaan (supervisor, agen CS, dan nasabah)
        # beserta data simulasi nomor HP, PIN transaksi, kartu, dan saldo rekening.
        # Hapus atau ganti kredensial ini sebelum aplikasi dijalankan di lingkungan produksi.
        from .identity import seed_demo
        from .security import hash_password

        demo = [
            ("admin@vteki.id", "Ratna Wulandari", "admin", "admin123"),
            ("customer@vteki.id", "Rina S.", "customer", "cust1234"),
            ("agen@vteki.id", "Dimas Agen CS", "admin", "agen1234"),
        ]
        for email, name, role, password in demo:
            c.execute(
                "INSERT INTO users(email,name,role,password_hash) VALUES(?,?,?,?) "
                "ON CONFLICT(email) DO NOTHING",
                (email, name, role, hash_password(password)),
            )

        c.execute("UPDATE users SET staff_role='supervisor' WHERE email='admin@vteki.id' AND staff_role=''")
        c.execute("UPDATE users SET staff_role='agent' WHERE email='agen@vteki.id' AND staff_role=''")
        c.execute("UPDATE users SET staff_role='supervisor' WHERE role='admin' AND staff_role=''")
        seed_demo(c)
