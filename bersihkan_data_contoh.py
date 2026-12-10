# Jalankan SEKALI saja: python bersihkan_data_contoh.py
# Menghapus log contoh lama dan tabel rack_capacities yang tidak dipakai lagi.
# Data profil user TIDAK disentuh.
import sqlite3
from pathlib import Path

db = Path(__file__).resolve().parent / "data" / "app.db"
c = sqlite3.connect(db)
c.execute("DROP TABLE IF EXISTS rack_capacities")
c.execute("DELETE FROM activity_logs")
c.commit()
c.close()
print("Selesai. Data contoh sudah dibersihkan.")
