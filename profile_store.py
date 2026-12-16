"""
profile_store.py
Menyimpan dan membaca profil pengguna permanen di Cloud Firestore (koleksi 'users')
dengan normalisasi email, auto-sync role default 'operator', in-memory cache,
dan fallback lokal saat kuota Firestore penuh.
"""
from __future__ import annotations

import logging
import threading
from datetime import datetime
from pathlib import Path
from typing import Any

try:
    from google.api_core.exceptions import ResourceExhausted
except Exception:  # pragma: no cover
    class ResourceExhausted(Exception):
        pass

import firebase_client
import security

logger = logging.getLogger("wms.profile")

BASE_DIR = Path(__file__).resolve().parent
AVATAR_DIR = BASE_DIR / "static" / "uploads" / "avatars"
try:
    AVATAR_DIR.mkdir(parents=True, exist_ok=True)
except OSError:
    pass

_PROFILE_LOCK = threading.RLock()
_PROFILE_CACHE: dict[str, dict[str, Any]] = {}

ADMIN_EMAIL_PRESETS: dict[str, dict[str, str]] = {
    "leader@gmail.com": {"full_name": "Leader Warehouse", "role": "leader"},
    "supervisor@gmail.com": {"full_name": "Supervisor Warehouse", "role": "supervisor"},
}


def _normalize_email(email: str) -> str:
    return (email or "").strip().lower()


def _default_profile(uid: str, email: str = "", full_name: str = "", role: str = "operator") -> dict[str, Any]:
    clean_email = _normalize_email(email)
    derived_name = (full_name or "").strip()
    if not derived_name:
        if clean_email and "@" in clean_email:
            derived_name = clean_email.split("@", 1)[0].replace(".", " ").replace("_", " ").title()
        else:
            derived_name = "Warehouse Operator"
    return {
        "uid": uid,
        "username": uid,
        "full_name": derived_name,
        "role": security.normalize_role(role),
        "email": clean_email,
        "phone": "",
        "avatar": "",
        "two_factor_auth": True,
    }


def _find_precreated_by_email(db, clean_email: str) -> dict[str, Any] | None:
    """
    Jika admin membuat dokumen leader/supervisor di Firestore memakai ID email
    atau ID acak sebelum login pertama kali, sinkronkan datanya ke users/{uid}.
    """
    if not clean_email:
        return None
    col = db.collection("users")
    by_id = col.document(clean_email).get()
    if by_id.exists:
        return by_id.to_dict() or {}
    matches = list(col.where("email", "==", clean_email).limit(1).stream())
    if matches:
        return matches[0].to_dict() or {}
    return None


def get_profile(
    uid: str,
    email: str = "",
    full_name: str = "",
    *,
    force_operator: bool = False,
) -> dict[str, Any]:
    clean_email = _normalize_email(email)
    if not uid:
        return _default_profile("guest", clean_email, full_name, role="operator")

    if not force_operator:
        with _PROFILE_LOCK:
            cached = _PROFILE_CACHE.get(uid)
            if cached is not None:
                return dict(cached)

    try:
        db = firebase_client.get_db()
        ref = db.collection("users").document(uid)
        snap = ref.get()
        if snap.exists:
            data = snap.to_dict() or {}
            doc_email = _normalize_email(data.get("email") or clean_email)
            role_val = "operator" if force_operator else security.normalize_role(data.get("role"))
            base = _default_profile(uid, doc_email, full_name, role=role_val)
            prof = {
                "uid": uid,
                "username": uid,
                "full_name": data.get("full_name") or base["full_name"],
                "role": role_val,
                "email": doc_email,
                "phone": data.get("phone") or "",
                "avatar": data.get("avatar") or "",
                "two_factor_auth": bool(data.get("two_factor_auth", True)),
            }
            if force_operator and data.get("role") != "operator":
                ref.set({"role": "operator", "email": doc_email}, merge=True)
        else:
            precreated = None if force_operator else _find_precreated_by_email(db, clean_email)
            preset = None if force_operator else ADMIN_EMAIL_PRESETS.get(clean_email)
            if precreated:
                adopted_role = security.normalize_role(precreated.get("role"))
                adopted_name = (full_name or "").strip() or str(precreated.get("full_name") or "")
                prof = _default_profile(uid, clean_email, adopted_name, role=adopted_role)
                prof["phone"] = str(precreated.get("phone") or "")
                prof["avatar"] = str(precreated.get("avatar") or "")
                prof["two_factor_auth"] = bool(precreated.get("two_factor_auth", True))
            elif preset:
                prof = _default_profile(
                    uid,
                    clean_email,
                    (full_name or "").strip() or preset["full_name"],
                    role=preset["role"],
                )
            else:
                prof = _default_profile(uid, clean_email, full_name, role="operator")

            prof["updated_at"] = datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
            ref.set(prof)
    except ResourceExhausted as exc:
        logger.warning("Firestore quota exhausted while loading profile for %s: %s", uid, exc)
        prof = _default_profile(uid, clean_email, full_name, role="operator")
    except Exception as exc:
        logger.warning("Fallback profile for %s due to error: %s", uid, exc)
        prof = _default_profile(uid, clean_email, full_name, role="operator")

    with _PROFILE_LOCK:
        _PROFILE_CACHE[uid] = dict(prof)
    return dict(prof)


def save_profile_info(
    uid: str,
    full_name: str,
    email: str,
    phone: str,
    two_factor_auth: bool,
) -> dict[str, Any]:
    """Menyimpan perubahan profil ke Firestore tanpa pernah mengubah role user."""
    clean_email = _normalize_email(email)
    current = get_profile(uid, email=clean_email, full_name=full_name)
    locked_role = security.normalize_role(current.get("role"))

    updated = {
        "uid": uid,
        "username": uid,
        "full_name": full_name.strip(),
        "role": locked_role,
        "email": clean_email or _normalize_email(current.get("email", "")),
        "phone": phone.strip(),
        "avatar": current.get("avatar", ""),
        "two_factor_auth": bool(two_factor_auth),
        "updated_at": datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
    }
    try:
        db = firebase_client.get_db()
        db.collection("users").document(uid).set(updated, merge=True)
    except ResourceExhausted as exc:
        logger.warning("Firestore quota exhausted while saving profile for %s: %s", uid, exc)

    with _PROFILE_LOCK:
        _PROFILE_CACHE[uid] = dict(updated)
    return dict(updated)


def set_avatar_url(uid: str, avatar_url: str) -> dict[str, Any]:
    current = get_profile(uid)
    current["avatar"] = avatar_url
    try:
        db = firebase_client.get_db()
        db.collection("users").document(uid).set(
            {
                "uid": uid,
                "avatar": avatar_url,
                "updated_at": datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
            },
            merge=True,
        )
    except ResourceExhausted as exc:
        logger.warning("Firestore quota exhausted while updating avatar for %s: %s", uid, exc)

    with _PROFILE_LOCK:
        _PROFILE_CACHE[uid] = dict(current)
    return dict(current)


def remove_avatar_files(uid: str) -> None:
    safe_uid = "".join(ch for ch in uid if ch.isalnum() or ch in ("-", "_")) or "user"
    for old_file in AVATAR_DIR.glob(f"avatar_{safe_uid}.*"):
        old_file.unlink(missing_ok=True)


def clear_profile_cache(uid: str | None = None) -> None:
    with _PROFILE_LOCK:
        if uid:
            _PROFILE_CACHE.pop(uid, None)
        else:
            _PROFILE_CACHE.clear()
