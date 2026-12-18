"""WebSocket /ws: jalur kabar live antara server dan semua browser.

Browser → server: {"type": "page", "page": "designer"}
                  {"type": "lock", "templateId": "...", "name": "STIKER INF"}  minta kunci (mulai mengedit)
                  {"type": "take", "templateId": "..."}       admin: ambil alih kunci
                  {"type": "unlock"}                          lepas kunci
Server → browser: hello, state (presence + locks), lock-result, lock-lost,
                  template-saved, template-deleted, templates-reloaded, kicked
"""
import asyncio
import secrets

import anyio
from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from auth import purge_expired, session_from_token
from live import Conn, manager

router = APIRouter()

SWEEP_SECONDS = 30


@router.websocket("/ws")
async def ws_endpoint(ws: WebSocket, token: str = ""):
    # browser tidak bisa mengirim header Authorization di WebSocket → token lewat query ?token=
    auth = await anyio.to_thread.run_sync(lambda: session_from_token(token, touch=False))
    await ws.accept()
    if auth is None:
        await ws.send_json({"type": "kicked", "reason": "expired"})
        await ws.close(code=4401)
        return

    conn = Conn(id=secrets.token_hex(6), ws=ws, sid=auth.sid, user_id=auth.id, name=auth.name, role=auth.role)
    await manager.add(conn)
    try:
        while True:
            msg = await ws.receive_json()
            kind = msg.get("type")
            tid = str(msg.get("templateId") or "")
            if kind == "page":
                conn.page = str(msg.get("page", ""))[:20]
                await manager.push_state()
            elif kind in ("lock", "take") and tid:
                force = kind == "take" and conn.role == "admin"
                ok, holder = await manager.acquire(conn, tid, force=force, template_name=str(msg.get("name", ""))[:200])
                await manager.send(conn, {"type": "lock-result", "templateId": tid, "ok": ok,
                                          "holder": holder.name if holder else None})
            elif kind == "unlock":
                await manager.release(conn, tid or None)
    except (WebSocketDisconnect, RuntimeError, ValueError):
        pass
    finally:
        await manager.remove(conn)


async def sweep_sessions():
    """Tugas latar: tiap 30 detik hapus sesi kedaluwarsa & putuskan koneksinya (logout otomatis)."""
    while True:
        await asyncio.sleep(SWEEP_SECONDS)
        try:
            valid = await anyio.to_thread.run_sync(purge_expired)
            await manager.close_where(lambda c: c.sid not in valid, "expired")
        except Exception as e:   # jangan sampai tugas latar mati karena satu error
            print("sweep_sessions error:", e)
