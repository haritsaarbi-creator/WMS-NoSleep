from __future__ import annotations

from pathlib import Path
from typing import Optional

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel

import firebase_client
import profile_store
from security import COOKIE_NAME, SESSION_SECONDS, create_token

router = APIRouter()
templates = Jinja2Templates(directory=str(Path(__file__).resolve().parent.parent / "templates"))


def safe_next(url: str) -> str:
    return url if url.startswith("/") and not url.startswith("//") and not url.startswith("/login") else "/"


class FirebaseSessionPayload(BaseModel):
    id_token: str
    remember_me: bool = True
    next: str = "/"
    full_name: Optional[str] = ""
    is_signup: bool = False


@router.get("/login")
async def login_page(request: Request, next: str = "/"):
    if getattr(request.state, "user", None):
        return RedirectResponse(url=safe_next(next), status_code=303)
    return templates.TemplateResponse(
        request,
        "login.html",
        {
            "next": safe_next(next),
            "error": None,
            "email": "",
            "firebase_config": firebase_client.FIREBASE_WEB_CONFIG,
        },
    )


@router.post("/auth/firebase-session")
async def firebase_session_login(payload: FirebaseSessionPayload):
    try:
        decoded = firebase_client.verify_id_token(payload.id_token)
    except Exception:
        raise HTTPException(status_code=401, detail="Token Firebase tidak valid atau sudah kedaluwarsa.")

    uid = str(decoded.get("uid") or decoded.get("user_id") or "").strip()
    email = str(decoded.get("email") or "").strip().lower()
    token_name = str(decoded.get("name") or "").strip()
    display_name = (payload.full_name or "").strip() or token_name

    if not uid:
        raise HTTPException(status_code=401, detail="UID pengguna Firebase tidak ditemukan.")

    # Bersihkan cache user ini saat login baru agar role terbaru dari Firestore terbaca,
    # dan bila registrasi mandiri (is_signup), paksa role = 'operator'.
    profile_store.clear_profile_cache(uid)
    prof = profile_store.get_profile(
        uid,
        email=email,
        full_name=display_name,
        force_operator=bool(payload.is_signup),
    )

    if display_name and prof.get("full_name") != display_name:
        prof = profile_store.save_profile_info(
            uid=uid,
            full_name=display_name,
            email=email or prof.get("email", ""),
            phone=prof.get("phone", ""),
            two_factor_auth=bool(prof.get("two_factor_auth", True)),
        )

    redirect_url = safe_next(payload.next)
    resp = JSONResponse({"ok": True, "redirect": redirect_url, "user": prof})
    resp.delete_cookie(COOKIE_NAME)
    resp.set_cookie(
        key=COOKIE_NAME,
        value=create_token(uid=uid, email=email, remember=True, full_name=prof.get("full_name", "")),
        max_age=SESSION_SECONDS,
        httponly=True,
        samesite="lax",
    )
    return resp


@router.post("/login")
async def process_login(
    request: Request,
    email: str = Form(...),
    password: str = Form(...),
    remember_me: bool = Form(True),
    next: str = Form("/"),
):
    clean_email = email.strip().lower()
    try:
        auth_res = firebase_client.sign_in_email_password_rest(clean_email, password)
        decoded = firebase_client.verify_id_token(auth_res["idToken"])
    except Exception:
        return templates.TemplateResponse(
            request,
            "login.html",
            {
                "next": safe_next(next),
                "error": "Email atau password salah.",
                "email": clean_email,
                "firebase_config": firebase_client.FIREBASE_WEB_CONFIG,
            },
            status_code=401,
        )

    uid = str(decoded.get("uid") or auth_res.get("localId") or "").strip()
    profile_store.clear_profile_cache(uid)
    prof = profile_store.get_profile(uid, email=clean_email, full_name=str(decoded.get("name") or ""))

    response = RedirectResponse(url=safe_next(next), status_code=303)
    response.delete_cookie(COOKIE_NAME)
    response.set_cookie(
        key=COOKIE_NAME,
        value=create_token(uid=uid, email=clean_email, remember=True, full_name=prof.get("full_name", "")),
        max_age=SESSION_SECONDS,
        httponly=True,
        samesite="lax",
    )
    return response


@router.get("/logout")
async def logout():
    response = RedirectResponse(url="/login", status_code=303)
    response.delete_cookie(COOKIE_NAME)
    return response
