"""
firebase_client.py
Inisialisasi terpusat Firebase Admin SDK (Cloud Firestore + Firebase Authentication)
untuk project WMS 'wms-nosleep'.
"""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Optional

import firebase_admin
from firebase_admin import auth as fb_auth
from firebase_admin import credentials, firestore

BASE_DIR = Path(__file__).resolve().parent
DEFAULT_CRED_FILE = BASE_DIR / "wms-nosleep-firebase-adminsdk-fbsvc-5a316d6a04.json"

FIREBASE_WEB_CONFIG: dict[str, str] = {
    "apiKey": os.getenv("FIREBASE_API_KEY", "AIzaSyANxpytnAJE3H9fRkEx80_sDG7zBEGDaTw"),
    "authDomain": os.getenv("FIREBASE_AUTH_DOMAIN", "wms-nosleep.firebaseapp.com"),
    "projectId": os.getenv("FIREBASE_PROJECT_ID", "wms-nosleep"),
    "storageBucket": os.getenv("FIREBASE_STORAGE_BUCKET", "wms-nosleep.firebasestorage.app"),
    "messagingSenderId": os.getenv("FIREBASE_MESSAGING_SENDER_ID", "25270747305"),
    "appId": os.getenv("FIREBASE_APP_ID", "1:25270747305:web:b027211269403d8aa8a9b8"),
    "measurementId": os.getenv("FIREBASE_MEASUREMENT_ID", "G-8KNESBJ539"),
}

_app: Optional[firebase_admin.App] = None
_db: Optional[firestore.Client] = None


def _resolve_cred_path() -> Path:
    env_path = os.getenv("FIREBASE_CREDENTIALS_PATH") or os.getenv("GOOGLE_APPLICATION_CREDENTIALS")
    if env_path:
        p = Path(env_path)
        if p.exists():
            return p
    if DEFAULT_CRED_FILE.exists():
        return DEFAULT_CRED_FILE
    matches = sorted(BASE_DIR.glob("*firebase-adminsdk*.json"))
    if matches:
        return matches[0]
    raise FileNotFoundError(
        f"Firebase service account JSON tidak ditemukan di {BASE_DIR}. "
        "Pastikan file wms-nosleep-firebase-adminsdk-*.json tersedia."
    )


def _load_credentials() -> credentials.Certificate:
    # Di Vercel: isi JSON service account diambil dari environment variable.
    # Di laptop: tetap memakai file JSON seperti biasa.
    sa_json = os.getenv("FIREBASE_SERVICE_ACCOUNT")
    if sa_json:
        return credentials.Certificate(json.loads(sa_json))
    return credentials.Certificate(str(_resolve_cred_path()))


def get_firebase_app() -> firebase_admin.App:
    global _app
    if _app is not None:
        return _app
    if firebase_admin._apps:
        _app = firebase_admin.get_app()
        return _app
    cred = _load_credentials()
    _app = firebase_admin.initialize_app(cred, {"projectId": FIREBASE_WEB_CONFIG["projectId"]})
    return _app


def get_db() -> firestore.Client:
    global _db
    if _db is not None:
        return _db
    get_firebase_app()
    _db = firestore.client()
    return _db


def verify_id_token(id_token: str) -> dict[str, Any]:
    get_firebase_app()
    return fb_auth.verify_id_token(id_token)


def sign_in_email_password_rest(email: str, password: str) -> dict[str, Any]:
    """
    Fallback login Email/Password server-side via Firebase Identity Toolkit REST API.
    """
    api_key = FIREBASE_WEB_CONFIG["apiKey"]
    url = f"https://identitytoolkit.googleapis.com/v1/accounts:signInWithPassword?key={api_key}"
    body = json.dumps(
        {"email": email, "password": password, "returnSecureToken": True}
    ).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="ignore")
        try:
            err_json = json.loads(raw)
            msg = err_json.get("error", {}).get("message", "INVALID_LOGIN_CREDENTIALS")
        except Exception:
            msg = "INVALID_LOGIN_CREDENTIALS"
        raise ValueError(msg) from exc


def update_auth_password(uid: str, new_password: str) -> None:
    get_firebase_app()
    fb_auth.update_user(uid, password=new_password)


def get_auth_user(uid: str):
    get_firebase_app()
    return fb_auth.get_user(uid)