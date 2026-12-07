"""Pengelolaan koneksi, pembuatan skema tabel, migrasi kolom, dan data awal database SQLite."""
from __future__ import annotations

import sqlite3
from contextlib import contextmanager

from .config import DATABASE_PATH


# Fungsi ini membuka koneksi ke database SQLite sebagai context manager agar aman dipakai
# di berbagai thread aplikasi. Setiap koneksi mengaktifkan pemeriksaan foreign key,
# mengembalikan baris data layaknya dictionary, dan otomatis melakukan commit setelah selesai.
@contextmanager
def connect():
    con = sqlite3.connect(DATABASE_PATH, check_same_thread=False, timeout=15)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    try:
        yield con
        con.commit()
    finally:
        con.close()


# Karena SQLite belum mendukung perintah ADD COLUMN IF NOT EXISTS secara bawaan,
# kedua fungsi berikut mengecek daftar kolom yang sudah ada terlebih dahulu agar proses
# penambahan kolom baru aman dijalankan berulang kali saat aplikasi dinyalakan.
def _columns(c, table: str) -> set[str]:
    return {r["name"] for r in c.execute(f"PRAGMA table_info({table})")}


def _add_column(c, table: str, column: str, ddl: str) -> None:
    if column not in _columns(c, table):
        c.execute(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}")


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


def init_db() -> None:
    with connect() as c:
        # memastikan seluruh tabel utama
        # tersedia: mulai dari akun pengguna, sesi login, percakapan (cases & messages),
        # basis pengetahuan, log keamanan guardrail, sistem tiket CRM beserta lampiran bukti
        # dan audit QA, hingga tabel kartu dan rekening fiktif untuk kebutuhan simulasi.
        c.executescript(
            """
            CREATE TABLE IF NOT EXISTS users (
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              email TEXT UNIQUE NOT NULL,
              name TEXT NOT NULL,
              role TEXT NOT NULL CHECK(role IN ('admin','customer')),
              password_hash TEXT NOT NULL,
              created_at TEXT DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS sessions (
              token TEXT PRIMARY KEY,
              user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
              created_at TEXT DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS cases (
              id TEXT PRIMARY KEY,
              user_id INTEGER NOT NULL REFERENCES users(id),
              subject TEXT NOT NULL DEFAULT 'Percakapan baru',
              intent TEXT NOT NULL DEFAULT 'Inquiry',
              status TEXT NOT NULL DEFAULT 'Baru',
              priority TEXT NOT NULL DEFAULT 'Normal',
              risk INTEGER NOT NULL DEFAULT 0,
              created_at TEXT DEFAULT CURRENT_TIMESTAMP,
              updated_at TEXT DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS messages (
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              case_id TEXT NOT NULL REFERENCES cases(id) ON DELETE CASCADE,
              sender TEXT NOT NULL,
              content TEXT NOT NULL,
              created_at TEXT DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS knowledge (
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              title TEXT NOT NULL,
              category TEXT NOT NULL DEFAULT 'FAQ',
              keywords TEXT DEFAULT '',
              body TEXT NOT NULL,
              status TEXT NOT NULL DEFAULT 'Aktif',
              updated_at TEXT DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS knowledge_documents (
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              title TEXT NOT NULL,
              filename TEXT NOT NULL,
              file_type TEXT NOT NULL DEFAULT 'md',
              sha256 TEXT NOT NULL,
              version INTEGER NOT NULL DEFAULT 1,
              status TEXT NOT NULL DEFAULT 'Aktif',
              chunk_count INTEGER NOT NULL DEFAULT 0,
              source_url TEXT DEFAULT '',
              checked_at TEXT DEFAULT '',
              raw_text TEXT NOT NULL DEFAULT '',
              uploaded_by TEXT DEFAULT '',
              created_at TEXT DEFAULT CURRENT_TIMESTAMP,
              updated_at TEXT DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS notifications (
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
              case_id TEXT,
              message TEXT NOT NULL,
              is_read INTEGER NOT NULL DEFAULT 0,
              created_at TEXT DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS audit (
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              user_email TEXT NOT NULL,
              action TEXT NOT NULL,
              created_at TEXT DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS guardrail_events (
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              case_id TEXT,
              user_id INTEGER REFERENCES users(id) ON DELETE CASCADE,
              stage TEXT NOT NULL,
              score REAL NOT NULL DEFAULT 0,
              reasons TEXT NOT NULL DEFAULT '[]',
              message TEXT NOT NULL DEFAULT '',
              action TEXT NOT NULL DEFAULT '',
              reviewed INTEGER NOT NULL DEFAULT 0,
              reviewed_by TEXT DEFAULT '',
              verdict TEXT DEFAULT '',
              created_at TEXT DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS app_meta (
              key TEXT PRIMARY KEY,
              value TEXT
            );

            CREATE TABLE IF NOT EXISTS otp_challenges (
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
              session_token TEXT NOT NULL,
              code_hash TEXT NOT NULL,
              salt TEXT NOT NULL,
              expires_at TEXT NOT NULL,
              attempts INTEGER NOT NULL DEFAULT 0,
              used INTEGER NOT NULL DEFAULT 0,
              created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS tickets (
              id TEXT PRIMARY KEY,
              case_id TEXT NOT NULL REFERENCES cases(id) ON DELETE CASCADE,
              user_id INTEGER NOT NULL,
              intent_code TEXT NOT NULL,
              category TEXT NOT NULL,
              agent TEXT DEFAULT '',
              priority TEXT NOT NULL DEFAULT 'Normal',
              status TEXT NOT NULL DEFAULT 'Baru',
              sentiment TEXT DEFAULT 'netral',
              urgency TEXT DEFAULT 'rendah',
              confidence REAL DEFAULT 0,
              channel TEXT DEFAULT 'web',
              assigned_to TEXT DEFAULT '',
              sla_target_min INTEGER NOT NULL DEFAULT 960,
              sla_due_at TEXT,
              first_response_due_at TEXT,
              first_response_at TEXT,
              paused_since TEXT,
              paused_total_min INTEGER NOT NULL DEFAULT 0,
              resolved_at TEXT,
              reopened_count INTEGER NOT NULL DEFAULT 0,
              root_cause TEXT DEFAULT '',
              closure TEXT DEFAULT '{}',
              resolution_note TEXT DEFAULT '',
              created_at TEXT NOT NULL,
              updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS ticket_events (
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              ticket_id TEXT NOT NULL REFERENCES tickets(id) ON DELETE CASCADE,
              from_status TEXT,
              to_status TEXT NOT NULL,
              actor TEXT NOT NULL,
              note TEXT DEFAULT '',
              created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS handoffs (
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              case_id TEXT NOT NULL REFERENCES cases(id) ON DELETE CASCADE,
              ticket_id TEXT,
              reason TEXT NOT NULL,
              package TEXT NOT NULL,
              created_at TEXT NOT NULL,
              accepted_by TEXT,
              accepted_at TEXT
            );

            CREATE TABLE IF NOT EXISTS evidence (
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              case_id TEXT NOT NULL REFERENCES cases(id) ON DELETE CASCADE,
              user_id INTEGER NOT NULL,
              filename TEXT NOT NULL,
              mime TEXT NOT NULL,
              size INTEGER NOT NULL,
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
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              case_id TEXT NOT NULL REFERENCES cases(id) ON DELETE CASCADE,
              reviewer TEXT NOT NULL,
              scores TEXT NOT NULL,
              total REAL NOT NULL,
              notes TEXT DEFAULT '',
              created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS cards (
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
              card_masked TEXT NOT NULL,
              kind TEXT NOT NULL,
              status TEXT NOT NULL DEFAULT 'Aktif',
              daily_limit INTEGER NOT NULL DEFAULT 10000000,
              blocked_at TEXT,
              blocked_reason TEXT DEFAULT ''
            );

            CREATE TABLE IF NOT EXISTS bank_accounts (
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
              account_number TEXT NOT NULL,
              product TEXT NOT NULL,
              holder_name TEXT NOT NULL,
              balance INTEGER NOT NULL DEFAULT 0,
              currency TEXT NOT NULL DEFAULT 'IDR',
              status TEXT NOT NULL DEFAULT 'Aktif',
              updated_at TEXT
            );

            CREATE TABLE IF NOT EXISTS bank_transactions (
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              account_id INTEGER NOT NULL REFERENCES bank_accounts(id) ON DELETE CASCADE,
              posted_at TEXT NOT NULL,
              description TEXT NOT NULL,
              amount INTEGER NOT NULL
            );
            """
        )

        # Menambahkan kolom-kolom tambahan hasil pengembangan bertahap,
        # seperti penanda pemblokiran guardrail, metadata dokumen knowledge, masa berlaku
        # verifikasi identitas (AL2/AL3), hasil klasifikasi intent beserta sentimennya,
        # serta dukungan akun tamu (AL0) dan pembagian peran staf (supervisor vs agent).
        _add_column(c, "users", "guardrail_strikes", "INTEGER NOT NULL DEFAULT 0")
        _add_column(c, "users", "ai_suspended", "INTEGER NOT NULL DEFAULT 0")
        _add_column(c, "cases", "flagged", "INTEGER NOT NULL DEFAULT 0")
        _add_column(c, "cases", "ai_locked", "INTEGER NOT NULL DEFAULT 0")
        _add_column(c, "cases", "handoff_reason", "TEXT DEFAULT ''")
        _add_column(c, "messages", "meta", "TEXT DEFAULT '{}'")

        _add_column(c, "knowledge", "document_id", "INTEGER REFERENCES knowledge_documents(id) ON DELETE CASCADE")
        _add_column(c, "knowledge", "section", "TEXT DEFAULT ''")
        _add_column(c, "knowledge", "kind", "TEXT NOT NULL DEFAULT 'fakta'")
        _add_column(c, "knowledge", "source_url", "TEXT DEFAULT ''")
        _add_column(c, "knowledge", "validity", "TEXT DEFAULT 'umum'")
        _add_column(c, "knowledge", "checked_at", "TEXT DEFAULT ''")
        _add_column(c, "knowledge", "position", "INTEGER NOT NULL DEFAULT 0")
        _add_column(c, "knowledge", "rev", "INTEGER NOT NULL DEFAULT 1")
        _add_column(c, "knowledge_documents", "org_name", "TEXT DEFAULT ''")

        _add_column(c, "sessions", "al2_until", "TEXT")
        _add_column(c, "sessions", "al3_until", "TEXT")
        _add_column(c, "users", "phone", "TEXT DEFAULT ''")
        _add_column(c, "users", "txn_pin_hash", "TEXT DEFAULT ''")
        _add_column(c, "users", "pin_failed", "INTEGER NOT NULL DEFAULT 0")
        _add_column(c, "users", "pin_locked_until", "TEXT")
        _add_column(c, "cases", "verified_level", "INTEGER NOT NULL DEFAULT 1")

        _add_column(c, "cases", "channel", "TEXT NOT NULL DEFAULT 'web'")
        _add_column(c, "cases", "intent_code", "TEXT DEFAULT ''")
        _add_column(c, "cases", "intent_confidence", "REAL DEFAULT 0")
        _add_column(c, "cases", "sentiment", "TEXT DEFAULT 'netral'")
        _add_column(c, "cases", "urgency", "TEXT DEFAULT 'rendah'")
        _add_column(c, "cases", "clarify_count", "INTEGER NOT NULL DEFAULT 0")

        _add_column(c, "users", "is_guest", "INTEGER NOT NULL DEFAULT 0")
        _add_column(c, "users", "staff_role", "TEXT DEFAULT ''")
        _add_column(c, "sessions", "otp_fail_streak", "INTEGER NOT NULL DEFAULT 0")
        _add_column(c, "sessions", "otp_locked_until", "TEXT")
        _add_column(c, "sessions", "channel", "TEXT NOT NULL DEFAULT 'web'")
        _add_column(c, "otp_challenges", "target_user_id", "INTEGER")

        # Indeks untuk mempercepat pencarian tiket, bukti unggahan, potongan artikel,
        # riwayat pesan, dan kejadian guardrail berdasarkan kasus tetap cepat saat data membesar.
        c.execute("CREATE INDEX IF NOT EXISTS idx_tickets_case ON tickets(case_id)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_evidence_case ON evidence(case_id)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_knowledge_doc ON knowledge(document_id)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_messages_case ON messages(case_id)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_guard_case ON guardrail_events(case_id)")

        # artikel knowledge lama yang belum terhubung ke dokumen induk,
        # statusnya dipindahkan menjadi Draf (Arsip lama) agar tidak tercampur
        # dengan dokumen knowledge Nusantara Prima Bank yang aktif.
        if get_meta(c, "kb_v2_migrated") is None:
            c.execute(
                """UPDATE knowledge SET status='Draf', category='Arsip lama',
                   updated_at=CURRENT_TIMESTAMP WHERE document_id IS NULL"""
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
                "INSERT OR IGNORE INTO users(email,name,role,password_hash) VALUES(?,?,?,?)",
                (email, name, role, hash_password(password)),
            )

        c.execute("UPDATE users SET staff_role='supervisor' WHERE email='admin@vteki.id' AND staff_role=''")
        c.execute("UPDATE users SET staff_role='agent' WHERE email='agen@vteki.id' AND staff_role=''")
        c.execute("UPDATE users SET staff_role='supervisor' WHERE role='admin' AND staff_role=''")
        seed_demo(c)