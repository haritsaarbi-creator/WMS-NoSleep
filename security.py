from __future__ import annotations

import os
from typing import Any, Optional

from itsdangerous import BadSignature, URLSafeTimedSerializer

SECRET_KEY = os.getenv("SECRET_KEY", "ganti-kunci-ini-sebelum-dipakai-sungguhan")
COOKIE_NAME = "safran_session"
REMEMBER_SECONDS = 2592000  # 30 hari
SESSION_SECONDS = 2592000   # 30 hari (persisten agar operator tidak ter-logout saat shift)

_serializer = URLSafeTimedSerializer(SECRET_KEY, salt="safran-session")

VALID_ROLES = {"leader", "supervisor", "operator"}

MENUS = [
    ("home", "Home"),
    ("material_movement", "Material Movement"),
    ("rack_detail", "Rack Detail"),
    ("rack_barcodes", "Rack Barcodes (224)"),
    ("master", "Master Material Data"),
    ("activity_log", "Activity Log"),
    ("forecasting", "Outbound Forecasting"),
    ("profile", "Profile & Settings"),
]

FULL_ACCESS = "View & Edit"
VIEW_ONLY = "View only"
NO_ACCESS = "No Access"

ROLE_PERMISSIONS: dict[str, dict[str, str]] = {
    "leader": {key: FULL_ACCESS for key, _ in MENUS},
    "supervisor": {key: FULL_ACCESS for key, _ in MENUS},
    "operator": {
        "home": FULL_ACCESS,
        "material_movement": FULL_ACCESS,
        "rack_detail": FULL_ACCESS,
        "rack_barcodes": FULL_ACCESS,
        "master": VIEW_ONLY,
        "activity_log": FULL_ACCESS,
        "forecasting": NO_ACCESS,
        "profile": FULL_ACCESS,
    },
}


def normalize_role(role: Optional[str]) -> str:
    clean = (role or "").strip().lower()
    if clean in VALID_ROLES:
        return clean
    return "operator"


def permissions_for(role: Optional[str]) -> list[tuple[str, str]]:
    norm = normalize_role(role)
    perms = ROLE_PERMISSIONS.get(norm, ROLE_PERMISSIONS["operator"])
    return [(label, perms.get(key, NO_ACCESS)) for key, label in MENUS]


def can_access(role: Optional[str], menu_key: str) -> bool:
    norm = normalize_role(role)
    level = ROLE_PERMISSIONS.get(norm, ROLE_PERMISSIONS["operator"]).get(menu_key, NO_ACCESS)
    return level in (FULL_ACCESS, VIEW_ONLY)


def can_edit(role: Optional[str], menu_key: str) -> bool:
    norm = normalize_role(role)
    return ROLE_PERMISSIONS.get(norm, ROLE_PERMISSIONS["operator"]).get(menu_key) == FULL_ACCESS


def create_token(uid: str, email: str, remember: bool = True, full_name: str = "") -> str:
    return _serializer.dumps(
        {
            "uid": uid,
            "email": (email or "").strip().lower(),
            "name": full_name,
            "r": True,
        }
    )


def read_token(token: str) -> Optional[dict[str, Any]]:
    """Mengembalikan payload session jika token valid dan belum kedaluwarsa (30 hari)."""
    try:
        data = _serializer.loads(token, max_age=REMEMBER_SECONDS)
    except BadSignature:
        return None
    if not isinstance(data, dict) or not data.get("uid"):
        return None
    return data
