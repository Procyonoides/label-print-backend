"""Status live: siapa yang online dan siapa yang sedang mengedit template (kunci).

Semua disimpan di memori proses uvicorn (bukan database), karena sifatnya sementara:
kalau uvicorn di-restart, semua koneksi tersambung ulang dan kunci diminta ulang.
Browser tersambung lewat WebSocket (api_live.py), server mengirim kabar ke semua PC.
"""
import time
from dataclasses import dataclass
from typing import Optional

import anyio
from fastapi import WebSocket


@dataclass
class Conn:
    """Satu tab browser yang sedang tersambung."""
    id: str
    ws: WebSocket
    sid: str            # sesi login (hash token)
    user_id: int
    name: str           # nama tampilan
    role: str
    page: str = ""      # halaman yang sedang dibuka (print/data/designer/settings)


@dataclass
class Lock:
    """Template yang sedang dipegang (diedit) oleh satu koneksi."""
    template_id: str
    conn_id: str
    sid: str
    user_id: int
    name: str
    since: float
    template_name: str = ""


class LiveManager:
    def __init__(self):
        self.conns: dict[str, Conn] = {}
        self.locks: dict[str, Lock] = {}

    # ---------- data yang dikirim ke browser ----------
    def presence(self) -> list[dict]:
        editing = {lk.conn_id: lk for lk in self.locks.values()}
        return [
            {"connId": c.id, "userId": c.user_id, "name": c.name, "role": c.role, "page": c.page,
             "editing": editing[c.id].template_id if c.id in editing else None,
             "editingName": editing[c.id].template_name if c.id in editing else None}
            for c in self.conns.values()
        ]

    def locks_payload(self) -> dict:
        return {tid: {"connId": lk.conn_id, "userId": lk.user_id, "name": lk.name, "since": lk.since}
                for tid, lk in self.locks.items()}

    def state(self) -> dict:
        return {"type": "state", "presence": self.presence(), "locks": self.locks_payload()}

    # ---------- kirim ----------
    async def send(self, conn: Conn, msg: dict):
        try:
            await conn.ws.send_json(msg)
        except Exception:
            pass   # koneksi sudah putus; dibersihkan saat loop penerima selesai

    async def broadcast(self, msg: dict, exclude: Optional[str] = None):
        for c in list(self.conns.values()):
            if c.id != exclude:
                await self.send(c, msg)

    async def push_state(self):
        await self.broadcast(self.state())

    # ---------- koneksi ----------
    async def add(self, conn: Conn):
        self.conns[conn.id] = conn
        await self.send(conn, {"type": "hello", "connId": conn.id})
        await self.push_state()

    async def remove(self, conn: Conn):
        self.conns.pop(conn.id, None)
        for tid in [t for t, lk in self.locks.items() if lk.conn_id == conn.id]:
            del self.locks[tid]   # tab ditutup / PC mati → kunci lepas
        await self.push_state()

    async def close_where(self, match, reason: str):
        """Putuskan koneksi yang cocok (misal sesi logout/kedaluwarsa), beri tahu alasannya dulu."""
        for c in [c for c in self.conns.values() if match(c)]:
            await self.send(c, {"type": "kicked", "reason": reason})
            try:
                await c.ws.close(code=4401)
            except Exception:
                pass
            await self.remove(c)

    # ---------- kunci template ----------
    def holder(self, template_id: str) -> Optional[Lock]:
        return self.locks.get(template_id)

    async def acquire(self, conn: Conn, template_id: str, force: bool = False,
                      template_name: str = "") -> tuple[bool, Optional[Lock]]:
        """Minta kunci. Satu koneksi hanya memegang satu template (yang sedang dibuka).
        force=True (admin "ambil alih") merebut kunci dari pemegang lain."""
        cur = self.locks.get(template_id)
        if cur and cur.conn_id != conn.id and not force:
            return False, cur
        for tid in [t for t, lk in self.locks.items() if lk.conn_id == conn.id and t != template_id]:
            del self.locks[tid]
        if cur and cur.conn_id != conn.id:   # direbut → kabari pemegang lama
            old = self.conns.get(cur.conn_id)
            if old:
                await self.send(old, {"type": "lock-lost", "templateId": template_id, "by": conn.name})
        if not cur or cur.conn_id != conn.id:
            self.locks[template_id] = Lock(template_id, conn.id, conn.sid, conn.user_id, conn.name, time.time(),
                                           template_name)
        else:
            cur.template_name = template_name or cur.template_name   # nama template bisa berubah
        await self.push_state()
        return True, None

    async def release(self, conn: Conn, template_id: Optional[str] = None):
        for tid in [t for t, lk in self.locks.items()
                    if lk.conn_id == conn.id and (template_id is None or t == template_id)]:
            del self.locks[tid]
        await self.push_state()

    async def clear_locks(self):
        self.locks.clear()
        await self.push_state()


manager = LiveManager()


def from_thread(fn, *args):
    """Panggil fungsi async manager dari endpoint biasa (def), yang jalan di thread pekerja FastAPI."""
    try:
        anyio.from_thread.run(fn, *args)
    except RuntimeError:
        pass   # dipanggil di luar FastAPI (misal script) → tidak ada yang perlu dikabari
