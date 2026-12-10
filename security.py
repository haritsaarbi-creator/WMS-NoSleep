from __future__ import annotations

import os
from typing import Any, Optional

from itsdangerous import BadSignature, URLSafeTimedSerializer

SECRET_KEY = os.getenv("SECRET_KEY", "ganti-kunci-ini-sebelum-dipakai-sungguhan")
COOKIE_NAME = "safran_session"
REMEMBER_SECONDS = 30 * 24 * 3600  # 30 hari jika Remember me dicentang
SESSION_SECONDS = 12 * 3600        # 12 jam jika tidak dicentang

_serializer = URLSafeTimedSerializer(SECRET_KEY, salt="safran-session")

MENUS = [
    ("home", "Home"),
    ("activity_log", "Activity Log"),
    ("material_movement", "Material Movement"),
    ("rack_detail", "Rack Detail"),
    ("rack_barcodes", "Rack Barcodes (224)"),
    ("forecasting", "Outbound Forecasting"),
    ("master", "Master Material Data"),
    ("profile", "Profile & Settings"),
]

FULL_ACCESS = "View & Edit"
VIEW_ONLY = "View only"

ROLE_PERMISSIONS = {
    "Section Head": {key: FULL_ACCESS for key, _ in MENUS},
    "Warehouse Manager": {key: FULL_ACCESS for key, _ in MENUS},
}


def permissions_for(role: str):
    perms = ROLE_PERMISSIONS.get(role, {})
    return [(label, perms.get(key, VIEW_ONLY)) for key, label in MENUS]


def can_edit(role: str, menu_key: str) -> bool:
    return ROLE_PERMISSIONS.get(role, {}).get(menu_key) == FULL_ACCESS


def create_token(uid: str, email: str, remember: bool, full_name: str = "") -> str:
    return _serializer.dumps(
        {
            "uid": uid,
            "email": email,
            "name": full_name,
            "r": bool(remember),
        }
    )


def read_token(token: str) -> Optional[dict[str, Any]]:
    """Mengembalikan payload session jika token valid dan belum kedaluwarsa, selain itu None."""
    try:
        data = _serializer.loads(token, max_age=REMEMBER_SECONDS)
    except BadSignature:
        return None
    if not isinstance(data, dict) or not data.get("uid"):
        return None
    return data
