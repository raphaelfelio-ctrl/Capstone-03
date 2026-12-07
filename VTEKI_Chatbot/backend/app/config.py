"""Pusat pengaturan aplikasi V-TEKI.

File ini bertugas membaca seluruh konfigurasi dari file .env saat aplikasi dinyalakan,
lalu menyiapkan nilai bawaan yang aman apabila suatu pengaturan belum diisi.
"""
from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

BACKEND_DIR = Path(__file__).resolve().parent.parent


# Karena nilai yang dibaca dari file .env selalu berupa teks (string), beberapa fungsi bantu
# di bawah ini disiapkan untuk mengubahnya menjadi boolean, angka, atau path folder tanpa error.
def _bool(name: str, default: bool) -> bool:
    return os.getenv(name, str(default)).strip().lower() in ("1", "true", "yes", "ya", "on")


def _int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, str(default)).strip())
    except ValueError:
        return default


def _float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, str(default)).strip())
    except ValueError:
        return default


def _resolve_dir(name: str, default: str) -> Path:
    raw = os.getenv(name, default).strip()
    path = Path(raw)
    return path if path.is_absolute() else (BACKEND_DIR / path).resolve()


# Bagian ini mengatur koneksi ke model AI utama (Gemini) beserta daftar model cadangan
# yang otomatis dipakai jika model utama sedang sibuk atau kehabisan kuota.
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()
if GEMINI_API_KEY.startswith("isi_"):
    GEMINI_API_KEY = ""

GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-2.5-flash").strip()
_fallbacks = [
    m.strip()
    for m in os.getenv("GEMINI_FALLBACK_MODELS", "gemini-2.5-flash-lite").split(",")
    if m.strip()
]
GEMINI_MODELS = [GEMINI_MODEL] + [m for m in _fallbacks if m != GEMINI_MODEL]

# Selain Gemini, sistem juga mendukung penyedia AI lain seperti Anthropic, OpenAI, maupun Ollama
# yang bisa dipilih lewat pengaturan LLM_PROVIDER.
LLM_PROVIDER = os.getenv("LLM_PROVIDER", "gemini").strip().lower() or "gemini"
LLM_FALLBACK_PROVIDERS = [
    p.strip().lower()
    for p in os.getenv("LLM_FALLBACK_PROVIDERS", "").split(",")
    if p.strip()
]

ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY", "").strip()
ANTHROPIC_MODEL = os.getenv("ANTHROPIC_MODEL", "claude-opus-5-5").strip()

OPENAI_API_KEY = os.getenv("OPENAI_API_KEY", "").strip()
OPENAI_MODEL = os.getenv("OPENAI_MODEL", "").strip()
OPENAI_BASE_URL = os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1").strip()

OLLAMA_URL = os.getenv("OLLAMA_URL", "").strip()
OLLAMA_MODEL = os.getenv("OLLAMA_MODEL", "llama3").strip()

# Mengatur apakah AI ikut dilibatkan untuk membaca maksud pesan dan mendeteksi manipulasi.
# Jika dimatikan (False), sistem tetap berjalan memakai pencocokan pola aturan agar hemat kuota.
LLM_CLASSIFIER = _bool("LLM_CLASSIFIER", True)


# Di sini kita menentukan kunci keamanan sesi aplikasi, koneksi database PostgreSQL, identitas asisten,
# serta token bot Telegram. Untuk nama bank (ORG_NAME), sistem memprioritaskan nama dari dokumen
# knowledge yang aktif, dan memakai nilai di bawah ini sebagai cadangan jika belum diatur.
APP_SECRET = os.getenv("APP_SECRET", "dev-only-change-this-secret")

# Alamat database PostgreSQL (mis. Neon): postgresql://user:password@host/dbname?sslmode=require
# DATABASE_SCHEMA opsional (default: schema bawaan "public"); dipakai juga oleh pengujian otomatis.
DATABASE_URL = os.getenv("DATABASE_URL", "").strip()
DATABASE_SCHEMA = os.getenv("DATABASE_SCHEMA", "").strip()
DATABASE_POOL_MIN = _int("DATABASE_POOL_MIN", 1)
DATABASE_POOL_MAX = _int("DATABASE_POOL_MAX", 10)

ORG_NAME = os.getenv("ORG_NAME", "Nusantara Prima Bank").strip() or "Nusantara Prima Bank"
ASSISTANT_NAME = os.getenv("ASSISTANT_NAME", "Asisten AI V-TEKI").strip() or "Asisten AI V-TEKI"

TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()


# Blok ini mengatur cara sistem mengelola dokumen basis pengetahuan (knowledge base) dan pencarian BM25.
# Setiap server dinyalakan, folder knowledge/ bisa dipindai otomatis untuk mengimpor artikel baru,
# lalu parameter skor di bawahnya menjaga agar AI hanya memakai potongan artikel yang benar-benar relevan.
KNOWLEDGE_DIR = _resolve_dir("KNOWLEDGE_DIR", "../knowledge")
KNOWLEDGE_AUTO_SYNC = _bool("KNOWLEDGE_AUTO_SYNC", True)

KB_TOP_K = _int("KB_TOP_K", 4)
KB_MIN_SCORE = _float("KB_MIN_SCORE", 3.0)
KB_RELATIVE_CUTOFF = _float("KB_RELATIVE_CUTOFF", 0.45)
KB_SCORE_REF_DOCS = _int("KB_SCORE_REF_DOCS", 20)

MAX_UPLOAD_MB = _int("MAX_UPLOAD_MB", 5)
CHUNK_MAX_CHARS = _int("CHUNK_MAX_CHARS", 1800)


# Untuk melindungi asisten AI dari upaya manipulasi instruksi, bagian ini menetapkan batas toleransi
# pelanggaran. Jika nasabah melewati batas peringatan, akses AI pada akunnya otomatis dikunci ke admin.
GUARDRAIL_MAX_STRIKES = _int("GUARDRAIL_MAX_STRIKES", 3)
GUARDRAIL_SCORE_THRESHOLD = _int("GUARDRAIL_SCORE_THRESHOLD", 3)
GUARDRAIL_LLM_CONFIDENCE = _float("GUARDRAIL_LLM_CONFIDENCE", 0.8)


# Pengaturan berikut mengontrol keamanan verifikasi identitas nasabah secara bertingkat (AL0 hingga AL3),
# mulai dari masa berlaku sesi OTP dan PIN transaksi hingga batas salah ketik sebelum sesi dikunci.
# Khusus OTP_DEMO_MODE, kode OTP ditampilkan langsung di layar untuk pengujian dan wajib False di produksi.
AL2_TTL_MIN = _int("AL2_TTL_MIN", 15)
AL3_TTL_MIN = _int("AL3_TTL_MIN", 5)

OTP_TTL_SEC = _int("OTP_TTL_SEC", 180)
OTP_MAX_ATTEMPTS = _int("OTP_MAX_ATTEMPTS", 3)
OTP_MAX_REQUESTS = _int("OTP_MAX_REQUESTS", 3)
OTP_FAIL_LOCK_STREAK = _int("OTP_FAIL_LOCK_STREAK", 3)
OTP_SESSION_LOCK_MIN = _int("OTP_SESSION_LOCK_MIN", 15)

PIN_MAX_ATTEMPTS = _int("PIN_MAX_ATTEMPTS", 3)
PIN_LOCK_MIN = _int("PIN_LOCK_MIN", 15)

OTP_DEMO_MODE = _bool("OTP_DEMO_MODE", True)


# Bagian ini menentukan ambang keyakinan Router Agent saat menebak maksud pertanyaan nasabah.
# Skor >= 0.75 langsung diproses sub-agent, skor 0.45–0.74 memicu pertanyaan klarifikasi (maksimal 2 kali),
# sedangkan di bawah 0.45 langsung diteruskan ke agen manusia.
CONFIDENCE_HIGH = _float("CONFIDENCE_HIGH", 0.75)
CONFIDENCE_CLARIFY = _float("CONFIDENCE_CLARIFY", 0.45)
MAX_CLARIFY_TURNS = _int("MAX_CLARIFY_TURNS", 2)


# Blok ini menjadi acuan perhitungan tenggat waktu penyelesaian tiket (SLA) berdasarkan hari dan jam kerja
# dalam zona waktu WIB, lengkap dengan daftar hari libur serta target menit per tingkat prioritas.
SLA_WORK_START = _int("SLA_WORK_START", 8)
SLA_WORK_END = _int("SLA_WORK_END", 17)
SLA_WORKDAYS = [
    int(x)
    for x in os.getenv("SLA_WORKDAYS", "0,1,2,3,4").split(",")
    if x.strip().isdigit()
]
SLA_HOLIDAYS = [
    x.strip()
    for x in os.getenv("SLA_HOLIDAYS", "2026-12-25,2027-01-01").split(",")
    if x.strip()
]

SLA_TARGET_MIN = {
    "Kritis": _int("SLA_KRITIS_MIN", 120),
    "Tinggi": _int("SLA_TINGGI_MIN", 240),
    "Normal": _int("SLA_NORMAL_MIN", 960),
    "Rendah": _int("SLA_RENDAH_MIN", 1440),
}
SLA_FIRST_RESPONSE_MIN = _int("SLA_FIRST_RESPONSE_MIN", 30)


# Ketika nasabah mengunggah lampiran bukti (seperti struk atau tangkapan layar), bagian ini mengatur folder
# penyimpanannya, batas ukuran file, serta koneksi opsional ke antivirus ClamAV untuk pemindaian berkas.
STORAGE_DIR = _resolve_dir("STORAGE_DIR", "./storage")
EVIDENCE_MAX_MB = _int("EVIDENCE_MAX_MB", 5)
CLAMAV_HOST = os.getenv("CLAMAV_HOST", "").strip()
CLAMAV_PORT = _int("CLAMAV_PORT", 3310)


# blok ini membatasi jumlah permintaan yang bisa dikirim pengguna dalam satu menit untuk mencegah
# spam maupun beban berlebih pada server.
RATE_CHAT_PER_MIN = _int("RATE_CHAT_PER_MIN", 20)
RATE_GUEST_PER_MIN = _int("RATE_GUEST_PER_MIN", 10)
RATE_UPLOAD_PER_MIN = _int("RATE_UPLOAD_PER_MIN", 5)