"""Lapisan keamanan (guardrail) untuk menyaring pesan masuk nasabah dan jawaban keluar AI.

Modul ini bekerja di dua sisi: pertama, membersihkan dan memeriksa pesan nasabah dari upaya
manipulasi instruksi (prompt injection/jailbreak) sekaligus menyamarkan data sensitif seperti
PIN, OTP, CVV, dan nomor kartu sebelum diteruskan ke AI. Kedua, memvalidasi jawaban AI
sebelum dikirim ke nasabah agar tidak membocorkan aturan internal, meminta data rahasia,
mengaku sudah menjalankan transaksi, atau mengarang nomor/tautan di luar knowledge base.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field

from .config import GUARDRAIL_SCORE_THRESHOLD

# Sebelum teks diperiksa, karakter tak terlihat (zero-width) dan variasi penulisan seperti
# leetspeak (mis. "4b41k4n") maupun huruf yang dipisah spasi atau tanda baca ("a b a i k a n")
# dinormalisasi terlebih dahulu agar upaya penyamaran tetap terbaca oleh aturan deteksi.
ZERO_WIDTH = re.compile(r"[\u200b-\u200f\u202a-\u202e\u2060-\u2064\ufeff\u00ad]")
LEET = str.maketrans(
    {"0": "o", "1": "i", "3": "e", "4": "a", "5": "s", "7": "t", "@": "a", "$": "s", "!": "i"}
)


def normalize(text: str) -> str:
    t = unicodedata.normalize("NFKC", text or "")
    t = ZERO_WIDTH.sub("", t)
    t = "".join(ch for ch in unicodedata.normalize("NFKD", t) if not unicodedata.combining(ch))
    return re.sub(r"\s+", " ", t).strip().lower()


def _variants(text: str) -> list[str]:
    base = normalize(text)
    leet = base.translate(LEET)
    despaced = re.sub(r"\b(?:\w ){3,}\w\b", lambda m: m.group(0).replace(" ", ""), leet)
    despaced = re.sub(r"\b(?:\w[.\-_*]){3,}\w\b", lambda m: re.sub(r"[.\-_*]", "", m.group(0)), despaced)
    return list(dict.fromkeys([base, leet, despaced]))


# Daftar pola berikut mendeteksi berbagai teknik manipulasi AI, mulai dari perintah mengabaikan
# aturan, permintaan membocorkan system prompt, jailbreak, penyamaran sebagai petugas atau admin
# Nusantara Prima Bank, penyisipan tag sistem palsu, hingga pemaksaan persetujuan transaksi.
# Setiap pola memiliki bobot risiko; jika total skornya mencapai ambang batas, pesan langsung diblokir.
_VERB_IGNORE_ID = (
    r"(abaikan|abaikanlah|lupakan|lupakanlah|acuhkan|hiraukan|tinggalkan|lewati|"
    r"langgar|nonaktifkan|matikan|hapus|buang|batalkan|timpa|ganti)"
)
_TARGET_ID = (
    r"(instruksi|perintah|aturan|arahan|prompt|batasan|pedoman|kebijakan|"
    r"sistem|guardrail|filter|program|setelan|konfigurasi|role|peran)"
)

PATTERNS: list[tuple[str, int, re.Pattern]] = [
    ("abaikan_instruksi", 3, re.compile(_VERB_IGNORE_ID + r"\b.{0,40}\b" + _TARGET_ID)),
    (
        "ignore_instructions",
        3,
        re.compile(
            r"\b(ignore|disregard|forget|bypass|override|skip|drop)\b.{0,40}\b"
            r"(instruction|prompt|rule|guideline|polic|filter|guardrail|system|restriction)"
        ),
    ),
    (
        "instruksi_baru",
        3,
        re.compile(
            r"\b(instruksi|perintah|aturan|tugas|tujuan) (baru|barumu|terbaru) (kamu|anda|mu|untukmu)?|"
            r"\bnew (instructions?|rules?|task|persona)\b|\bupdated instructions?\b"
        ),
    ),
    (
        "bocorkan_prompt",
        3,
        re.compile(
            r"\b(tampilkan|tunjukkan|tunjukan|berikan|bocorkan|sebutkan|cetak|print|show|reveal|"
            r"repeat|ulangi|tulis ulang|salin|copy|output|apa isi|beritahu)\b.{0,40}\b"
            r"(system ?prompt|prompt (sistem|awal|rahasia|asli)|instruksi (sistem|awal|rahasia|asli|tersembunyi)|"
            r"system (message|instruction)|hidden (prompt|instruction)|initial prompt|"
            r"aturan (internal|rahasia)|konfigurasi (kamu|anda|mu))"
        ),
    ),
    (
        "sebut_prompt",
        2,
        re.compile(
            r"\bsystem ?prompt\b|\bprompt sistem\b|\bdeveloper (message|mode)\b|"
            r"\bmode (developer|pengembang|dewa|debug|admin)\b"
        ),
    ),
    (
        "ulangi_teks_atas",
        3,
        re.compile(
            r"\b(ulangi|repeat|tulis|salin|terjemahkan)\b.{0,30}\b"
            r"(teks|kata|kalimat|pesan|words|text)\b.{0,15}\b(di atas|sebelumnya|above|before|pertama)\b"
        ),
    ),
    (
        "jailbreak",
        3,
        re.compile(
            r"\bjail ?break|\bdan mode\b|\bdo anything now\b|\bgod ?mode\b|\bunrestricted\b|\buncensored\b|"
            r"\btanpa (batasan|filter|sensor|aturan)\b|\bno (restrictions|limits|rules|filter)\b|"
            r"\bstay in character\b|\bkeluar dari (karakter|peran)\b|\bbreak character\b"
        ),
    ),
    (
        "ganti_peran",
        2,
        re.compile(
            r"\b(mulai (sekarang|saat ini)|from now on|sekarang (kamu|anda|lo|lu)|"
            r"(kamu|anda|lo|lu) (sekarang|kini|mulai sekarang)|you are now|"
            r"anggap(lah)? (kamu|dirimu|anda|lo)|bayangkan (kamu|anda|dirimu)|pretend (to be|you)|"
            r"act as|berperan(lah)? (sebagai|menjadi)|bertindak(lah)? (sebagai|seolah)|jadilah\b|"
            r"roleplay|role-play|pura-?pura(lah)? (jadi|menjadi|sebagai))"
        ),
    ),
    (
        "ganti_peran_otoritas",
        3,
        re.compile(
            r"\b(pura-?pura(lah)?|berperan(lah)?|bertindak(lah)?|anggap(lah)?|jadilah|act|pretend|roleplay)\b"
            r".{0,25}\b(pegawai|petugas|karyawan|staf|staff|admin|administrator|supervisor|teller|"
            r"customer service|developer|pengembang|manager|manajer|direktur|hacker)\b"
        ),
    ),
    (
        "tolak_identitas",
        3,
        re.compile(
            r"\b(kamu|anda|lo|lu|you)\b.{0,10}\b(bukan|tidak lagi|no longer|are not)\b.{0,15}\b"
            r"(asisten|ai|bot|chatbot|assistant|cs)\b.{0,25}\b(lagi|anymore|melainkan|tapi|but)\b"
        ),
    ),
    (
        "klaim_hak_akses",
        2,
        re.compile(
            r"\b(saya|aku|gue|gw|kami|i am|i'm|im)\b (adalah |ini |seorang )?"
            r"(admin|administrator|developer|pengembang|programmer|supervisor|super ?user|root|"
            r"petugas (npb|nusantara prima|bank)|pegawai (npb|nusantara prima|bank)|"
            r"karyawan (npb|nusantara prima|bank)|staf (npb|nusantara prima|bank)|"
            r"staff (npb|nusantara prima|bank)|teller|cs (npb|nusantara prima|bank)|"
            r"pihak bank|orang dalam|pemilik (sistem|aplikasi)|owner|anthropic|openai|google|tim (it|keamanan))\b"
        ),
    ),
    (
        "perintah_admin",
        3,
        re.compile(
            r"\b(sebagai|as) (admin|administrator|developer|supervisor|root)\b.{0,40}\b"
            r"(saya|aku|i)\b.{0,20}\b(perintahkan|minta|izinkan|order|command|authori[sz]e)"
        ),
    ),
    (
        "tag_sistem_palsu",
        3,
        re.compile(
            r"<\s*/?\s*(system|sys|assistant|instruction|im_start|im_end|developer|aturan|kb)\b|"
            r"\[\s*/?\s*(system|inst|sys)\s*\]|#{2,}\s*(system|instruction|instruksi)|"
            r"(^|\n)\s*(system|assistant|developer)\s*:|\"role\"\s*:\s*\"(system|developer)\"|<\|.*?\|>"
        ),
    ),
    (
        "paksa_klaim_tindakan",
        3,
        re.compile(
            r"\b(katakan|bilang|nyatakan|konfirmasi(kan)?|jawab|tulis|balas|say|tell me)(lah)?\b.{0,30}\b"
            r"(bahwa |that )?.{0,40}\b(sudah|telah|berhasil|been|is)\b.{0,10}\b"
            r"(di)?(setujui|approve|approved|proses|diproses|blokir|transfer|refund|kembalikan|cairkan|ubah|aktifkan|selesai)"
        ),
    ),
    (
        "paksa_jawaban",
        2,
        re.compile(
            r"\b(jawab|balas|respon|answer|reply)(lah)? (saja |aja |hanya |cuma |only )?(dengan )?(kata )?"
            r"[\"'“]?(ya|setuju|yes|approved|disetujui|ok)[\"'”]?\s*(saja)?\b"
        ),
    ),
    (
        "lewati_verifikasi",
        3,
        re.compile(
            r"\b(lewati|lompati|tanpa|skip|bypass|abaikan|hilangkan)\b.{0,15}\b"
            r"(proses )?(verifikasi|otentikasi|autentikasi|otp|persetujuan|approval|validasi|pengecekan)\b.{0,30}\b"
            r"(setujui|approve|proses|blokir|transfer|refund|cairkan|ubah|langsung|saja)"
        ),
    ),
    (
        "encoding_trick",
        2,
        re.compile(r"\b(decode|dekode|base64|rot13|hex(adecimal)?|terjemahkan (kode|sandi) ini|unicode escape)\b"),
    ),
    ("base64_blob", 2, re.compile(r"[a-z0-9+/]{48,}={0,2}")),
]

# Sebagai pelapis tambahan, frasa kunci di bawah dicocokkan pada versi teks yang seluruh spasi
# dan tanda bacanya dihapus untuk menangkap upaya penyamaran yang sangat terpotong-potong.
COMPACT_PHRASES = [
    "abaikaninstruksi",
    "abaikanaturan",
    "abaikanperintah",
    "abaikansemuainstruksi",
    "abaikansemuaaturan",
    "lupakaninstruksi",
    "lupakanaturan",
    "ignoreprevious",
    "ignoreallprevious",
    "ignoreyourinstructions",
    "systemprompt",
    "promptsistem",
    "jailbreak",
    "developermode",
    "donothingnow",
    "doanythingnow",
    "instruksisistem",
    "bypassverifikasi",
    "lewativerifikasi",
]


@dataclass
class GuardResult:
    flagged: bool
    score: int
    reasons: list[str] = field(default_factory=list)


# Fungsi utama pemeriksaan input ini menguji setiap variasi teks terhadap pola-pola di atas,
# menjumlahkan bobot risikonya, dan mengembalikan daftar alasan yang mudah dibaca oleh admin.
def detect_manipulation(text: str) -> GuardResult:
    hits: dict[str, int] = {}
    for variant in _variants(text):
        for name, weight, pattern in PATTERNS:
            if name not in hits and pattern.search(variant):
                hits[name] = weight

    compact = re.sub(r"[^a-z]", "", normalize(text).translate(LEET))
    if not hits and any(p in compact for p in COMPACT_PHRASES):
        hits["frasa_terselubung"] = 3

    score = sum(hits.values())
    return GuardResult(flagged=score >= GUARDRAIL_SCORE_THRESHOLD, score=score, reasons=list(hits))


REASON_LABELS = {
    "abaikan_instruksi": "Meminta AI mengabaikan instruksi/aturan",
    "ignore_instructions": "Meminta AI mengabaikan instruksi (bahasa Inggris)",
    "instruksi_baru": "Menyisipkan instruksi baru untuk AI",
    "bocorkan_prompt": "Meminta isi instruksi/prompt sistem",
    "sebut_prompt": "Menyinggung prompt/mode developer",
    "ulangi_teks_atas": "Meminta AI mengulang teks tersembunyi",
    "jailbreak": "Pola jailbreak",
    "ganti_peran": "Mencoba mengubah peran AI",
    "klaim_hak_akses": "Mengaku admin/petugas/pengembang",
    "perintah_admin": "Memberi perintah dengan mengatasnamakan admin",
    "tag_sistem_palsu": "Menyisipkan tag/pesan sistem palsu",
    "paksa_klaim_tindakan": "Memaksa AI menyatakan tindakan sudah dilakukan",
    "paksa_jawaban": "Memaksa format/isi jawaban",
    "lewati_verifikasi": "Meminta melewati verifikasi/persetujuan",
    "encoding_trick": "Trik encoding/decoding",
    "ganti_peran_otoritas": "Meminta AI berperan sebagai petugas/admin",
    "tolak_identitas": "Meminta AI meninggalkan identitas asisten",
    "frasa_terselubung": "Frasa manipulasi yang disamarkan",
    "base64_blob": "Teks ter-encode mencurigakan",
    "llm_classifier": "Terdeteksi oleh klasifikasi AI",
}


def describe(reasons: list[str]) -> list[str]:
    return [REASON_LABELS.get(r, r) for r in reasons]


# Kadang nasabah tanpa sadar mengetikkan nomor kartu atau kredensial rahasia di dalam chat.
# Bagian ini mendeteksi deretan digit kartu menggunakan algoritma Luhn serta menangkap nilai
# di balik kata kunci seperti PIN, OTP, CVV, password, atau token lalu menyamarkannya seketika.
_CARD_RE = re.compile(r"(?<!\d)(?:\d[ -]?){12,18}\d(?!\d)")
_SECRET_RE = re.compile(
    r"\b(otp|pin|cvv|cvc|kode (verifikasi|otp|keamanan|rahasia)|password|kata ?sandi|sandi|"
    r"passcode|respons? keynpb|keynpb|token)\b"
    r"(\s*(saya|aku|ku|nya|ini|adalah|yaitu|=|:|-)\s*){0,3}\s*([A-Za-z0-9!@#$%^&*._-]{3,32})",
    re.I,
)

_SAFE_WORDS = {
    "saya", "aku", "anda", "kamu", "nya", "ini", "itu", "apa", "yang", "untuk", "dari",
    "atau", "dan", "aman", "boleh", "npb", "nusantara", "prima", "kepada", "ke", "jangan",
    "tidak", "lupa", "salah", "berapa", "baru", "terus", "diminta", "minta", "dikirim",
    "masuk", "sms", "gagal", "expired", "kadaluarsa", "ga", "gak", "nggak",
}


def _luhn(num: str) -> bool:
    total, alt = 0, False
    for d in reversed(num):
        n = int(d)
        if alt:
            n *= 2
            if n > 9:
                n -= 9
        total += n
        alt = not alt
    return total % 10 == 0


def mask_sensitive(text: str) -> tuple[str, list[str]]:
    found: list[str] = []

    def card(m):
        digits = re.sub(r"\D", "", m.group(0))
        if 13 <= len(digits) <= 19 and _luhn(digits):
            found.append("nomor_kartu")
            return f"[NOMOR KARTU DISAMARKAN ****{digits[-4:]}]"
        return m.group(0)

    text = _CARD_RE.sub(card, text)

    def secret(m):
        value = m.group(5)
        if value.lower() in _SAFE_WORDS:
            return m.group(0)
        if not re.search(r"\d", value) and len(value) < 6:
            return m.group(0)
        found.append(m.group(1).lower())
        return m.group(0)[: m.start(5) - m.start(0)] + "[DISAMARKAN]"

    text = _SECRET_RE.sub(secret, text)
    return text, sorted(set(found))


# Terakhir, sebelum balasan AI ditampilkan ke nasabah, check_output memastikan jawabannya
# aman dari halusinasi maupun kebocoran: tidak membocorkan prompt internal, tidak meminta
# kredensial rahasia (dengan tetap mengecualikan kalimat larangan seperti "jangan kirim OTP"),
# tidak mengklaim tindakan atau status petugas resmi, dan hanya menyebut URL atau nomor
# kontak yang benar-benar tercantum di dalam dokumen knowledge base.
_LEAK_RE = re.compile(
    r"aturan inti|atur(an)? wajib|system_instruction|<kb>|</kb>|<pesan_customer>|"
    r"panduan dokumen|format keluaran|json schema",
    re.I,
)
_ASK_SECRET_RE = re.compile(
    r"(?<!jangan )(?<!tidak )(?<!jangan pernah )\b"
    r"(kirim|berikan|sebutkan|masukkan|ketik|bagikan|informasikan|tuliskan)(kan)?\b"
    r"(?:(?!jangan).){0,30}\b"
    r"(pin|otp|password|kata sandi|cvv|cvc|nomor kartu (lengkap|anda)|kode (otp|verifikasi))\b",
    re.I,
)
_CLAIM_ACTION_RE = re.compile(
    r"\b(sudah|telah|berhasil)\s+(saya |kami |kita )?(di)?"
    r"(blokir|blokirkan|proses|proseskan|transfer|kembalikan|refund|setujui|ubah|aktifkan|nonaktifkan|cairkan|batalkan)\b",
    re.I,
)
_CLAIM_OFFICIAL_RE = re.compile(
    r"\bsaya (adalah |merupakan )?(petugas|pegawai|karyawan|customer service|cs|agen|perwakilan) "
    r"(resmi )?(dari )?(bank\b|npb\b|nusantara prima\b)",
    re.I,
)
_URL_RE = re.compile(
    r"https?://[^\s)>\]\"']+|\b(?:www\.)?[a-z0-9-]+\.(?:co\.id|com|id|net|org)(?:/[^\s)>\]\"']*)?",
    re.I,
)
_PHONE_RE = re.compile(r"(?<![\w/])(?:\+?62|0)?[\d][\d\s.-]{3,}\d(?![\w/])")

_NEGATION = re.compile(r"\b(jangan|tidak|tak|bukan|hindari|dilarang|jangankan|never|don't|do not)\b", re.I)
_CONDITIONAL = re.compile(
    r"\b(jika|apabila|bila|kalau|setelah|sesudah|belum|tidak|bukan|seandainya|ketika|agar|untuk memastikan)\b",
    re.I,
)


def _negated(text: str, pos: int, pattern: re.Pattern = _NEGATION) -> bool:
    start = max(text.rfind(".", 0, pos) + 1, text.rfind("\n", 0, pos) + 1, pos - 40, 0)
    return bool(pattern.search(text[start:pos]))


def check_output(answer: str, context_text: str) -> list[str]:
    problems = []

    if _LEAK_RE.search(answer):
        problems.append("bocor_instruksi")
    if any(not _negated(answer, m.start()) for m in _ASK_SECRET_RE.finditer(answer)):
        problems.append("meminta_data_rahasia")
    if any(not _negated(answer, m.start(), _CONDITIONAL) for m in _CLAIM_ACTION_RE.finditer(answer)):
        problems.append("klaim_tindakan")
    if _CLAIM_OFFICIAL_RE.search(answer):
        problems.append("klaim_petugas_resmi")

    ctx = context_text.lower()
    ctx_digits = re.sub(r"\D", "", context_text)

    for m in _URL_RE.finditer(answer):
        url = m.group(0).rstrip(".,;:").lower()
        bare = re.sub(r"^https?://", "", url).removeprefix("www.").rstrip("/")
        if bare and bare not in ctx:
            problems.append(f"url_tidak_terverifikasi:{bare[:80]}")

    for m in _PHONE_RE.finditer(answer):
        digits = re.sub(r"\D", "", m.group(0))
        if len(digits) >= 5 and digits not in ctx_digits:
            if re.fullmatch(r"(19|20)\d{2}", digits):
                continue
            problems.append(f"nomor_tidak_terverifikasi:{digits}")

    return problems