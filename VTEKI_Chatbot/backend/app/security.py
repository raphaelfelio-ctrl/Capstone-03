"""Keamanan aplikasi: hashing kata sandi & PIN, manajemen sesi, otorisasi peran, dan audit log.

Modul ini menyediakan primitif kriptografi untuk menyimpan kredensial secara aman
menggunakan PBKDF2-HMAC-SHA256, dependency FastAPI untuk memvalidasi token sesi serta
memeriksa hak akses peran (nasabah, agen admin, maupun supervisor), dan pencatatan jejak
aktivitas sistem ke tabel `audit`.
"""
from __future__ import annotations

import hashlib
import hmac
import secrets

from fastapi import Depends, Header, HTTPException

from .config import APP_SECRET  # noqa: F401
from .db import connect


# Kata sandi maupun PIN transaksi tidak pernah disimpan dalam bentuk teks polos.
# Fungsi berikut menghasilkan salt acak 16-byte dan menghitung hash PBKDF2-HMAC-SHA256
# sebanyak 180.000 iterasi, lalu membandingkannya secara constant-time untuk mencegah timing attack.
def hash_password(password: str) -> str:
    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), 180_000).hex()
    return f"{salt}${digest}"


def verify_password(password: str, stored: str) -> bool:
    try:
        salt, expected = stored.split("$", 1)
        actual = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), 180_000).hex()
        return hmac.compare_digest(actual, expected)
    except ValueError:
        return False


# Setiap sesi login diwakili oleh bearer token acak yang disimpan di server agar dapat
# dicabut sewaktu-waktu saat logout. Pada setiap permintaan API, `current_user` memuat
# profil pengguna sekaligus menghitung ulang tingkat autentikasi efektifnya (AL0–AL3),
# sementara `public_user` menyaring atribut sensitif sesi sebelum dikirim ke antarmuka web.
def create_token() -> str:
    return secrets.token_urlsafe(36)


def current_user(authorization: str | None = Header(default=None)) -> dict:
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(401, "Silakan login terlebih dahulu.")

    token = authorization[7:].strip()
    with connect() as c:
        row = c.execute(
            """SELECT u.id, u.email, u.name, u.role, u.guardrail_strikes, u.ai_suspended,
                      u.is_guest, u.staff_role, s.token AS session_token, s.al2_until,
                      s.al3_until, s.otp_locked_until, s.channel
               FROM sessions s
               JOIN users u ON u.id=s.user_id
               WHERE s.token=?""",
            (token,),
        ).fetchone()

    if not row:
        raise HTTPException(401, "Sesi tidak valid. Silakan login kembali.")

    from .identity import session_level

    user = dict(row)
    user["auth_level"] = session_level(user)
    return user


def public_user(user: dict) -> dict:
    hidden = ("session_token", "al2_until", "al3_until", "otp_locked_until")
    return {k: v for k, v in user.items() if k not in hidden}


# Dependency otorisasi di bawah membatasi akses endpoint administratif berdasarkan peran
# staf (agen maupun supervisor), diikuti pencatatan jejak audit untuk setiap tindakan penting.
def admin_only(user: dict = Depends(current_user)) -> dict:
    if user["role"] != "admin":
        raise HTTPException(403, "Fitur ini hanya tersedia untuk Admin.")
    return user


def supervisor_only(user: dict = Depends(current_user)) -> dict:
    if user["role"] != "admin" or (user.get("staff_role") or "supervisor") != "supervisor":
        raise HTTPException(403, "Fitur ini hanya tersedia untuk Supervisor.")
    return user


def audit(user_email: str, action: str) -> None:
    with connect() as c:
        c.execute("INSERT INTO audit(user_email,action) VALUES(?,?)", (user_email, action[:500]))