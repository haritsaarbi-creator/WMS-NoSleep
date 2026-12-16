"""
bersihkan_data_contoh.py
Skrip utilitas untuk membersihkan total riwayat transaksi Put-Away, Picking,
Activity Log, dan (opsional) profil user lama di Cloud Firestore serta file lokal.
Jalankan: python bersihkan_data_contoh.py
"""
from __future__ import annotations

from pathlib import Path

import firebase_client


def _delete_collection(db, col_name: str, batch_size: int = 400) -> int:
    col_ref = db.collection(col_name)
    deleted = 0
    while True:
        docs = list(col_ref.limit(batch_size).stream())
        if not docs:
            break
        batch = db.batch()
        for doc in docs:
            batch.delete(doc.reference)
        batch.commit()
        deleted += len(docs)
    return deleted


def main() -> None:
    base_dir = Path(__file__).resolve().parent
    local_db = base_dir / "data" / "app.db"
    if local_db.exists():
        local_db.unlink()
        print("Dihapus: data/app.db")

    for folder in (base_dir / "static" / "avatars", base_dir / "static" / "uploads" / "avatars"):
        if folder.exists():
            for f in folder.iterdir():
                if f.is_file() and f.name != ".gitkeep":
                    f.unlink()
                    print(f"Dihapus avatar lokal: {f.name}")

    db = firebase_client.get_db()
    logs_deleted = _delete_collection(db, "activity_logs")
    print(f"Firestore activity_logs dibersihkan: {logs_deleted} dokumen dihapus.")


if __name__ == "__main__":
    main()
