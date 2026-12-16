from __future__ import annotations

import logging
from datetime import date
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

try:
    from google.api_core.exceptions import ResourceExhausted
except Exception:  # pragma: no cover
    class ResourceExhausted(Exception):
        pass

import inventory_store
import profile_store
from routers import (
    activity_log,
    auth,
    forecasting,
    home,
    master_material,
    material_movement,
    profile,
    rack_detail,
)
from security import COOKIE_NAME, read_token

app = FastAPI(title="WMS RACK OPTIMIZER")

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"
if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

PUBLIC_PATHS = {"/login", "/logout", "/health", "/auth/firebase-session"}


@app.on_event("startup")
def startup_sync_firestore() -> None:
    try:
        inventory_store.init_inventory()
        inventory_store.init_master_materials()
    except ResourceExhausted as exc:
        logging.warning(
            "Kuota Firestore penuh saat startup (ResourceExhausted). "
            "Server tetap menyala menggunakan data fallback lokal: %s",
            exc,
        )
        inventory_store._FIRESTORE_QUOTA_EXCEEDED = True
        inventory_store.load_local_fallback()
    except Exception as exc:
        logging.warning(
            "Gagal sinkronisasi awal ke Firestore (%s). Menggunakan data fallback lokal.",
            exc,
        )
        inventory_store.load_local_fallback()


@app.middleware("http")
async def attach_current_user(request: Request, call_next):
    request.state.today = date.today().strftime("%d %b %Y")
    request.state.user = None

    token = request.cookies.get(COOKIE_NAME)
    payload = read_token(token) if token else None

    if payload and payload.get("uid"):
        uid = str(payload["uid"])
        email = str(payload.get("email") or "").strip().lower()
        fallback_name = str(payload.get("name") or "").strip()
        try:
            request.state.user = profile_store.get_profile(uid, email=email, full_name=fallback_name)
        except Exception:
            request.state.user = {
                "uid": uid,
                "username": uid,
                "full_name": fallback_name or email or "Warehouse Operator",
                "role": "operator",
                "email": email,
                "phone": "",
                "avatar": "",
                "two_factor_auth": True,
            }

    path = request.url.path
    is_public = (
        path in PUBLIC_PATHS
        or path.startswith("/static")
        or path.startswith("/auth")
    )

    if not is_public and not request.state.user:
        if path.startswith("/api/"):
            return JSONResponse({"detail": "Authentication required."}, status_code=401)
        return RedirectResponse(url="/login", status_code=302)

    response = await call_next(request)
    return response


@app.get("/health")
async def health_check():
    return {"ok": True, "storage": "cloud-firestore", "auth": "firebase-email-password"}


app.include_router(auth.router)
app.include_router(home.router)
app.include_router(activity_log.router)
app.include_router(material_movement.router)
app.include_router(rack_detail.router)
app.include_router(forecasting.router)
app.include_router(master_material.router)
app.include_router(profile.router)
