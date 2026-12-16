from __future__ import annotations

from pathlib import Path
from typing import Any, Optional

from fastapi import APIRouter, File, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel

import firebase_client
import profile_store
import security

router = APIRouter()

BASE_DIR = Path(__file__).resolve().parent.parent
templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))
AVATAR_DIR = BASE_DIR / "static" / "uploads" / "avatars"
try:
    AVATAR_DIR.mkdir(parents=True, exist_ok=True)
except OSError:
    pass


class ProfileUpdateRequest(BaseModel):
    full_name: str
    role: Optional[str] = None
    email: str = ""
    phone: str = ""
    new_password: Optional[str] = ""
    two_factor_auth: bool = True


def render_html(template_name: str, request: Request, context: dict[str, Any]):
    full_context = {"request": request, **context}
    try:
        return templates.TemplateResponse(request, template_name, context=context)
    except TypeError:
        return templates.TemplateResponse(template_name, full_context)


def _current_uid_and_email(request: Request) -> tuple[str, str]:
    user = getattr(request.state, "user", None) or {}
    uid = str(user.get("uid") or "").strip()
    if not uid:
        raise HTTPException(status_code=401, detail="Authentication required.")
    email = str(user.get("email") or "").strip().lower()
    return uid, email


@router.get("/profile", response_class=HTMLResponse)
async def profile_page(request: Request):
    uid, email = _current_uid_and_email(request)
    prof = profile_store.get_profile(uid, email=email)
    request.state.user = dict(prof)
    return render_html(
        "profile.html",
        request,
        {
            "user": dict(prof),
            "profile": dict(prof),
            "permissions": security.permissions_for(prof.get("role")),
            "active_page": "profile",
        },
    )


@router.get("/api/profile")
async def get_profile(request: Request):
    uid, email = _current_uid_and_email(request)
    prof = profile_store.get_profile(uid, email=email)
    request.state.user = dict(prof)
    return {"profile": dict(prof)}


@router.post("/api/profile")
async def update_profile(request: Request, payload: ProfileUpdateRequest):
    uid, current_email = _current_uid_and_email(request)
    current_prof = profile_store.get_profile(uid, email=current_email)
    locked_role = security.normalize_role(current_prof.get("role"))

    if payload.role is not None and payload.role.strip():
        if security.normalize_role(payload.role) != locked_role or payload.role.strip().lower() not in security.VALID_ROLES:
            raise HTTPException(
                status_code=403,
                detail="Perubahan Role / Job Title tidak diizinkan. Hubungi admin Firestore.",
            )

    clean_name = payload.full_name.strip()
    clean_email = (payload.email or "").strip().lower() or current_email
    clean_phone = payload.phone.strip()

    if not clean_name:
        raise HTTPException(status_code=400, detail="Full Name is required.")

    new_pw = (payload.new_password or "").strip()
    if new_pw:
        if len(new_pw) < 6:
            raise HTTPException(status_code=400, detail="New password must be at least 6 characters.")
        try:
            firebase_client.update_auth_password(uid, new_pw)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"Failed to update Firebase Auth password: {exc}")

    prof = profile_store.save_profile_info(
        uid=uid,
        full_name=clean_name,
        email=clean_email,
        phone=clean_phone,
        two_factor_auth=bool(payload.two_factor_auth),
    )
    request.state.user = dict(prof)
    return {
        "ok": True,
        "message": "Profile changes saved to Firestore.",
        "profile": dict(prof),
    }


@router.post("/api/profile/avatar")
async def upload_profile_avatar(request: Request, file: UploadFile = File(...)):
    uid, _ = _current_uid_and_email(request)
    content_type = (file.content_type or "").lower()
    allowed_types = {
        "image/jpeg": ".jpg",
        "image/png": ".png",
        "image/webp": ".webp",
    }
    ext = allowed_types.get(content_type)
    if not ext:
        raise HTTPException(status_code=400, detail="Please upload a valid image file (JPG, PNG, or WEBP).")

    raw_bytes = await file.read()
    if not raw_bytes:
        raise HTTPException(status_code=400, detail="Uploaded image file is empty.")
    if len(raw_bytes) > 2 * 1024 * 1024:
        raise HTTPException(status_code=400, detail="Image size must not exceed 2 MB.")

    safe_uid = "".join(ch for ch in uid if ch.isalnum() or ch in ("-", "_")) or "user"
    avatar_filename = f"avatar_{safe_uid}{ext}"
    profile_store.remove_avatar_files(uid)

    target_path = AVATAR_DIR / avatar_filename
    target_path.write_bytes(raw_bytes)

    prof = profile_store.set_avatar_url(uid, f"/static/uploads/avatars/{avatar_filename}")
    request.state.user = dict(prof)

    return {
        "ok": True,
        "message": "Profile photo updated.",
        "profile": dict(prof),
    }


@router.delete("/api/profile/avatar")
async def remove_profile_avatar(request: Request):
    uid, _ = _current_uid_and_email(request)
    profile_store.remove_avatar_files(uid)
    prof = profile_store.set_avatar_url(uid, "")
    request.state.user = dict(prof)

    return {
        "ok": True,
        "message": "Profile photo removed.",
        "profile": dict(prof),
    }
