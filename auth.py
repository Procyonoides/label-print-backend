"""Login, sesi (token), dan kelola pengguna.

- Password disimpan sebagai hash PBKDF2 (bawaan Python), tidak bisa dibaca balik.
- Token login acak; yang disimpan di database hanya hash-nya (sha256).
- Sesi berakhir sendiri kalau tidak ada aktivitas IDLE_MINUTES menit, atau sudah MAX_HOURS jam.
  Browser menyimpan token di sessionStorage → tutup browser = logout.
"""
import hashlib
import hmac
import os
import re
import secrets
import time
from dataclasses import dataclass
from typing import Literal, Optional

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel
from sqlmodel import Session, delete, func, select

from db import SessionRow, UserRow, engine, get_session
from live import from_thread, manager

# tanpa aktivitas selama ini → logout otomatis (bisa diganti lewat env LABEL_IDLE_MINUTES, misal untuk tes)
IDLE_MINUTES = float(os.environ.get("LABEL_IDLE_MINUTES", 15))
IDLE_GRACE_SECONDS = 120     # kelonggaran di server (browser sudah logout duluan)
MAX_HOURS = 12               # paling lama satu sesi (misal 1 shift)
PBKDF2_ROUNDS = 200_000
TOUCH_EVERY = 30             # detik: last_seen tidak perlu ditulis di setiap request

USERNAME_RE = re.compile(r"^[a-z0-9._-]{3,32}$")
MIN_PASSWORD = 4


# ---------- Password & token ----------

def hash_password(password: str) -> str:
    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), PBKDF2_ROUNDS).hex()
    return f"pbkdf2_sha256${PBKDF2_ROUNDS}${salt}${digest}"


def verify_password(password: str, stored: str) -> bool:
    try:
        _, rounds, salt, digest = stored.split("$")
        test = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), int(rounds)).hex()
        return hmac.compare_digest(test, digest)
    except ValueError:
        return False


def token_id(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def is_expired(s: SessionRow, now: float) -> bool:
    return now - s.last_seen > IDLE_MINUTES * 60 + IDLE_GRACE_SECONDS or now - s.created_at > MAX_HOURS * 3600


@dataclass
class Auth:
    """Siapa yang sedang login (dipakai endpoint lewat Depends)."""
    id: int
    username: str
    name: str
    role: str
    sid: str

    @property
    def is_admin(self) -> bool:
        return self.role == "admin"

    def public(self) -> dict:
        return {"id": self.id, "username": self.username, "name": self.name, "role": self.role}


def session_from_token(token: str, touch: bool = True) -> Optional[Auth]:
    if not token:
        return None
    sid = token_id(token)
    now = time.time()
    with Session(engine) as db:
        s = db.get(SessionRow, sid)
        if s is None:
            return None
        user = db.get(UserRow, s.user_id)
        if user is None or not user.active or is_expired(s, now):
            db.delete(s)
            db.commit()
            return None
        if touch and now - s.last_seen > TOUCH_EVERY:
            s.last_seen = now
            db.add(s)
            db.commit()
        return Auth(user.id, user.username, user.display_name, user.role, sid)


def new_session(db: Session, user: UserRow) -> str:
    token = secrets.token_urlsafe(32)
    now = time.time()
    db.add(SessionRow(id=token_id(token), user_id=user.id, created_at=now, last_seen=now))
    db.commit()
    return token


def purge_expired() -> set[str]:
    """Hapus sesi kedaluwarsa. Mengembalikan id sesi yang masih berlaku."""
    now = time.time()
    with Session(engine) as db:
        valid = set()
        for s in db.exec(select(SessionRow)).all():
            user = db.get(UserRow, s.user_id)
            if is_expired(s, now) or user is None or not user.active:
                db.delete(s)
            else:
                valid.add(s.id)
        db.commit()
        return valid


# ---------- Dependency untuk endpoint ----------

def current_user(authorization: Optional[str] = Header(default=None)) -> Auth:
    token = (authorization or "").removeprefix("Bearer ").strip()
    auth = session_from_token(token)
    if auth is None:
        raise HTTPException(status_code=401, detail="Sesi login sudah berakhir, silakan login lagi")
    return auth


def require_admin(auth: Auth = Depends(current_user)) -> Auth:
    if not auth.is_admin:
        raise HTTPException(status_code=403, detail="Hanya admin yang boleh melakukan ini")
    return auth


# ---------- Endpoint login ----------

router = APIRouter(prefix="/api/auth", tags=["auth"])


def user_public(u: UserRow) -> dict:
    return {"id": u.id, "username": u.username, "name": u.display_name, "role": u.role, "active": u.active,
            "createdAt": u.created_at}


def clean_username(username: str) -> str:
    u = username.strip().lower()
    if not USERNAME_RE.match(u):
        raise HTTPException(status_code=400, detail="Username 3–32 karakter: huruf kecil, angka, titik, - atau _")
    return u


def check_password(password: str):
    if len(password) < MIN_PASSWORD:
        raise HTTPException(status_code=400, detail=f"Password minimal {MIN_PASSWORD} karakter")


def clean_name(name: str) -> str:
    n = name.strip()
    if not n or len(n) > 60:
        raise HTTPException(status_code=400, detail="Nama wajib diisi (maks 60 karakter)")
    return n


def user_count(db: Session) -> int:
    return db.exec(select(func.count()).select_from(UserRow)).one()


@router.get("/status")
def status(db: Session = Depends(get_session)):
    return {"needsSetup": user_count(db) == 0, "idleMinutes": IDLE_MINUTES}


class SetupRequest(BaseModel):
    username: str
    name: str
    password: str


@router.post("/setup")
def setup(req: SetupRequest, db: Session = Depends(get_session)):
    """Buat akun admin pertama. Hanya bisa kalau belum ada pengguna sama sekali."""
    if user_count(db) > 0:
        raise HTTPException(status_code=409, detail="Akun admin sudah pernah dibuat")
    check_password(req.password)
    user = UserRow(username=clean_username(req.username), display_name=clean_name(req.name),
                   password_hash=hash_password(req.password), role="admin")
    db.add(user)
    db.commit()
    db.refresh(user)
    return {"token": new_session(db, user), "user": user_public(user)}


class LoginRequest(BaseModel):
    username: str
    password: str


@router.post("/login")
def login(req: LoginRequest, db: Session = Depends(get_session)):
    user = db.exec(select(UserRow).where(UserRow.username == req.username.strip().lower())).first()
    if user is None or not verify_password(req.password, user.password_hash):
        time.sleep(0.5)   # perlambat tebak-tebakan password
        raise HTTPException(status_code=401, detail="Username atau password salah")
    if not user.active:
        raise HTTPException(status_code=403, detail="Akun ini dinonaktifkan. Hubungi admin.")
    return {"token": new_session(db, user), "user": user_public(user)}


@router.post("/logout")
def logout(auth: Auth = Depends(current_user), db: Session = Depends(get_session)):
    db.exec(delete(SessionRow).where(SessionRow.id == auth.sid))
    db.commit()
    from_thread(manager.close_where, lambda c: c.sid == auth.sid, "logout")
    return {"status": "ok"}


@router.get("/me")
def me(auth: Auth = Depends(current_user)):
    return auth.public()


@router.post("/ping")
def ping(auth: Auth = Depends(current_user)):
    """Dipanggil browser selama pengguna masih aktif, supaya sesi tidak berakhir."""
    return {"status": "ok"}


class PasswordRequest(BaseModel):
    old: str
    new: str


@router.post("/password")
def change_password(req: PasswordRequest, auth: Auth = Depends(current_user), db: Session = Depends(get_session)):
    user = db.get(UserRow, auth.id)
    if not verify_password(req.old, user.password_hash):
        raise HTTPException(status_code=400, detail="Password lama salah")
    check_password(req.new)
    user.password_hash = hash_password(req.new)
    db.add(user)
    db.commit()
    return {"status": "ok"}


# ---------- Kelola pengguna (admin) ----------

users_router = APIRouter(prefix="/api/users", tags=["users"])


@users_router.get("")
def list_users(_: Auth = Depends(require_admin), db: Session = Depends(get_session)):
    return {"users": [user_public(u) for u in db.exec(select(UserRow).order_by(UserRow.id)).all()]}


class UserCreate(BaseModel):
    username: str
    name: str
    password: str
    role: Literal["admin", "user"] = "user"


@users_router.post("")
def create_user(req: UserCreate, _: Auth = Depends(require_admin), db: Session = Depends(get_session)):
    username = clean_username(req.username)
    if db.exec(select(UserRow).where(UserRow.username == username)).first():
        raise HTTPException(status_code=409, detail=f"Username {username!r} sudah dipakai")
    check_password(req.password)
    user = UserRow(username=username, display_name=clean_name(req.name),
                   password_hash=hash_password(req.password), role=req.role)
    db.add(user)
    db.commit()
    db.refresh(user)
    return user_public(user)


class UserUpdate(BaseModel):
    name: Optional[str] = None
    role: Optional[Literal["admin", "user"]] = None
    active: Optional[bool] = None
    password: Optional[str] = None   # diisi = reset password


@users_router.patch("/{user_id}")
def update_user(user_id: int, req: UserUpdate, auth: Auth = Depends(require_admin), db: Session = Depends(get_session)):
    user = db.get(UserRow, user_id)
    if user is None:
        raise HTTPException(status_code=404, detail="Pengguna tidak ditemukan")

    # jangan sampai tidak ada admin aktif sama sekali
    loses_admin = user.role == "admin" and user.active and (req.role == "user" or req.active is False)
    if loses_admin:
        admins = db.exec(select(func.count()).select_from(UserRow)
                         .where(UserRow.role == "admin", UserRow.active == True)).one()  # noqa: E712
        if admins <= 1:
            raise HTTPException(status_code=400, detail="Harus ada minimal satu admin aktif")

    if req.name is not None:
        user.display_name = clean_name(req.name)
    if req.role is not None:
        user.role = req.role
    if req.active is not None:
        user.active = req.active
    kick = req.active is False or req.password is not None or req.role is not None
    if req.password is not None:
        check_password(req.password)
        user.password_hash = hash_password(req.password)
    db.add(user)
    if kick and user.id != auth.id:
        # dinonaktifkan / password direset / peran berubah → sesi lamanya diakhiri, harus login ulang
        db.exec(delete(SessionRow).where(SessionRow.user_id == user.id))
    db.commit()
    db.refresh(user)
    if kick and user.id != auth.id:
        from_thread(manager.close_where, lambda c: c.user_id == user.id, "account-changed")
    return user_public(user)
