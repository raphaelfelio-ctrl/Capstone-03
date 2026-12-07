"""Pengelolaan tingkat autentikasi nasabah (AL0–AL3) serta akses data rekening & kartu.

Sistem membagi hak akses layanan ke dalam empat tingkatan:
- AL0 (Anonim): sesi tamu tanpa login untuk pertanyaan umum lewat knowledge base.
- AL1 (Login akun): masuk dengan email & kata sandi untuk membuat atau memantau tiket.
- AL2 (Terverifikasi OTP): verifikasi kode OTP ke nomor HP terdaftar untuk cek saldo & mutasi.
- AL3 (Terverifikasi kuat): verifikasi PIN transaksi untuk mengajukan tindakan berisiko
  seperti blokir kartu atau perubahan data yang memerlukan persetujuan agen/supervisor.

Seluruh level verifikasi terikat pada masa berlaku sesi di database, sementara OTP dan PIN
diproses langsung oleh endpoint khusus dalam bentuk hash tanpa pernah melewati percakapan AI.
Catatan: data rekening dan kartu di modul ini merupakan data simulasi fiktif untuk prototipe.
"""
from __future__ import annotations

import hashlib
import hmac
import logging
import secrets
from datetime import datetime, timedelta, timezone

from .config import (
    AL2_TTL_MIN,
    AL3_TTL_MIN,
    APP_SECRET,
    OTP_DEMO_MODE,
    OTP_FAIL_LOCK_STREAK,
    OTP_MAX_ATTEMPTS,
    OTP_MAX_REQUESTS,
    OTP_SESSION_LOCK_MIN,
    OTP_TTL_SEC,
    PIN_LOCK_MIN,
    PIN_MAX_ATTEMPTS,
)
from .db import connect

log = logging.getLogger("vteki.identity")


# Kamus berikut menjelaskan syarat dan batas wewenang setiap tingkat autentikasi kepada UI
# maupun pengguna, diikuti pemetaan level minimal yang wajib dipenuhi sebelum mengakses fitur
# informasi rekening atau pengajuan tindakan berisiko di dalam chat.
LEVELS = {
    0: {
        "code": "AL0",
        "name": "Anonim",
        "how": "Sesi tamu tanpa login (web chat/WhatsApp).",
        "allows": "Pertanyaan umum/FAQ yang dijawab dari basis pengetahuan; tanpa akses data pribadi.",
    },
    1: {
        "code": "AL1",
        "name": "Login akun",
        "how": "Login dengan email dan kata sandi.",
        "allows": "Informasi umum dari basis pengetahuan, membuat dan melihat tiket sendiri.",
    },
    2: {
        "code": "AL2",
        "name": "Terverifikasi OTP",
        "how": "AL1 + kode OTP yang dikirim ke nomor HP terdaftar.",
        "allows": "Melihat saldo dan mutasi terakhir rekening milik sendiri.",
    },
    3: {
        "code": "AL3",
        "name": "Terverifikasi kuat",
        "how": "AL2 + PIN transaksi.",
        "allows": "Mengajukan tindakan berisiko (blokir kartu, ubah data, refund) yang dapat disetujui admin.",
    },
}

REQUIRED_LEVEL = {"account_inquiry": 2, "account_action": 3}


class AuthError(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


# Kumpulan fungsi bantu di bawah menyamakan format waktu ke zona UTC agar masa berlaku sesi
# konsisten di seluruh modul, mengacak kode OTP menggunakan HMAC-SHA256 sebelum disimpan,
# serta menyamarkan nomor HP, nomor rekening, dan format nominal rupiah untuk ditampilkan ke pengguna.
def now() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


def ts(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%d %H:%M:%S")


def parse_ts(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.strptime(value, "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _hash_code(code: str, salt: str) -> str:
    return hmac.new(APP_SECRET.encode(), f"{salt}:{code}".encode(), hashlib.sha256).hexdigest()


def mask_phone(phone: str) -> str:
    digits = "".join(ch for ch in phone or "" if ch.isdigit())
    return (digits[:4] + "****" + digits[-4:]) if len(digits) >= 8 else "****"


def mask_account(number: str) -> str:
    return "•••• " + (number or "")[-4:]


def rupiah(amount: int) -> str:
    return ("-" if amount < 0 else "") + "Rp " + f"{abs(int(amount)):,}".replace(",", ".")


# Bagian ini menghitung level autentikasi efektif suatu sesi berdasarkan batas waktu AL2 dan AL3.
# Untuk pengunjung tanpa akun (AL0), sistem tetap membuatkan profil tamu sementara di database
# agar riwayat percakapan dan tiketnya tercatat rapi, sekaligus menyediakan ringkasan status
# verifikasi untuk ditampilkan di antarmuka pengguna.
def session_level(session: dict | None) -> int:
    if not session:
        return 0
    t = now()
    al2 = parse_ts(session.get("al2_until"))
    al3 = parse_ts(session.get("al3_until"))
    if al2 and al2 > t:
        return 3 if (al3 and al3 > t) else 2
    return 0 if session.get("is_guest") else 1


def otp_locked_until(session: dict) -> datetime | None:
    lk = parse_ts(session.get("otp_locked_until"))
    return lk if lk and lk > now() else None


def create_guest(channel: str = "web", phone: str = "") -> tuple[int, str]:
    from .security import create_token, hash_password

    token = create_token()
    guest_email = f"tamu-{secrets.token_hex(6)}@guest.local"
    guest_name = "Tamu" + (" WhatsApp" if channel == "whatsapp" else "")

    with connect() as c:
        cur = c.execute(
            "INSERT INTO users(email,name,role,password_hash,is_guest,phone) VALUES(?,?,'customer',?,1,'') RETURNING id",
            (guest_email, guest_name, hash_password(secrets.token_urlsafe(16))),
        )
        guest_id = cur.fetchone()["id"]
        c.execute(
            "INSERT INTO sessions(token,user_id,channel) VALUES(?,?,?)",
            (token, guest_id, channel),
        )
    return guest_id, token


def level_info(user: dict) -> dict:
    level = session_level(user)
    expires = user.get("al3_until") if level == 3 else user.get("al2_until") if level == 2 else None

    with connect() as c:
        u = c.execute(
            "SELECT phone, txn_pin_hash, pin_locked_until FROM users WHERE id=?",
            (user["id"],),
        ).fetchone()
        n_acc = c.execute(
            "SELECT COUNT(*) FROM bank_accounts WHERE user_id=?",
            (user["id"],),
        ).fetchone()[0]

    locked = parse_ts(u["pin_locked_until"]) if u else None
    otp_lock = otp_locked_until(user)

    return {
        "level": level,
        "code": LEVELS[level]["code"],
        "name": LEVELS[level]["name"],
        "expires_at": expires,
        "allows": LEVELS[level]["allows"],
        "phone_hint": mask_phone(u["phone"]) if u and u["phone"] else "",
        "can_verify_otp": bool(u and u["phone"]) or bool(user.get("is_guest")),
        "can_verify_pin": bool(u and u["txn_pin_hash"]),
        "pin_locked_until": ts(locked) if locked and locked > now() else None,
        "linked_accounts": n_acc,
        "demo_mode": OTP_DEMO_MODE,
        "is_guest": bool(user.get("is_guest")),
        "otp_locked_until": ts(otp_lock) if otp_lock else None,
        "levels": [{"level": k, **v} for k, v in LEVELS.items()],
    }


def _set_session(token: str, **fields) -> None:
    cols = ",".join(f"{k}=?" for k in fields)
    with connect() as c:
        c.execute(f"UPDATE sessions SET {cols} WHERE token=?", (*fields.values(), token))


def revoke(user: dict) -> None:
    _set_session(user["session_token"], al2_until=None, al3_until=None)


# Dua fungsi berikutnya menangani verifikasi OTP untuk naik ke tingkat AL2. Saat nasabah meminta
# OTP, kode 6 digit dibuat, di-hash, dan dibatasi frekuensi permintaannya; bagi pengguna tamu,
# respons dibuat seragam meskipun nomor HP tidak terdaftar untuk mencegah enumerasi akun.
# Saat kode dikonfirmasi, salah 3 kali berturut-turut akan mengunci sesi selama 15 menit dan
# memicu handoff ke agen, sedangkan jika berhasil pada sesi tamu, seluruh percakapan dan tiketnya
# otomatis ditautkan ke akun nasabah pemilik nomor tersebut.
def request_otp(user: dict, phone: str = "") -> dict:
    lk = otp_locked_until(user)
    if lk:
        raise AuthError(
            f"Verifikasi OTP untuk sesi ini dikunci sampai {ts(lk)} UTC karena 3x gagal berturut-turut. "
            "Percakapan Anda sudah diteruskan ke agen manusia.",
            423,
        )

    with connect() as c:
        target_id, target_phone = user["id"], None
        if user.get("is_guest"):
            digits = "".join(ch for ch in phone or "" if ch.isdigit())
            if len(digits) < 9:
                raise AuthError("Masukkan nomor HP yang terdaftar di bank untuk verifikasi.", 400)
            row = c.execute(
                "SELECT id, phone FROM users WHERE is_guest=0 AND role='customer' "
                "AND REPLACE(REPLACE(phone,'-',''),' ','')=?",
                (digits,),
            ).fetchone()
            target_id, target_phone = (row["id"], row["phone"]) if row else (None, digits)
        else:
            u = c.execute("SELECT phone FROM users WHERE id=?", (user["id"],)).fetchone()
            if not u or not u["phone"]:
                raise AuthError(
                    "Nomor HP belum terdaftar pada akun ini, sehingga verifikasi OTP tidak tersedia. "
                    "Silakan hubungi kanal resmi bank untuk memperbarui data.",
                    409,
                )
            target_phone = u["phone"]

        since = ts(now() - timedelta(minutes=10))
        recent = c.execute(
            "SELECT COUNT(*) FROM otp_challenges WHERE (user_id=? OR session_token=?) AND created_at>=?",
            (user["id"], user["session_token"], since),
        ).fetchone()[0]
        if recent >= OTP_MAX_REQUESTS:
            raise AuthError("Terlalu banyak permintaan OTP. Coba lagi dalam 10 menit.", 429)

        code = f"{secrets.randbelow(10**6):06d}"
        salt = secrets.token_hex(8)

        c.execute("UPDATE otp_challenges SET used=1 WHERE session_token=? AND used=0", (user["session_token"],))
        cur = c.execute(
            """INSERT INTO otp_challenges(user_id,session_token,code_hash,salt,expires_at,created_at,target_user_id)
               VALUES(?,?,?,?,?,?,?) RETURNING id""",
            (
                user["id"],
                user["session_token"],
                _hash_code(code, salt),
                salt,
                ts(now() + timedelta(seconds=OTP_TTL_SEC)),
                ts(now()),
                target_id,
            ),
        )
        challenge_id = cur.fetchone()["id"]

    hint = mask_phone(target_phone)
    log.info("OTP demo untuk %s (%s): %s", user["email"], hint, code if (OTP_DEMO_MODE and target_id) else "******")

    out: dict = {"challenge_id": challenge_id, "channel": f"SMS ke {hint}", "expires_in": OTP_TTL_SEC}
    if OTP_DEMO_MODE and target_id:
        out["demo_otp"] = code
    return out


def confirm_otp(user: dict, challenge_id: int, code: str) -> dict:
    code = (code or "").strip()
    lk = otp_locked_until(user)
    if lk:
        raise AuthError(f"Verifikasi OTP untuk sesi ini dikunci sampai {ts(lk)} UTC.", 423)

    # Error ditampung terlebih dahulu dan baru dilempar setelah blok `with connect()` selesai
    # agar pembaruan jumlah percobaan salah atau penguncian sesi tetap tersimpan (commit) di database.
    error: AuthError | None = None
    linked: int | None = None

    with connect() as c:
        ch = c.execute(
            "SELECT * FROM otp_challenges WHERE id=? AND user_id=?",
            (challenge_id, user["id"]),
        ).fetchone()

        if not ch or ch["session_token"] != user["session_token"]:
            error = AuthError("Kode verifikasi tidak ditemukan untuk sesi ini. Minta kode baru.", 404)
        elif ch["used"]:
            error = AuthError("Kode ini sudah tidak berlaku. Minta kode baru.", 410)
        elif parse_ts(ch["expires_at"]) <= now():
            c.execute("UPDATE otp_challenges SET used=1 WHERE id=?", (challenge_id,))
            error = AuthError("Kode OTP sudah kedaluwarsa. Minta kode baru.", 410)
        elif not ch["target_user_id"] or not hmac.compare_digest(_hash_code(code, ch["salt"]), ch["code_hash"]):
            attempts = ch["attempts"] + 1
            c.execute(
                "UPDATE otp_challenges SET attempts=?, used=? WHERE id=?",
                (attempts, 1 if attempts >= OTP_MAX_ATTEMPTS else 0, challenge_id),
            )
            cur_streak = c.execute(
                "SELECT otp_fail_streak FROM sessions WHERE token=?",
                (user["session_token"],),
            ).fetchone()[0]
            streak = int(cur_streak or 0) + 1

            if streak >= OTP_FAIL_LOCK_STREAK:
                until = ts(now() + timedelta(minutes=OTP_SESSION_LOCK_MIN))
                c.execute(
                    "UPDATE sessions SET otp_fail_streak=0, otp_locked_until=? WHERE token=?",
                    (until, user["session_token"]),
                )
                c.execute("UPDATE otp_challenges SET used=1 WHERE session_token=?", (user["session_token"],))
                error = AuthError(
                    f"Kode OTP salah {OTP_FAIL_LOCK_STREAK}x berturut-turut. Demi keamanan, verifikasi sesi ini "
                    f"dikunci {OTP_SESSION_LOCK_MIN} menit dan percakapan Anda dialihkan ke agen manusia.",
                    423,
                )
                error.locked_now = True
            else:
                c.execute(
                    "UPDATE sessions SET otp_fail_streak=? WHERE token=?",
                    (streak, user["session_token"]),
                )
                left_session = OTP_FAIL_LOCK_STREAK - streak
                left = min(OTP_MAX_ATTEMPTS - attempts, left_session)
                msg = (
                    f"Kode OTP salah. Sisa percobaan: {left}."
                    if attempts < OTP_MAX_ATTEMPTS
                    else "Kode OTP salah dan sudah tidak berlaku. Minta kode baru."
                )
                error = AuthError(msg, 401)
        else:
            c.execute("UPDATE otp_challenges SET used=1 WHERE id=?", (challenge_id,))
            target = ch["target_user_id"]
            if user.get("is_guest") and target != user["id"]:
                for table in ("cases", "evidence", "tickets"):
                    c.execute(f"UPDATE {table} SET user_id=? WHERE user_id=?", (target, user["id"]))
                c.execute("UPDATE sessions SET user_id=? WHERE token=?", (target, user["session_token"]))
                linked = target

            c.execute(
                "UPDATE sessions SET al2_until=?, al3_until=NULL, otp_fail_streak=0 WHERE token=?",
                (ts(now() + timedelta(minutes=AL2_TTL_MIN)), user["session_token"]),
            )

    if error:
        raise error
    return {"level": 2, "linked_user_id": linked}


# Setelah nasabah lolos verifikasi OTP (AL2), fungsi ini memvalidasi PIN transaksi untuk naik
# ke tingkat tertinggi (AL3). Jika PIN salah sebanyak batas maksimal, verifikasi PIN dikunci
# dan status AL2/AL3 pada sesi aktif langsung dicabut demi keamanan.
def verify_pin(user: dict, pin: str, case_id: str | None = None) -> dict:
    from .security import verify_password

    if session_level(user) < 2:
        raise AuthError("Selesaikan verifikasi OTP (AL2) terlebih dahulu.", 403)

    error: AuthError | None = None
    updated: list[str] = []

    with connect() as c:
        u = c.execute(
            "SELECT txn_pin_hash, pin_failed, pin_locked_until FROM users WHERE id=?",
            (user["id"],),
        ).fetchone()
        locked = parse_ts(u["pin_locked_until"]) if u else None

        if not u or not u["txn_pin_hash"]:
            error = AuthError("PIN transaksi belum diatur untuk akun ini.", 409)
        elif locked and locked > now():
            error = AuthError(
                f"Verifikasi PIN dikunci sampai {ts(locked)} UTC karena terlalu banyak percobaan salah.",
                423,
            )
        elif not verify_password((pin or "").strip(), u["txn_pin_hash"]):
            failed = (u["pin_failed"] or 0) + 1
            if failed >= PIN_MAX_ATTEMPTS:
                c.execute(
                    "UPDATE users SET pin_failed=0, pin_locked_until=? WHERE id=?",
                    (ts(now() + timedelta(minutes=PIN_LOCK_MIN)), user["id"]),
                )
                c.execute(
                    "UPDATE sessions SET al2_until=NULL, al3_until=NULL WHERE token=?",
                    (user["session_token"],),
                )
                error = AuthError(
                    f"PIN salah {PIN_MAX_ATTEMPTS} kali. Verifikasi PIN dikunci {PIN_LOCK_MIN} menit dan "
                    "status verifikasi sesi ini dicabut.",
                    423,
                )
                error.locked_now = True
            else:
                c.execute("UPDATE users SET pin_failed=? WHERE id=?", (failed, user["id"]))
                error = AuthError(f"PIN salah. Sisa percobaan: {PIN_MAX_ATTEMPTS - failed}.", 401)
        else:
            c.execute("UPDATE users SET pin_failed=0, pin_locked_until=NULL WHERE id=?", (user["id"],))
            al2 = parse_ts(user.get("al2_until"))
            al3 = min(now() + timedelta(minutes=AL3_TTL_MIN), al2) if al2 else now() + timedelta(minutes=AL3_TTL_MIN)
            c.execute("UPDATE sessions SET al3_until=? WHERE token=?", (ts(al3), user["session_token"]))

            if case_id:
                cur = c.execute(
                    """UPDATE cases SET verified_level=GREATEST(verified_level,3), updated_at=utc_now_text()
                       WHERE id=? AND user_id=? AND status NOT IN ('Selesai','Ditolak')""",
                    (case_id, user["id"]),
                )
                if cur.rowcount:
                    updated.append(case_id)

    if error:
        raise error
    return {"level": 3, "cases_verified": updated}


# Ketiga fungsi di bawah membaca data rekening dan riwayat mutasi secara deterministik dari database
# tanpa melibatkan model AI. Parameter pencarian mutasi mendukung filter tanggal, nama lawan transaksi,
# nominal minimal, maupun arah dana masuk/keluar hasil ekstraksi bahasa alami nasabah.
def accounts(user_id: int) -> list[dict]:
    with connect() as c:
        rows = c.execute(
            """SELECT id, account_number, product, holder_name, balance, currency, status, updated_at
               FROM bank_accounts WHERE user_id=? ORDER BY id""",
            (user_id,),
        ).fetchall()

    return [
        {
            **dict(r),
            "account_masked": mask_account(r["account_number"]),
            "balance_text": rupiah(r["balance"]),
        }
        for r in rows
    ]


def transactions(user_id: int, account_id: int, limit: int = 5, query=None) -> list[dict]:
    where, args = ["account_id=?"], [account_id]

    if query is not None:
        if query.start:
            start_dt = query.start.astimezone(timezone.utc) if query.start.tzinfo else query.start
            where.append("posted_at>=?")
            args.append(ts(start_dt))
        if query.end:
            end_dt = query.end.astimezone(timezone.utc) if query.end.tzinfo else query.end
            where.append("posted_at<?")
            args.append(ts(end_dt))
        if query.counterparty:
            where.append("LOWER(description) LIKE ?")
            args.append(f"%{query.counterparty.lower()}%")
        if query.min_amount:
            where.append("ABS(amount)>=?")
            args.append(query.min_amount)
        if query.direction == "masuk":
            where.append("amount>0")
        elif query.direction == "keluar":
            where.append("amount<0")
        limit = query.limit

    with connect() as c:
        own = c.execute(
            "SELECT 1 FROM bank_accounts WHERE id=? AND user_id=?",
            (account_id, user_id),
        ).fetchone()
        if not own:
            raise AuthError("Rekening tidak ditemukan.", 404)

        rows = c.execute(
            f"""SELECT posted_at, description, amount FROM bank_transactions
                WHERE {' AND '.join(where)} ORDER BY posted_at DESC, id DESC LIMIT ?""",
            (*args, limit),
        ).fetchall()

    return [
        {**dict(r), "amount_text": ("+" if r["amount"] > 0 else "") + rupiah(r["amount"])}
        for r in rows
    ]


def account_reply(user_id: int, want_mutations: bool, query=None) -> tuple[str, dict]:
    accs = accounts(user_id)
    if not accs:
        return (
            "Identitas Anda sudah terverifikasi, tetapi belum ada rekening yang terhubung dengan akun ini. "
            "Silakan hubungi kanal resmi bank.",
            {"accounts": 0},
        )

    lines = ["Berikut informasi rekening Anda (data demo, bukan rekening nyata):"]
    shown = 0
    for a in accs:
        lines.append(
            f"• {a['product']} {a['account_masked']} a.n. {a['holder_name']}: saldo {a['balance_text']} "
            f"(per {a['updated_at']} UTC)"
        )
        if want_mutations:
            txs = transactions(user_id, a["id"], query=query)
            desc = query.describe() if query is not None else ""
            if txs:
                lines.append(f"  Transaksi{' (' + desc + ')' if desc else ' terakhir'}:")
            else:
                lines.append(f"  Tidak ada transaksi{' untuk ' + desc if desc else ''}.")
            for t in txs:
                lines.append(f"   – {t['posted_at'][:10]} {t['description']}: {t['amount_text']}")
            shown += len(txs)

    lines.append("Data ini hanya ditampilkan untuk Anda dan tidak disimpan di riwayat percakapan.")
    return "\n".join(lines), {"accounts": len(accs), "transactions": shown}


# Kedua fungsi berikut digunakan oleh Card Agent untuk menampilkan daftar kartu milik nasabah
# serta melakukan pemblokiran darurat sementara secara langsung saat kartu dilaporkan hilang.
def cards(user_id: int) -> list[dict]:
    with connect() as c:
        return [dict(r) for r in c.execute("SELECT * FROM cards WHERE user_id=? ORDER BY id", (user_id,))]


def block_cards(user_id: int, kind: str = "", reason: str = "") -> list[dict]:
    sql = "SELECT * FROM cards WHERE user_id=? AND status='Aktif'" + (" AND kind=?" if kind else "")
    params = (user_id, kind) if kind else (user_id,)

    with connect() as c:
        rows = c.execute(sql, params).fetchall()
        for r in rows:
            c.execute(
                "UPDATE cards SET status='Diblokir sementara', blocked_at=?, blocked_reason=? WHERE id=?",
                (ts(now()), reason[:200], r["id"]),
            )

    return [dict(r) | {"status": "Diblokir sementara"} for r in rows]


# Terakhir, fungsi ini mengisi data simulasi awal untuk akun nasabah demo (nomor HP, PIN transaksi,
# kartu debit & kredit fiktif, serta saldo dan riwayat transaksi) saat database pertama kali dibuat.
def seed_demo(c) -> None:
    from .security import hash_password

    cu = c.execute("SELECT id FROM users WHERE email='customer@vteki.id'").fetchone()
    if cu and not c.execute("SELECT 1 FROM cards WHERE user_id=?", (cu["id"],)).fetchone():
        c.execute(
            "INSERT INTO cards(user_id,card_masked,kind,daily_limit) VALUES(?,?,?,?)",
            (cu["id"], "•••• 4321", "debit", 10_000_000),
        )
        c.execute(
            "INSERT INTO cards(user_id,card_masked,kind,daily_limit) VALUES(?,?,?,?)",
            (cu["id"], "•••• 8765", "kredit", 25_000_000),
        )

    u = c.execute(
        "SELECT id, phone, txn_pin_hash, name FROM users WHERE email='customer@vteki.id'",
    ).fetchone()
    if not u:
        return

    if not u["phone"]:
        c.execute("UPDATE users SET phone=? WHERE id=?", ("081234567890", u["id"]))
    if not u["txn_pin_hash"]:
        c.execute("UPDATE users SET txn_pin_hash=? WHERE id=?", (hash_password("246810"), u["id"]))

    if c.execute("SELECT 1 FROM bank_accounts WHERE user_id=?", (u["id"],)).fetchone():
        return

    cur = c.execute(
        """INSERT INTO bank_accounts(user_id,account_number,product,holder_name,balance,updated_at)
           VALUES(?,?,?,?,?,?) RETURNING id""",
        (u["id"], "8830127790", "Tabungan Demo", u["name"], 12_450_000, ts(now())),
    )
    acc = cur.fetchone()["id"]
    base = now() - timedelta(days=6)
    sample_txs = [
        ("Setoran tunai", 5_000_000),
        ("Transfer ke Andi", -750_000),
        ("Pembayaran listrik", -325_000),
        ("Gaji bulanan", 8_000_000),
        ("Belanja QRIS", -185_000),
        ("Tarik tunai ATM", -500_000),
    ]
    for i, (desc, amount) in enumerate(sample_txs):
        c.execute(
            "INSERT INTO bank_transactions(account_id,posted_at,description,amount) VALUES(?,?,?,?)",
            (acc, ts(base + timedelta(days=i)), desc, amount),
        )