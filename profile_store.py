"""
profile_store.py
Menyimpan dan membaca profil pengguna di Cloud Firestore (koleksi 'users').
"""
from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any, Optional

import firebase_client

BASE_DIR = Path(__file__).resolve().parent
AVATAR_DIR = BASE_DIR / "static" / "uploads" / "avatars"
try:
    AVATAR_DIR.mkdir(parents=True, exist_ok=True)
except OSError:
    pass

def _default_profile(uid: str, email: str = "", full_name: str = "") -> dict[str, Any]:
    derived_name = (full_name or "").strip()
    if not derived_name:
        if email and "@" in email:
            derived_name = email.split("@", 1)[0].replace(".", " ").replace("_", " ").title()
        else:
            derived_name = "Warehouse User"
    return {
        "uid": uid,
        "username": uid,
        "full_name": derived_name,
        "role": "Section Head",
        "email": email,
        "phone": "+62 812-0000-0000",
        "avatar": "",
        "two_factor_auth": True,
    }


def get_profile(uid: str, email: str = "", full_name: str = "") -> dict[str, Any]:
    if not uid:
        return _default_profile("guest", email, full_name)

    db = firebase_client.get_db()
    ref = db.collection("users").document(uid)
    snap = ref.get()
    if snap.exists:
        data = snap.to_dict() or {}
        base = _default_profile(uid, email or data.get("email", ""), full_name)
        return {
            "uid": uid,
            "username": uid,
            "full_name": data.get("full_name") or base["full_name"],
            "role": data.get("role") or base["role"],
            "email": data.get("email") or email or base["email"],
            "phone": data.get("phone") if data.get("phone") is not None else base["phone"],
            "avatar": data.get("avatar") or "",
            "two_factor_auth": bool(data.get("two_factor_auth", True)),
        }

    # Auto-simpan profil awal ke Firestore saat user login pertama kali via Firebase Auth
    initial = _default_profile(uid, email, full_name)
    initial["updated_at"] = datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
    ref.set(initial)
    return initial


def save_profile_info(
    uid: str,
    full_name: str,
    role: str,
    email: str,
    phone: str,
    two_factor_auth: bool,
) -> dict[str, Any]:
    db = firebase_client.get_db()
    ref = db.collection("users").document(uid)
    current = get_profile(uid, email=email, full_name=full_name)

    updated = {
        "uid": uid,
        "username": uid,
        "full_name": full_name,
        "role": role,
        "email": email or current.get("email", ""),
        "phone": phone,
        "avatar": current.get("avatar", ""),
        "two_factor_auth": bool(two_factor_auth),
        "updated_at": datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
    }
    ref.set(updated, merge=True)
    return updated


def set_avatar_url(uid: str, avatar_url: str) -> dict[str, Any]:
    db = firebase_client.get_db()
    ref = db.collection("users").document(uid)
    current = get_profile(uid)
    ref.set(
        {
            "uid": uid,
            "avatar": avatar_url,
            "updated_at": datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
        },
        merge=True,
    )
    current["avatar"] = avatar_url
    return current


def remove_avatar_files(uid: str) -> None:
    safe_uid = "".join(ch for ch in uid if ch.isalnum() or ch in ("-", "_")) or "user"
    for old_file in AVATAR_DIR.glob(f"avatar_{safe_uid}.*"):
        old_file.unlink(missing_ok=True)
