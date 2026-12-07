import asyncio
import logging
import secrets
from typing import Optional

import httpx
from fastapi import HTTPException

from . import identity, knowledge
from .config import KNOWLEDGE_AUTO_SYNC, KNOWLEDGE_DIR, TELEGRAM_BOT_TOKEN
from .db import IntegrityError, connect, init_db
from .main import _greeting, _new_case, process_message
from .security import audit, create_token, current_user, hash_password

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
logging.getLogger("httpx").setLevel(logging.WARNING)
log = logging.getLogger("vteki.telegram")

TG_API = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}"


def _init_bridge_table():
    # Tabel telegram_bridge kini termasuk skema utama di db.init_db(); perintah ini tetap
    # dipertahankan agar bot aman dijalankan pada database yang dibuat versi sebelumnya.
    with connect() as c:
        c.execute(
            """CREATE TABLE IF NOT EXISTS telegram_bridge (
                chat_id BIGINT PRIMARY KEY,
                user_id BIGINT NOT NULL,
                last_sent_msg_id BIGINT DEFAULT 0
            )"""
        )


def _get_or_create_tg_user(chat_id: int, full_name: str) -> dict:
    """Ambil atau buat akun customer & sesi aktif untuk pengguna Telegram."""
    email = f"tg_{chat_id}@telegram.vteki.local"
    display_name = (full_name or f"Telegram {chat_id}").strip()[:100]
    is_new = False

    with connect() as c:
        row = c.execute("SELECT * FROM users WHERE email=?", (email,)).fetchone()
        if not row:
            cur = c.execute(
                "INSERT INTO users(email,name,role,password_hash) VALUES(?,?,'customer',?) RETURNING id",
                (email, display_name, hash_password(secrets.token_urlsafe(24))),
            )
            uid = cur.fetchone()["id"]
            is_new = True
        else:
            uid = row["id"]

        sess = c.execute(
            "SELECT token FROM sessions WHERE user_id=? ORDER BY created_at DESC LIMIT 1", (uid,)
        ).fetchone()
        if sess:
            token = sess["token"]
        else:
            token = create_token()
            c.execute("INSERT INTO sessions(token,user_id) VALUES(?,?)", (token, uid))

        bridge = c.execute(
            "SELECT last_sent_msg_id FROM telegram_bridge WHERE chat_id=?", (chat_id,)
        ).fetchone()
        if not bridge:
            max_id = c.execute("SELECT COALESCE(MAX(id), 0) FROM messages").fetchone()[0]
            c.execute(
                "INSERT INTO telegram_bridge(chat_id, user_id, last_sent_msg_id) VALUES(?,?,?)",
                (chat_id, uid, max_id),
            )

    if is_new:
        audit(email, f"Registrasi otomatis user Telegram chat_id={chat_id}")

    user = dict(current_user(f"Bearer {token}"))
    user["channel"] = "telegram"
    return user

def _get_active_case_id(user_id: int) -> Optional[str]:
    with connect() as c:
        row = c.execute(
            """SELECT id FROM cases
               WHERE user_id=? AND status NOT IN ('Selesai', 'Ditolak')
               ORDER BY updated_at DESC LIMIT 1""",
            (user_id,),
        ).fetchone()
    return row["id"] if row else None


def _create_tg_case(user: dict, subject: str = "Percakapan Telegram") -> str:
    try:
        return _new_case(user, subject=subject, channel="telegram")
    except IntegrityError:
        return _new_case(user, subject=f"[Telegram] {subject}", channel="web")


def _update_last_sent(chat_id: int, msg_id: int):
    if not msg_id:
        return
    with connect() as c:
        c.execute(
            "UPDATE telegram_bridge SET last_sent_msg_id = GREATEST(last_sent_msg_id, ?) WHERE chat_id=?",
            (msg_id, chat_id),
        )


async def _send_text(client: httpx.AsyncClient, chat_id: int, text: str):
    """Kirim pesan ke Telegram (otomatis dipecah jika lebih dari 4000 karakter)."""
    clean = (text or "").strip() or "(Tidak ada balasan)"
    chunks = [clean[i : i + 4000] for i in range(0, len(clean), 4000)]
    for chunk in chunks:
        resp = await client.post(
            f"{TG_API}/sendMessage",
            json={"chat_id": chat_id, "text": chunk},
            timeout=15.0,
        )
        if resp.status_code != 200:
            log.warning("Gagal kirim pesan ke chat_id=%s: %s", chat_id, resp.text)


def _handle_command_sync(chat_id: int, user: dict, text: str) -> str:
    parts = text.split()
    cmd = parts[0].lower().split("@")[0]

    if cmd == "/start":
        case_id = _create_tg_case(user, "Percakapan Telegram")
        return (
            f"{_greeting()}\n\n"
            f"ID Percakapan: {case_id}\n"
            "Perintah tersedia:\n"
            "• /baru — Mulai percakapan / tiket baru\n"
            "• /status — Cek status tiket aktif\n"
            "• /otp <no_hp> — Minta OTP verifikasi identitas (AL2)\n"
            "• /verifikasi <id_challenge> <kode_otp> — Konfirmasi OTP"
        )

    if cmd == "/baru":
        case_id = _create_tg_case(user, "Percakapan baru (Telegram)")
        return f"Percakapan baru dimulai ({case_id}). Silakan tulis pertanyaan atau keluhan Anda."

    if cmd == "/status":
        with connect() as c:
            rows = c.execute(
                "SELECT id, subject, status, updated_at FROM cases WHERE user_id=? ORDER BY updated_at DESC LIMIT 5",
                (user["id"],),
            ).fetchall()
        if not rows:
            return "Belum ada riwayat percakapan. Langsung kirim pesan untuk memulai."
        lines = ["Riwayat 5 percakapan terakhir Anda:"]
        for r in rows:
            lines.append(f"• {r['id']} [{r['status']}] — {r['subject']}")
        return "\n".join(lines)

    if cmd == "/otp":
        if len(parts) < 2:
            return "Format: /otp <nomor_hp_terdaftar>\nContoh: /otp 081234567890"
        try:
            res = identity.request_otp(user, parts[1].strip())
            demo_hint = f"\nKode OTP (Mode Demo): {res['demo_code']}" if res.get("demo_code") else ""
            return (
                f"OTP dikirim ke {res.get('masked_target', 'nomor terdaftar')}.\n"
                f"Challenge ID: {res['challenge_id']}{demo_hint}\n\n"
                f"Ketik: /verifikasi {res['challenge_id']} <kode_otp>"
            )
        except identity.AuthError as exc:
            return f"Gagal meminta OTP: {exc}"

    if cmd == "/verifikasi":
        if len(parts) < 3 or not parts[1].isdigit():
            return "Format: /verifikasi <challenge_id> <kode_otp>\nContoh: /verifikasi 1 123456"
        try:
            identity.confirm_otp(user, int(parts[1]), parts[2].strip())
            return "✅ Verifikasi berhasil! Sesi Anda naik ke tingkat AL2 (berlaku 15 menit). Silakan lanjutkan pertanyaan Anda."
        except identity.AuthError as exc:
            return f"❌ Verifikasi gagal: {exc}"

    return "Perintah tidak dikenali. Ketik /start untuk bantuan atau langsung kirim pertanyaan Anda."


def _process_chat_sync(chat_id: int, user: dict, text: str) -> str:
    knowledge.invalidate_index()
    case_id = _get_active_case_id(user["id"])
    if not case_id:
        case_id = _create_tg_case(user, text[:80])

    try:
        res = process_message(user, text, case_id, channel="telegram")
    except HTTPException as exc:
        if exc.status_code == 409:
            new_case_id = _create_tg_case(user, text[:80])
            res = process_message(user, text, new_case_id, channel="telegram")
        else:
            return f"Maaf, permintaan tidak dapat diproses: {exc.detail}"

    _update_last_sent(chat_id, res.get("message_id", 0))

    reply = res.get("reply") or ""
    sources = res.get("sources") or []
    if sources:
        src_titles = ", ".join(dict.fromkeys(s["title"] for s in sources if s.get("title")))
        if src_titles:
            reply += f"\n\n📚 Referensi: {src_titles}"
    return reply


async def _handle_update(client: httpx.AsyncClient, update: dict):
    msg = update.get("message") or update.get("edited_message")
    if not msg or not msg.get("text"):
        return

    chat_id = msg["chat"]["id"]
    sender = msg.get("from") or {}
    full_name = f"{sender.get('first_name', '')} {sender.get('last_name', '')}".strip()
    text = msg["text"].strip()

    try:
        await client.post(f"{TG_API}/sendChatAction", json={"chat_id": chat_id, "action": "typing"})

        user = await asyncio.to_thread(_get_or_create_tg_user, chat_id, full_name)
        if text.startswith("/"):
            reply = await asyncio.to_thread(_handle_command_sync, chat_id, user, text)
        else:
            reply = await asyncio.to_thread(_process_chat_sync, chat_id, user, text)

        await _send_text(client, chat_id, reply)
    except Exception as exc:
        log.exception("Gagal memproses pesan dari chat_id=%s", chat_id)
        await _send_text(client, chat_id, f"⚠️ Terjadi error internal: {type(exc).__name__}: {exc}")


async def _poll_agent_replies(client: httpx.AsyncClient):
    """Meneruskan balasan Admin/Sistem dari Web Ops Dashboard ke Telegram secara berkala."""
    while True:
        await asyncio.sleep(3)
        try:
            with connect() as c:
                bridges = c.execute("SELECT chat_id, user_id, last_sent_msg_id FROM telegram_bridge").fetchall()
                pending = []
                for b in bridges:
                    rows = c.execute(
                        """SELECT m.id, m.case_id, m.sender, m.content
                           FROM messages m
                           JOIN cases cs ON cs.id = m.case_id
                           WHERE cs.user_id = ? AND m.id > ? AND m.sender IN ('agent', 'system')
                           ORDER BY m.id ASC""",
                        (b["user_id"], b["last_sent_msg_id"]),
                    ).fetchall()
                    for r in rows:
                        pending.append((b["chat_id"], dict(r)))

            for chat_id, row in pending:
                prefix = f"👨‍💼 Agen CS ({row['case_id']}):\n" if row["sender"] == "agent" else f"ℹ️ Sistem ({row['case_id']}):\n"
                await _send_text(client, chat_id, prefix + row["content"])
                _update_last_sent(chat_id, row["id"])
        except Exception as exc:
            log.warning("Error saat sinkronisasi balasan agen ke Telegram: %s", exc)


async def run_bot():
    if not TELEGRAM_BOT_TOKEN:
        raise RuntimeError("TELEGRAM_BOT_TOKEN belum diisi di file .env!")

    init_db()
    _init_bridge_table()
    if KNOWLEDGE_AUTO_SYNC:
        knowledge.sync_knowledge_dir(KNOWLEDGE_DIR)

    async with httpx.AsyncClient() as client:
        me = (await client.get(f"{TG_API}/getMe")).json()
        if not me.get("ok"):
            raise RuntimeError(f"Token Telegram tidak valid: {me}")
        bot_username = me["result"]["username"]
        log.info("Bot Telegram aktif: @%s", bot_username)

        asyncio.create_task(_poll_agent_replies(client))
        offset = 0

        while True:
            try:
                resp = await client.get(
                    f"{TG_API}/getUpdates",
                    params={"offset": offset, "timeout": 30, "allowed_updates": '["message"]'},
                    timeout=40.0,
                )
                data = resp.json()
                if not data.get("ok"):
                    log.error("Telegram getUpdates error: %s", data)
                    await asyncio.sleep(3)
                    continue

                for upd in data.get("result", []):
                    offset = upd["update_id"] + 1
                    asyncio.create_task(_handle_update(client, upd))
            except httpx.ReadTimeout:
                continue
            except Exception as exc:
                log.warning("Koneksi polling Telegram terganggu, mencoba lagi dalam 3 detik: %s", exc)
                await asyncio.sleep(3)


if __name__ == "__main__":
    asyncio.run(run_bot())