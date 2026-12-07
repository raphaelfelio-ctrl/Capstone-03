"""Pembatas laju permintaan (rate limiter) berbasis jendela geser (sliding window).

Modul ini menyimpan jejak waktu permintaan di memori lokal menggunakan antrean `deque` yang
aman untuk akses konkuren (thread-safe). Antarmuka `hit(key, limit, window)` dirancang
sesederhana mungkin agar mudah diganti dengan Redis (misalnya lewat `ZADD` dan
`ZREMRANGEBYSCORE`) ketika aplikasi dijalankan di beberapa proses atau server sekaligus.
"""
from __future__ import annotations

import threading
import time
from collections import defaultdict, deque

# Setiap kunci identitas (seperti token sesi atau alamat IP tamu) memiliki antrean stempel
# waktu tersendiri yang dilindungi oleh lock agar perhitungan tetap akurat saat ada banyak
# permintaan masuk secara bersamaan.
_lock = threading.Lock()
_hits: dict[str, deque] = defaultdict(deque)


# Saat permintaan baru tiba, stempel waktu yang sudah melewati batas jendela `window` dibuang
# terlebih dahulu. Jika jumlah permintaan aktif masih di bawah `limit`, permintaan diizinkan;
# jika penuh, fungsi mengembalikan status ditolak beserta sisa waktu tunggu dalam detik.
def hit(key: str, limit: int, window: float = 60.0) -> tuple[bool, int]:
    t = time.monotonic()
    with _lock:
        q = _hits[key]
        while q and t - q[0] >= window:
            q.popleft()

        if len(q) >= limit:
            return False, int(window - (t - q[0])) + 1

        q.append(t)
        return True, 0


def reset() -> None:
    with _lock:
        _hits.clear()