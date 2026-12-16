"""
buat_akun_admin.py
Skrip satu-kali untuk membuat atau memperbarui akun Leader & Supervisor
secara permanen di Firebase Authentication dan Cloud Firestore (koleksi 'users').

Jalankan di terminal:
    python buat_akun_admin.py
Atau langsung lewat argumen:
    python buat_akun_admin.py --leader-pass PasswordLeader123 --supervisor-pass PasswordSup123
"""
from __future__ import annotations

import argparse
from datetime import datetime

from firebase_admin import auth as fb_auth

import firebase_client

ADMIN_ACCOUNTS = [
    {
        "key": "leader",
        "email": "leader@gmail.com",
        "full_name": "Leader Warehouse",
        "role": "leader",
    },
    {
        "key": "supervisor",
        "email": "supervisor@gmail.com",
        "full_name": "Supervisor Warehouse",
        "role": "supervisor",
    },
]


def _prompt_password(email: str, allow_empty_if_exists: bool) -> str:
    while True:
        hint = " (kosongkan untuk pakai password lama)" if allow_empty_if_exists else " (min. 6 karakter)"
        pw = input(f"Masukkan password untuk {email}{hint}: ").strip()
        if allow_empty_if_exists and pw == "":
            return ""
        if len(pw) < 6:
            print("  [!] Password minimal 6 karakter.")
            continue
        return pw


def main() -> None:
    parser = argparse.ArgumentParser(description="Buat akun Leader & Supervisor di Firebase.")
    parser.add_argument("--leader-pass", default="", help="Password untuk leader@gmail.com")
    parser.add_argument("--supervisor-pass", default="", help="Password untuk supervisor@gmail.com")
    args = parser.parse_args()

    cli_passwords = {
        "leader": (args.leader_pass or "").strip(),
        "supervisor": (args.supervisor_pass or "").strip(),
    }

    firebase_client.get_firebase_app()
    db = firebase_client.get_db()
    users_col = db.collection("users")
    now_iso = datetime.now().strftime("%Y-%m-%dT%H:%M:%S")

    print("=== Pembuatan Akun Admin Permanen (Firebase Auth + Firestore) ===\n")
    for acc in ADMIN_ACCOUNTS:
        email = acc["email"].strip().lower()
        full_name = acc["full_name"]
        role = acc["role"]
        preset_pw = cli_passwords.get(acc["key"], "")

        existing_user = None
        try:
            existing_user = fb_auth.get_user_by_email(email)
        except fb_auth.UserNotFoundError:
            existing_user = None

        if existing_user:
            print(f"[Info] Akun {email} sudah ada di Firebase Auth (UID: {existing_user.uid}).")
            pw = preset_pw if len(preset_pw) >= 6 else _prompt_password(email, allow_empty_if_exists=True)
            update_kwargs = {"display_name": full_name}
            if pw:
                update_kwargs["password"] = pw
            user_record = fb_auth.update_user(existing_user.uid, **update_kwargs)
        else:
            pw = preset_pw if len(preset_pw) >= 6 else _prompt_password(email, allow_empty_if_exists=False)
            user_record = fb_auth.create_user(
                email=email,
                password=pw,
                display_name=full_name,
            )

        uid = user_record.uid
        users_col.document(uid).set(
            {
                "uid": uid,
                "username": uid,
                "email": email,
                "full_name": full_name,
                "role": role,
                "phone": "",
                "avatar": "",
                "two_factor_auth": True,
                "updated_at": now_iso,
            },
            merge=True,
        )
        print(f"[OK] Tersimpan: {email} | Nama: {full_name} | Role: {role} | UID: {uid}\n")

    print("Selesai! Kedua akun siap dipakai login di /login.")


if __name__ == "__main__":
    main()
