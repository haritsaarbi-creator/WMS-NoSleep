"""
inventory_store.py
Satu-satunya tempat yang boleh mengubah dan membaca stok rak, activity logs,
dan master material melalui Cloud Firestore (Full Firebase).

Aturan Gudang & Algoritma Penempatan:
- 4 Rak (A, B, C, D), masing-masing 8 Bay (B01-B08) x 7 Level (L01-L07) = 56 slot/rak (total 224 slot).
- Kode slot tetap: RA-B01-L01 .. RD-B08-L07.
- 1 Rak = 1 Komponen Pesawat:
    Rack A -> Aileron
    Rack B -> Spoiler
    Rack C -> Elevator
    Rack D -> Yaw Damper
- Kapasitas beban per level = 2.400 kg (8 bay x 300 kg/slot).
- Penempatan material berjenjang berdasarkan berat satuan:
    Material paling berat ditempatkan di level bawah (L01), paling ringan di level atas (L07).
    Konsolidasi SKU sejenis diprioritaskan, lalu penempatan bay mengikuti kelas Fast/Medium/Slow.
"""
from __future__ import annotations

import copy
import logging
import threading
from datetime import datetime, timedelta
from typing import Any, Optional

from google.cloud import firestore

try:
    from google.api_core.exceptions import ResourceExhausted
except Exception:  # pragma: no cover
    class ResourceExhausted(Exception):
        pass

import firebase_client

logger = logging.getLogger("wms.inventory")

SCHEMA_VERSION = "v4_dense_3color_24mat"

OP_LABEL = {"PUTAWAY": "Putting Away", "PICKING": "Picking"}

RACKS = {"Rack A": "RA", "Rack B": "RB", "Rack C": "RC", "Rack D": "RD"}
BAYS_PER_RACK = 8
LEVELS_PER_RACK = 7
LEVEL_MAX_KG = 2400.0
DEFAULT_SLOT_MAX_KG = LEVEL_MAX_KG / BAYS_PER_RACK  # 300.0 kg per slot (8 slot x 300 = 2400 kg/level)
SCANNER_MODEL = "EZCODE 1D Cable"
BARCODE_SYMBOLOGY = "Code 128 (1D)"

COMPONENT_TO_RACK: dict[str, str] = {
    "Aileron": "Rack A",
    "Spoiler": "Rack B",
    "Elevator": "Rack C",
    "Yaw Damper": "Rack D",
}

RACK_TO_COMPONENT: dict[str, str] = {v: k for k, v in COMPONENT_TO_RACK.items()}

REF_DENSITAS: dict[str, float] = {
    "AA 2024-T3": 2.78,
    "AA 7075-T6": 2.81,
    "AA 6061-T6": 2.70,
    "Ti-6Al-4V (Grade 5)": 4.43,
    "AISI 4340": 7.85,
    "CFRP carbon/epoxy (quasi-isotropic)": 1.55,
    "GFRP E-glass/epoxy": 1.85,
    "Glass-epoxy (FR-4)": 1.85,
    "Nomex honeycomb HRH-10-3.2-48": 0.048,
}

_INVENTORY_INITIALIZED = False
_MASTER_INITIALIZED = False
_FIRESTORE_QUOTA_EXCEEDED = False
_CACHE_LOCK = threading.RLock()

_SLOTS_CACHE: Optional[dict[str, dict[str, Any]]] = None
_MASTER_CACHE: Optional[dict[str, dict[str, Any]]] = None
_LOGS_CACHE: Optional[list[dict[str, Any]]] = None

# 24 Material dari Database_Material_Part_Pesawat_SSIS.xlsx
DEFAULT_MASTER_MATERIALS: list[dict[str, Any]] = [
    {
        "id": "ALR-01", "code": "ALR-01", "name": "Skin panel aileron",
        "aircraft_component": "Aileron", "assigned_rack": "Rack A",
        "kategori_material": "Aluminium paduan", "spesifikasi_material": "AA 2024-T3",
        "bentuk_stok": "Lembaran (sheet)", "panjang_mm": 1200.0, "lebar_mm": 600.0, "tebal_mm": 1.6,
        "length_cm": 120.0, "width_cm": 60.0, "height_cm": 0.16,
        "volume_cm3": 1152.0, "densitas_g_cm3": 2.78, "weight_kg": 3.203,
        "moving_class": "Fast", "fungsi_komponen": "Kulit luar aileron",
    },
    {
        "id": "ALR-02", "code": "ALR-02", "name": "Spar aileron (blank)",
        "aircraft_component": "Aileron", "assigned_rack": "Rack A",
        "kategori_material": "Aluminium paduan", "spesifikasi_material": "AA 7075-T6",
        "bentuk_stok": "Pelat (plate)", "panjang_mm": 1000.0, "lebar_mm": 200.0, "tebal_mm": 4.0,
        "length_cm": 100.0, "width_cm": 20.0, "height_cm": 0.4,
        "volume_cm3": 800.0, "densitas_g_cm3": 2.81, "weight_kg": 2.248,
        "moving_class": "Medium", "fungsi_komponen": "Batang penumpu utama aileron",
    },
    {
        "id": "ALR-03", "code": "ALR-03", "name": "Rib aileron (blank)",
        "aircraft_component": "Aileron", "assigned_rack": "Rack A",
        "kategori_material": "Aluminium paduan", "spesifikasi_material": "AA 2024-T3",
        "bentuk_stok": "Lembaran (sheet)", "panjang_mm": 500.0, "lebar_mm": 300.0, "tebal_mm": 1.2,
        "length_cm": 50.0, "width_cm": 30.0, "height_cm": 0.12,
        "volume_cm3": 180.0, "densitas_g_cm3": 2.78, "weight_kg": 0.500,
        "moving_class": "Medium", "fungsi_komponen": "Penjaga bentuk airfoil dan penerus beban ke spar",
    },
    {
        "id": "ALR-04", "code": "ALR-04", "name": "Honeycomb core trailing edge",
        "aircraft_component": "Aileron", "assigned_rack": "Rack A",
        "kategori_material": "Honeycomb core", "spesifikasi_material": "Nomex honeycomb HRH-10-3.2-48",
        "bentuk_stok": "Blok/panel honeycomb", "panjang_mm": 1000.0, "lebar_mm": 500.0, "tebal_mm": 25.0,
        "length_cm": 100.0, "width_cm": 50.0, "height_cm": 2.5,
        "volume_cm3": 12500.0, "densitas_g_cm3": 0.048, "weight_kg": 0.600,
        "moving_class": "Slow", "fungsi_komponen": "Inti sandwich pada trailing edge",
    },
    {
        "id": "ALR-05", "code": "ALR-05", "name": "Laminasi trailing edge",
        "aircraft_component": "Aileron", "assigned_rack": "Rack A",
        "kategori_material": "Komposit", "spesifikasi_material": "CFRP carbon/epoxy (quasi-isotropic)",
        "bentuk_stok": "Laminasi/panel", "panjang_mm": 1000.0, "lebar_mm": 300.0, "tebal_mm": 2.0,
        "length_cm": 100.0, "width_cm": 30.0, "height_cm": 0.2,
        "volume_cm3": 600.0, "densitas_g_cm3": 1.55, "weight_kg": 0.930,
        "moving_class": "Medium", "fungsi_komponen": "Penutup trailing edge",
    },
    {
        "id": "ALR-06", "code": "ALR-06", "name": "Bracket engsel aileron (blank)",
        "aircraft_component": "Aileron", "assigned_rack": "Rack A",
        "kategori_material": "Paduan titanium", "spesifikasi_material": "Ti-6Al-4V (Grade 5)",
        "bentuk_stok": "Blok (block)", "panjang_mm": 150.0, "lebar_mm": 100.0, "tebal_mm": 30.0,
        "length_cm": 15.0, "width_cm": 10.0, "height_cm": 3.0,
        "volume_cm3": 450.0, "densitas_g_cm3": 4.43, "weight_kg": 1.994,
        "moving_class": "Slow", "fungsi_komponen": "Bracket/fitting engsel ke sayap",
    },
    {
        "id": "SPL-01", "code": "SPL-01", "name": "Cover atas spoiler",
        "aircraft_component": "Spoiler", "assigned_rack": "Rack B",
        "kategori_material": "Komposit", "spesifikasi_material": "CFRP carbon/epoxy (quasi-isotropic)",
        "bentuk_stok": "Laminasi/panel", "panjang_mm": 900.0, "lebar_mm": 500.0, "tebal_mm": 1.2,
        "length_cm": 90.0, "width_cm": 50.0, "height_cm": 0.12,
        "volume_cm3": 540.0, "densitas_g_cm3": 1.55, "weight_kg": 0.837,
        "moving_class": "Fast", "fungsi_komponen": "Kulit atas sandwich spoiler",
    },
    {
        "id": "SPL-02", "code": "SPL-02", "name": "Cover bawah spoiler",
        "aircraft_component": "Spoiler", "assigned_rack": "Rack B",
        "kategori_material": "Komposit", "spesifikasi_material": "CFRP carbon/epoxy (quasi-isotropic)",
        "bentuk_stok": "Laminasi/panel", "panjang_mm": 900.0, "lebar_mm": 500.0, "tebal_mm": 1.0,
        "length_cm": 90.0, "width_cm": 50.0, "height_cm": 0.1,
        "volume_cm3": 450.0, "densitas_g_cm3": 1.55, "weight_kg": 0.698,
        "moving_class": "Fast", "fungsi_komponen": "Kulit bawah sandwich spoiler",
    },
    {
        "id": "SPL-03", "code": "SPL-03", "name": "Honeycomb core spoiler",
        "aircraft_component": "Spoiler", "assigned_rack": "Rack B",
        "kategori_material": "Honeycomb core", "spesifikasi_material": "Nomex honeycomb HRH-10-3.2-48",
        "bentuk_stok": "Blok/panel honeycomb", "panjang_mm": 900.0, "lebar_mm": 500.0, "tebal_mm": 20.0,
        "length_cm": 90.0, "width_cm": 50.0, "height_cm": 2.0,
        "volume_cm3": 9000.0, "densitas_g_cm3": 0.048, "weight_kg": 0.432,
        "moving_class": "Medium", "fungsi_komponen": "Inti sandwich spoiler",
    },
    {
        "id": "SPL-04", "code": "SPL-04", "name": "Front spar spoiler",
        "aircraft_component": "Spoiler", "assigned_rack": "Rack B",
        "kategori_material": "Komposit", "spesifikasi_material": "CFRP carbon/epoxy (quasi-isotropic)",
        "bentuk_stok": "Laminasi/panel", "panjang_mm": 900.0, "lebar_mm": 80.0, "tebal_mm": 4.0,
        "length_cm": 90.0, "width_cm": 8.0, "height_cm": 0.4,
        "volume_cm3": 288.0, "densitas_g_cm3": 1.55, "weight_kg": 0.446,
        "moving_class": "Medium", "fungsi_komponen": "Spar depan untuk geser ke fitting",
    },
    {
        "id": "SPL-05", "code": "SPL-05", "name": "Fitting engsel spoiler (blank)",
        "aircraft_component": "Spoiler", "assigned_rack": "Rack B",
        "kategori_material": "Aluminium paduan", "spesifikasi_material": "AA 7075-T6",
        "bentuk_stok": "Blok (block)", "panjang_mm": 120.0, "lebar_mm": 80.0, "tebal_mm": 25.0,
        "length_cm": 12.0, "width_cm": 8.0, "height_cm": 2.5,
        "volume_cm3": 240.0, "densitas_g_cm3": 2.81, "weight_kg": 0.674,
        "moving_class": "Slow", "fungsi_komponen": "Fitting engsel ke sayap",
    },
    {
        "id": "SPL-06", "code": "SPL-06", "name": "Fitting aktuator spoiler (blank)",
        "aircraft_component": "Spoiler", "assigned_rack": "Rack B",
        "kategori_material": "Baja paduan", "spesifikasi_material": "AISI 4340",
        "bentuk_stok": "Blok (block)", "panjang_mm": 100.0, "lebar_mm": 80.0, "tebal_mm": 20.0,
        "length_cm": 10.0, "width_cm": 8.0, "height_cm": 2.0,
        "volume_cm3": 160.0, "densitas_g_cm3": 7.85, "weight_kg": 1.256,
        "moving_class": "Slow", "fungsi_komponen": "Fitting penghubung ke aktuator hidrolik",
    },
    {
        "id": "ELV-01", "code": "ELV-01", "name": "Skin panel elevator",
        "aircraft_component": "Elevator", "assigned_rack": "Rack C",
        "kategori_material": "Komposit", "spesifikasi_material": "CFRP carbon/epoxy (quasi-isotropic)",
        "bentuk_stok": "Laminasi/panel", "panjang_mm": 1200.0, "lebar_mm": 600.0, "tebal_mm": 1.5,
        "length_cm": 120.0, "width_cm": 60.0, "height_cm": 0.15,
        "volume_cm3": 1080.0, "densitas_g_cm3": 1.55, "weight_kg": 1.674,
        "moving_class": "Fast", "fungsi_komponen": "Kulit luar elevator",
    },
    {
        "id": "ELV-02", "code": "ELV-02", "name": "Front spar elevator (blank)",
        "aircraft_component": "Elevator", "assigned_rack": "Rack C",
        "kategori_material": "Aluminium paduan", "spesifikasi_material": "AA 7075-T6",
        "bentuk_stok": "Pelat (plate)", "panjang_mm": 1400.0, "lebar_mm": 150.0, "tebal_mm": 6.0,
        "length_cm": 140.0, "width_cm": 15.0, "height_cm": 0.6,
        "volume_cm3": 1260.0, "densitas_g_cm3": 2.81, "weight_kg": 3.541,
        "moving_class": "Medium", "fungsi_komponen": "Spar depan dekat leading edge",
    },
    {
        "id": "ELV-03", "code": "ELV-03", "name": "Rear spar elevator (blank)",
        "aircraft_component": "Elevator", "assigned_rack": "Rack C",
        "kategori_material": "Aluminium paduan", "spesifikasi_material": "AA 2024-T3",
        "bentuk_stok": "Pelat (plate)", "panjang_mm": 1400.0, "lebar_mm": 100.0, "tebal_mm": 3.0,
        "length_cm": 140.0, "width_cm": 10.0, "height_cm": 0.3,
        "volume_cm3": 420.0, "densitas_g_cm3": 2.78, "weight_kg": 1.168,
        "moving_class": "Medium", "fungsi_komponen": "Spar belakang dekat trailing edge",
    },
    {
        "id": "ELV-04", "code": "ELV-04", "name": "Rib elevator (blank)",
        "aircraft_component": "Elevator", "assigned_rack": "Rack C",
        "kategori_material": "Aluminium paduan", "spesifikasi_material": "AA 7075-T6",
        "bentuk_stok": "Lembaran (sheet)", "panjang_mm": 450.0, "lebar_mm": 250.0, "tebal_mm": 2.0,
        "length_cm": 45.0, "width_cm": 25.0, "height_cm": 0.2,
        "volume_cm3": 225.0, "densitas_g_cm3": 2.81, "weight_kg": 0.632,
        "moving_class": "Medium", "fungsi_komponen": "Rib terhubung ke fitting engsel/aktuator",
    },
    {
        "id": "ELV-05", "code": "ELV-05", "name": "Fitting engsel elevator (blank)",
        "aircraft_component": "Elevator", "assigned_rack": "Rack C",
        "kategori_material": "Paduan titanium", "spesifikasi_material": "Ti-6Al-4V (Grade 5)",
        "bentuk_stok": "Blok (block)", "panjang_mm": 140.0, "lebar_mm": 90.0, "tebal_mm": 30.0,
        "length_cm": 14.0, "width_cm": 9.0, "height_cm": 3.0,
        "volume_cm3": 378.0, "densitas_g_cm3": 4.43, "weight_kg": 1.675,
        "moving_class": "Slow", "fungsi_komponen": "Sambungan pivot ke horizontal stabilizer",
    },
    {
        "id": "ELV-06", "code": "ELV-06", "name": "Fitting aktuator elevator (blank)",
        "aircraft_component": "Elevator", "assigned_rack": "Rack C",
        "kategori_material": "Baja paduan", "spesifikasi_material": "AISI 4340",
        "bentuk_stok": "Blok (block)", "panjang_mm": 120.0, "lebar_mm": 80.0, "tebal_mm": 25.0,
        "length_cm": 12.0, "width_cm": 8.0, "height_cm": 2.5,
        "volume_cm3": 240.0, "densitas_g_cm3": 7.85, "weight_kg": 1.884,
        "moving_class": "Slow", "fungsi_komponen": "Penghubung aktuator hidrolik",
    },
    {
        "id": "YDM-01", "code": "YDM-01", "name": "Housing coupler (blank)",
        "aircraft_component": "Yaw Damper", "assigned_rack": "Rack D",
        "kategori_material": "Aluminium paduan", "spesifikasi_material": "AA 6061-T6",
        "bentuk_stok": "Pelat tebal (plate)", "panjang_mm": 200.0, "lebar_mm": 120.0, "tebal_mm": 50.0,
        "length_cm": 20.0, "width_cm": 12.0, "height_cm": 5.0,
        "volume_cm3": 1200.0, "densitas_g_cm3": 2.70, "weight_kg": 3.240,
        "moving_class": "Slow", "fungsi_komponen": "Rumah/enclosure unit coupler",
    },
    {
        "id": "YDM-02", "code": "YDM-02", "name": "Batang aktuator (blank)",
        "aircraft_component": "Yaw Damper", "assigned_rack": "Rack D",
        "kategori_material": "Baja paduan", "spesifikasi_material": "AISI 4340",
        "bentuk_stok": "Batang persegi (bar)", "panjang_mm": 200.0, "lebar_mm": 30.0, "tebal_mm": 30.0,
        "length_cm": 20.0, "width_cm": 3.0, "height_cm": 3.0,
        "volume_cm3": 180.0, "densitas_g_cm3": 7.85, "weight_kg": 1.413,
        "moving_class": "Slow", "fungsi_komponen": "Piston rod aktuator yaw damper",
    },
    {
        "id": "YDM-03", "code": "YDM-03", "name": "Bracket pemasangan (blank)",
        "aircraft_component": "Yaw Damper", "assigned_rack": "Rack D",
        "kategori_material": "Paduan titanium", "spesifikasi_material": "Ti-6Al-4V (Grade 5)",
        "bentuk_stok": "Pelat (plate)", "panjang_mm": 120.0, "lebar_mm": 80.0, "tebal_mm": 10.0,
        "length_cm": 12.0, "width_cm": 8.0, "height_cm": 1.0,
        "volume_cm3": 96.0, "densitas_g_cm3": 4.43, "weight_kg": 0.425,
        "moving_class": "Slow", "fungsi_komponen": "Bracket pemasangan unit ke struktur",
    },
    {
        "id": "YDM-04", "code": "YDM-04", "name": "Substrat PCB coupler",
        "aircraft_component": "Yaw Damper", "assigned_rack": "Rack D",
        "kategori_material": "Komposit / elektronik", "spesifikasi_material": "Glass-epoxy (FR-4)",
        "bentuk_stok": "Papan (board)", "panjang_mm": 160.0, "lebar_mm": 100.0, "tebal_mm": 1.6,
        "length_cm": 16.0, "width_cm": 10.0, "height_cm": 0.16,
        "volume_cm3": 25.6, "densitas_g_cm3": 1.85, "weight_kg": 0.047,
        "moving_class": "Medium", "fungsi_komponen": "Papan rangkaian pengolah sinyal rate gyro",
    },
    {
        "id": "YDM-05", "code": "YDM-05", "name": "Penutup EMI shield",
        "aircraft_component": "Yaw Damper", "assigned_rack": "Rack D",
        "kategori_material": "Aluminium paduan", "spesifikasi_material": "AA 2024-T3",
        "bentuk_stok": "Lembaran (sheet)", "panjang_mm": 200.0, "lebar_mm": 120.0, "tebal_mm": 1.5,
        "length_cm": 20.0, "width_cm": 12.0, "height_cm": 0.15,
        "volume_cm3": 36.0, "densitas_g_cm3": 2.78, "weight_kg": 0.100,
        "moving_class": "Medium", "fungsi_komponen": "Penutup pelindung elektronik",
    },
    {
        "id": "YDM-06", "code": "YDM-06", "name": "Plat dudukan rate gyro",
        "aircraft_component": "Yaw Damper", "assigned_rack": "Rack D",
        "kategori_material": "Aluminium paduan", "spesifikasi_material": "AA 7075-T6",
        "bentuk_stok": "Pelat (plate)", "panjang_mm": 100.0, "lebar_mm": 100.0, "tebal_mm": 8.0,
        "length_cm": 10.0, "width_cm": 10.0, "height_cm": 0.8,
        "volume_cm3": 80.0, "densitas_g_cm3": 2.81, "weight_kg": 0.225,
        "moving_class": "Medium", "fungsi_komponen": "Dudukan sensor yaw rate gyro",
    },
]

# Stok awal kondisi gudang aktual (dominan Full / Merah & Near Capacity / Oranye di tiap rak A-D)
# Penempatan mengikuti aturan: 1 Rak = 1 Komponen & terberat di L01 -> teringan di L07
def _build_dense_warehouse_seed() -> dict[str, tuple[str, int, str]]:
    """
    Menghasilkan 168 slot terisi (42 per rak = 75% terisi: 21 FULL + 21 NEAR_CAPACITY, 14 EMPTY)
    dengan rasio berat akurat terhadap batas 300 kg/slot (2.400 kg/level).
    """
    mat_weights = {m["code"]: float(m["weight_kg"]) for m in DEFAULT_MASTER_MATERIALS}

    # Mapping (prefix_rak, level) -> (material_code, daftar_bay_dan_rasio_isi)
    # Rasio >= 0.98 = FULL (Merah), 0.50..0.92 = NEAR_CAPACITY (Oranye)
    plan: list[tuple[str, int, str, list[tuple[int, float, str]]]] = [
        # Rack A - Aileron
        ("RA", 1, "ALR-01", [(1, 0.99, "2026-12-01"), (2, 0.99, "2026-12-02"), (3, 0.85, "2026-12-03"), (4, 0.99, "2026-12-04"), (5, 0.72, "2026-12-05"), (6, 0.99, "2026-12-06"), (7, 0.64, "2026-12-07")]),
        ("RA", 2, "ALR-02", [(1, 0.99, "2026-12-01"), (2, 0.82, "2026-12-02"), (3, 0.99, "2026-12-03"), (4, 0.68, "2026-12-04"), (5, 0.99, "2026-12-05"), (6, 0.76, "2026-12-06")]),
        ("RA", 3, "ALR-06", [(1, 0.75, "2026-12-02"), (2, 0.99, "2026-12-03"), (4, 0.88, "2026-12-04"), (6, 0.99, "2026-12-05"), (7, 0.62, "2026-12-06"), (8, 0.99, "2026-12-07")]),
        ("RA", 4, "ALR-05", [(2, 0.99, "2026-12-01"), (3, 0.81, "2026-12-02"), (4, 0.99, "2026-12-03"), (5, 0.58, "2026-12-04"), (6, 0.99, "2026-12-05"), (7, 0.74, "2026-12-06")]),
        ("RA", 5, "ALR-05", [(1, 0.84, "2026-12-02"), (2, 0.99, "2026-12-03"), (4, 0.69, "2026-12-04"), (5, 0.99, "2026-12-05"), (6, 0.89, "2026-12-06"), (8, 0.99, "2026-12-07")]),
        ("RA", 6, "ALR-04", [(1, 0.99, "2026-12-01"), (3, 0.77, "2026-12-03"), (4, 0.99, "2026-12-04"), (5, 0.65, "2026-12-05"), (7, 0.99, "2026-12-06"), (8, 0.83, "2026-12-08")]),
        ("RA", 7, "ALR-03", [(2, 0.99, "2026-12-02"), (3, 0.71, "2026-12-04"), (5, 0.99, "2026-12-06"), (6, 0.60, "2026-12-08"), (7, 0.86, "2026-12-09")]),

        # Rack B - Spoiler
        ("RB", 1, "SPL-06", [(1, 0.99, "2026-12-01"), (2, 0.86, "2026-12-02"), (3, 0.99, "2026-12-03"), (4, 0.73, "2026-12-04"), (5, 0.99, "2026-12-05"), (7, 0.66, "2026-12-06"), (8, 0.99, "2026-12-07")]),
        ("RB", 2, "SPL-01", [(1, 0.99, "2026-12-01"), (2, 0.88, "2026-12-02"), (3, 0.99, "2026-12-03"), (5, 0.71, "2026-12-04"), (6, 0.99, "2026-12-05"), (7, 0.61, "2026-12-06")]),
        ("RB", 3, "SPL-02", [(1, 0.99, "2026-12-02"), (2, 0.79, "2026-12-03"), (4, 0.99, "2026-12-04"), (5, 0.67, "2026-12-05"), (6, 0.99, "2026-12-06"), (8, 0.85, "2026-12-07")]),
        ("RB", 4, "SPL-02", [(1, 0.74, "2026-12-01"), (3, 0.99, "2026-12-02"), (4, 0.91, "2026-12-03"), (5, 0.99, "2026-12-04"), (6, 0.59, "2026-12-05"), (8, 0.99, "2026-12-06")]),
        ("RB", 5, "SPL-05", [(2, 0.99, "2026-12-02"), (3, 0.83, "2026-12-03"), (4, 0.99, "2026-12-04"), (6, 0.68, "2026-12-05"), (7, 0.99, "2026-12-06"), (8, 0.77, "2026-12-08")]),
        ("RB", 6, "SPL-04", [(1, 0.86, "2026-12-01"), (2, 0.99, "2026-12-03"), (4, 0.64, "2026-12-05"), (5, 0.99, "2026-12-06"), (6, 0.80, "2026-12-07"), (7, 0.99, "2026-12-08")]),
        ("RB", 7, "SPL-03", [(1, 0.72, "2026-12-02"), (3, 0.99, "2026-12-04"), (4, 0.87, "2026-12-06"), (5, 0.99, "2026-12-08"), (7, 0.63, "2026-12-10")]),

        # Rack C - Elevator
        ("RC", 1, "ELV-02", [(1, 0.99, "2026-12-01"), (2, 0.99, "2026-12-02"), (3, 0.80, "2026-12-03"), (4, 0.99, "2026-12-04"), (5, 0.74, "2026-12-05"), (6, 0.65, "2026-12-06"), (8, 0.99, "2026-12-07")]),
        ("RC", 2, "ELV-06", [(1, 0.82, "2026-12-01"), (2, 0.99, "2026-12-02"), (4, 0.99, "2026-12-03"), (5, 0.69, "2026-12-04"), (6, 0.99, "2026-12-05"), (8, 0.86, "2026-12-06")]),
        ("RC", 3, "ELV-05", [(1, 0.99, "2026-12-02"), (3, 0.75, "2026-12-03"), (4, 0.99, "2026-12-04"), (5, 0.61, "2026-12-05"), (7, 0.99, "2026-12-06"), (8, 0.84, "2026-12-07")]),
        ("RC", 4, "ELV-01", [(1, 0.99, "2026-12-01"), (2, 0.78, "2026-12-02"), (3, 0.99, "2026-12-03"), (5, 0.88, "2026-12-04"), (6, 0.99, "2026-12-05"), (7, 0.66, "2026-12-06")]),
        ("RC", 5, "ELV-01", [(1, 0.69, "2026-12-02"), (2, 0.99, "2026-12-03"), (4, 0.81, "2026-12-04"), (5, 0.99, "2026-12-05"), (6, 0.73, "2026-12-06"), (8, 0.99, "2026-12-07")]),
        ("RC", 6, "ELV-03", [(2, 0.99, "2026-12-01"), (3, 0.85, "2026-12-03"), (4, 0.99, "2026-12-05"), (6, 0.62, "2026-12-06"), (7, 0.99, "2026-12-07"), (8, 0.79, "2026-12-08")]),
        ("RC", 7, "ELV-04", [(1, 0.83, "2026-12-02"), (3, 0.99, "2026-12-04"), (4, 0.68, "2026-12-06"), (5, 0.99, "2026-12-08"), (6, 0.76, "2026-12-10")]),

        # Rack D - Yaw Damper
        ("RD", 1, "YDM-01", [(1, 0.99, "2026-12-01"), (2, 0.84, "2026-12-02"), (3, 0.99, "2026-12-03"), (5, 0.72, "2026-12-04"), (6, 0.99, "2026-12-05"), (7, 0.78, "2026-12-06"), (8, 0.99, "2026-12-07")]),
        ("RD", 2, "YDM-02", [(1, 0.99, "2026-12-01"), (3, 0.81, "2026-12-02"), (4, 0.99, "2026-12-03"), (5, 0.65, "2026-12-04"), (7, 0.99, "2026-12-05"), (8, 0.76, "2026-12-06")]),
        ("RD", 3, "YDM-03", [(1, 0.74, "2026-12-02"), (2, 0.99, "2026-12-03"), (4, 0.88, "2026-12-04"), (6, 0.99, "2026-12-05"), (7, 0.63, "2026-12-06"), (8, 0.99, "2026-12-07")]),
        ("RD", 4, "YDM-03", [(2, 0.99, "2026-12-01"), (3, 0.79, "2026-12-02"), (4, 0.99, "2026-12-03"), (5, 0.68, "2026-12-04"), (7, 0.99, "2026-12-05"), (8, 0.85, "2026-12-06")]),
        ("RD", 5, "YDM-06", [(1, 0.82, "2026-12-02"), (2, 0.99, "2026-12-03"), (4, 0.64, "2026-12-04"), (5, 0.99, "2026-12-05"), (6, 0.90, "2026-12-06"), (8, 0.99, "2026-12-07")]),
        ("RD", 6, "YDM-05", [(1, 0.99, "2026-12-01"), (3, 0.73, "2026-12-03"), (4, 0.99, "2026-12-05"), (5, 0.61, "2026-12-06"), (6, 0.99, "2026-12-07"), (7, 0.87, "2026-12-08")]),
        ("RD", 7, "YDM-04", [(2, 0.99, "2026-12-02"), (3, 0.75, "2026-12-04"), (4, 0.99, "2026-12-06"), (5, 0.67, "2026-12-08"), (7, 0.84, "2026-12-10")]),
    ]

    seed: dict[str, tuple[str, int, str]] = {}
    for prefix, level, mat_code, entries in plan:
        u_kg = mat_weights[mat_code]
        for bay, ratio, entry_date in entries:
            target_kg = DEFAULT_SLOT_MAX_KG * ratio
            qty = max(1, int(target_kg // u_kg))
            # Pastikan tidak melebihi max slot 300 kg
            while qty * u_kg > DEFAULT_SLOT_MAX_KG:
                qty -= 1
            seed[f"{prefix}-B{bay:02d}-L{level:02d}"] = (mat_code, qty, entry_date)
    return seed


ACTUAL_WAREHOUSE_SEED: dict[str, tuple[str, int, str]] = _build_dense_warehouse_seed()


class MovementError(Exception):
    """Dipakai untuk melaporkan kesalahan (stok kurang, rak penuh, dst)."""

    def __init__(self, status: int, detail: str):
        super().__init__(detail)
        self.status = status
        self.detail = detail


def _compute_status(used_kg: float, max_kg: float) -> str:
    if used_kg <= 0.0001:
        return "EMPTY"
    ratio = used_kg / max_kg if max_kg > 0 else 1.0
    if ratio >= 0.98:
        return "FULL"
    return "NEAR_CAPACITY"


def _normalize_rack_name(rack: Optional[str]) -> Optional[str]:
    if not rack:
        return None
    clean = rack.strip().lower()
    for canonical in RACKS.keys():
        if canonical.lower() == clean:
            return canonical
    return rack.strip()


def expected_rack_slots() -> list[tuple[str, str, int, int, float]]:
    """Daftar 224 slot resmi: 4 rack (A-D) x 8 bay x 7 level = 56 slot per rack."""
    out: list[tuple[str, str, int, int, float]] = []
    for rack_name, prefix in RACKS.items():
        for level in range(1, LEVELS_PER_RACK + 1):
            for bay in range(1, BAYS_PER_RACK + 1):
                code = f"{prefix}-B{bay:02d}-L{level:02d}"
                out.append((code, rack_name, bay, level, DEFAULT_SLOT_MAX_KG))
    return out


def _clear_firestore_collection(db: firestore.Client, col_name: str, batch_size: int = 400) -> int:
    """Menghapus semua dokumen di koleksi Firestore tertentu dalam batch."""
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


def _normalize_master_record(doc_id: str, raw: dict[str, Any]) -> dict[str, Any]:
    data = dict(raw)
    data.setdefault("id", doc_id)
    comp = str(data.get("aircraft_component", ""))
    data.setdefault("assigned_rack", COMPONENT_TO_RACK.get(comp, "Rack A"))
    data.setdefault("moving_class", "Medium")
    data.setdefault("panjang_mm", round(float(data.get("length_cm", 0) or 0) * 10, 1))
    data.setdefault("lebar_mm", round(float(data.get("width_cm", 0) or 0) * 10, 1))
    data.setdefault("tebal_mm", round(float(data.get("height_cm", 0) or 0) * 10, 1))
    return data


def _raw_log_to_item(doc_id: str, r: dict[str, Any]) -> dict[str, Any]:
    ts_iso = str(r.get("timestamp_iso", ""))
    act_type = str(r.get("activity_type", ""))
    rack_code = str(r.get("rack_code", ""))
    mat_code = str(r.get("material_code", ""))
    mat_name = str(r.get("material_name", ""))
    op_name = str(r.get("operator_name", ""))
    note = str(r.get("note", "") or "")
    weight_val = round(float(r.get("weight_kg", 0) or 0), 3)
    qty_val = r.get("quantity")
    qty_label = f"{int(qty_val)} pcs · " if qty_val else ""
    weight_str = _format_weight(weight_val)
    return {
        "id": doc_id,
        "timestamp_iso": ts_iso,
        "timestamp": str(r.get("timestamp_display", "")),
        "event_title": act_type,
        "placement_sub": f"({qty_label}{weight_str} - {rack_code})",
        "material_display": f"{mat_code} ({mat_name})",
        "material_code": mat_code,
        "material_name": mat_name,
        "weight_kg": weight_val,
        "rack_code": rack_code,
        "operator": op_name,
        "note": note,
    }


def load_local_fallback() -> None:
    """Mengisi cache memori dengan data lokal jika kuota Firestore habis (ResourceExhausted)."""
    global _SLOTS_CACHE, _MASTER_CACHE, _LOGS_CACHE, _INVENTORY_INITIALIZED, _MASTER_INITIALIZED
    with _CACHE_LOCK:
        if _MASTER_CACHE is None:
            _MASTER_CACHE = {
                m["code"]: _normalize_master_record(m["code"], m)
                for m in DEFAULT_MASTER_MATERIALS
            }

        if _SLOTS_CACHE is None:
            mat_lookup = _MASTER_CACHE
            slots_map: dict[str, dict[str, Any]] = {}
            for code, rack_name, bay, level, max_kg in expected_rack_slots():
                items_map: dict[str, Any] = {}
                if code in ACTUAL_WAREHOUSE_SEED:
                    m_code, qty, entry_date = ACTUAL_WAREHOUSE_SEED[code]
                    m_info = mat_lookup[m_code]
                    u_weight = float(m_info["weight_kg"])
                    total_w = round(qty * u_weight, 3)
                    items_map[m_code] = {
                        "material_code": m_code,
                        "material_name": m_info["name"],
                        "quantity": int(qty),
                        "unit_weight_kg": u_weight,
                        "weight_kg": total_w,
                        "entry_date": entry_date,
                    }
                slots_map[code] = _doc_to_slot(
                    {
                        "slot_code": code,
                        "rack": rack_name,
                        "bay": bay,
                        "level": level,
                        "max_kg": float(max_kg),
                        "level_max_kg": LEVEL_MAX_KG,
                        "items": items_map,
                    }
                )
            _SLOTS_CACHE = slots_map

        if _LOGS_CACHE is None:
            _LOGS_CACHE = []

        _MASTER_INITIALIZED = True
        _INVENTORY_INITIALIZED = True


def init_master_materials(force: bool = False) -> None:
    global _MASTER_INITIALIZED, _MASTER_CACHE, _FIRESTORE_QUOTA_EXCEEDED
    with _CACHE_LOCK:
        if _MASTER_INITIALIZED and _MASTER_CACHE is not None and not force:
            return

    db = firebase_client.get_db()
    meta_ref = db.collection("system_meta").document("schema")
    meta_snap = meta_ref.get()
    meta_ver = (meta_snap.to_dict() or {}).get("version") if meta_snap.exists else None

    col = db.collection("master_materials")
    if meta_ver == SCHEMA_VERSION and not force:
        docs = list(col.stream())
        with _CACHE_LOCK:
            _MASTER_CACHE = {
                d.id: _normalize_master_record(d.id, d.to_dict() or {})
                for d in docs
            }
            _MASTER_INITIALIZED = True
        return

    existing_docs = list(col.select([]).stream())
    if len(existing_docs) == 0 or meta_ver != SCHEMA_VERSION:
        batch = db.batch()
        default_codes = {m["code"] for m in DEFAULT_MASTER_MATERIALS}
        for d in existing_docs:
            if d.id not in default_codes and (d.id.startswith("M-") or d.id.startswith("SPR-")):
                batch.delete(col.document(d.id))

        now_iso = datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
        seeded_cache: dict[str, dict[str, Any]] = {}
        for item in DEFAULT_MASTER_MATERIALS:
            rec = {**item, "updated_at": now_iso}
            batch.set(col.document(item["code"]), rec)
            seeded_cache[item["code"]] = _normalize_master_record(item["code"], rec)
        batch.commit()
        with _CACHE_LOCK:
            _MASTER_CACHE = seeded_cache
            _MASTER_INITIALIZED = True
    else:
        docs = list(col.stream())
        with _CACHE_LOCK:
            _MASTER_CACHE = {
                d.id: _normalize_master_record(d.id, d.to_dict() or {})
                for d in docs
            }
            _MASTER_INITIALIZED = True


def init_inventory(force: bool = False) -> None:
    """Memastikan 224 slot rak (Rack A-D) & 24 Master Material tersinkronisasi sekali saat startup."""
    global _INVENTORY_INITIALIZED, _SLOTS_CACHE, _LOGS_CACHE
    with _CACHE_LOCK:
        if _INVENTORY_INITIALIZED and _SLOTS_CACHE is not None and not force:
            return

    init_master_materials(force=force)

    db = firebase_client.get_db()
    meta_ref = db.collection("system_meta").document("schema")
    meta_snap = meta_ref.get()
    meta_ver = (meta_snap.to_dict() or {}).get("version") if meta_snap.exists else None

    slots_col = db.collection("slots")

    # Fast path: schema sudah versi terbaru -> cukup 1x stream ke cache memori, tanpa batch write
    if meta_ver == SCHEMA_VERSION and not force:
        docs = list(slots_col.stream())
        if len(docs) == 224:
            with _CACHE_LOCK:
                _SLOTS_CACHE = {
                    (d.to_dict() or {}).get("slot_code", d.id): _doc_to_slot(d.to_dict() or {})
                    for d in docs
                }
                _INVENTORY_INITIALIZED = True
            return

    existing_docs = list(slots_col.select(["items", "max_kg"]).stream())
    existing_ids = {d.id for d in existing_docs}
    need_v2_upgrade = (len(existing_ids) == 0) or (meta_ver != SCHEMA_VERSION)

    mat_lookup = {m["code"]: m for m in DEFAULT_MASTER_MATERIALS}
    expected = expected_rack_slots()
    expected_codes = {code for code, _, _, _, _ in expected}

    batch = db.batch()
    ops = 0
    now_iso = datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
    updated_cache: dict[str, dict[str, Any]] = {}

    for code, rack_name, bay, level, max_kg in expected:
        if need_v2_upgrade or (code not in existing_ids):
            items_map: dict[str, Any] = {}
            used_kg = 0.0
            if need_v2_upgrade and code in ACTUAL_WAREHOUSE_SEED:
                m_code, qty, entry_date = ACTUAL_WAREHOUSE_SEED[code]
                m_info = mat_lookup[m_code]
                u_weight = float(m_info["weight_kg"])
                total_w = round(qty * u_weight, 3)
                items_map[m_code] = {
                    "material_code": m_code,
                    "material_name": m_info["name"],
                    "quantity": int(qty),
                    "unit_weight_kg": u_weight,
                    "weight_kg": total_w,
                    "entry_date": entry_date,
                }
                used_kg = total_w

            doc_payload = {
                "slot_code": code,
                "rack": rack_name,
                "bay": bay,
                "level": level,
                "max_kg": float(max_kg),
                "level_max_kg": LEVEL_MAX_KG,
                "used_kg": used_kg,
                "status": _compute_status(used_kg, float(max_kg)),
                "items": items_map,
                "updated_at": now_iso,
            }
            updated_cache[code] = _doc_to_slot(doc_payload)
            batch.set(slots_col.document(code), doc_payload)
            ops += 1
            if ops >= 400:
                batch.commit()
                batch = db.batch()
                ops = 0

    for d in existing_docs:
        if d.id not in expected_codes:
            batch.delete(slots_col.document(d.id))
            ops += 1
            if ops >= 400:
                batch.commit()
                batch = db.batch()
                ops = 0

    if ops > 0:
        batch.commit()

    if need_v2_upgrade:
        _clear_firestore_collection(db, "activity_logs")
        with _CACHE_LOCK:
            _LOGS_CACHE = []
        meta_ref.set({"version": SCHEMA_VERSION, "updated_at": now_iso})

    if len(updated_cache) == 224:
        with _CACHE_LOCK:
            _SLOTS_CACHE = updated_cache
            _INVENTORY_INITIALIZED = True
    else:
        docs = list(slots_col.stream())
        with _CACHE_LOCK:
            _SLOTS_CACHE = {
                (d.to_dict() or {}).get("slot_code", d.id): _doc_to_slot(d.to_dict() or {})
                for d in docs
            }
            _INVENTORY_INITIALIZED = True


def _doc_to_slot(doc_dict: dict[str, Any]) -> dict[str, Any]:
    raw_items = doc_dict.get("items") or {}
    if isinstance(raw_items, dict):
        items_list = sorted(raw_items.values(), key=lambda x: str(x.get("material_code", "")))
    elif isinstance(raw_items, list):
        items_list = list(raw_items)
    else:
        items_list = []

    normalized_items: list[dict[str, Any]] = []
    used_kg = 0.0
    for it in items_list:
        qty = float(it.get("quantity", 0) or 0)
        if qty <= 0:
            continue
        u_w = float(it.get("unit_weight_kg", 0) or 0)
        if it.get("weight_kg") is not None:
            w_kg = round(float(it["weight_kg"]), 3)
        elif u_w > 0:
            w_kg = round(qty * u_w, 3)
        else:
            w_kg = round(qty, 3)
        used_kg = round(used_kg + w_kg, 3)
        normalized_items.append(
            {
                "material_code": str(it.get("material_code", "")).upper(),
                "material_name": str(it.get("material_name", "")),
                "quantity": int(qty) if float(qty).is_integer() else qty,
                "unit_weight_kg": u_w,
                "weight_kg": w_kg,
                "entry_date": str(it.get("entry_date", "-")),
            }
        )

    max_kg = float(doc_dict.get("max_kg", DEFAULT_SLOT_MAX_KG) or DEFAULT_SLOT_MAX_KG)
    return {
        "slot_code": doc_dict.get("slot_code", ""),
        "rack": doc_dict.get("rack", ""),
        "bay": int(doc_dict.get("bay", 0) or 0),
        "level": int(doc_dict.get("level", 0) or 0),
        "max_kg": max_kg,
        "level_max_kg": float(doc_dict.get("level_max_kg", LEVEL_MAX_KG) or LEVEL_MAX_KG),
        "used_kg": used_kg,
        "status": _compute_status(used_kg, max_kg),
        "items": normalized_items,
    }


def _ensure_slots_cache() -> dict[str, dict[str, Any]]:
    global _SLOTS_CACHE, _FIRESTORE_QUOTA_EXCEEDED
    with _CACHE_LOCK:
        if _SLOTS_CACHE is not None:
            return _SLOTS_CACHE
        if _FIRESTORE_QUOTA_EXCEEDED:
            load_local_fallback()
            return _SLOTS_CACHE or {}

    try:
        db = firebase_client.get_db()
        docs = list(db.collection("slots").stream())
        if len(docs) == 0:
            load_local_fallback()
            return _SLOTS_CACHE or {}
        loaded = {
            (d.to_dict() or {}).get("slot_code", d.id): _doc_to_slot(d.to_dict() or {})
            for d in docs
        }
        with _CACHE_LOCK:
            _SLOTS_CACHE = loaded
            return _SLOTS_CACHE
    except ResourceExhausted as exc:
        logger.warning("Firestore quota exhausted while loading slots, using local fallback: %s", exc)
        _FIRESTORE_QUOTA_EXCEEDED = True
        load_local_fallback()
        return _SLOTS_CACHE or {}


def list_slots(rack: Optional[str] = None) -> list[dict[str, Any]]:
    """Daftar semua slot beserta isi, terpakai (kg), dan statusnya dari cache memori."""
    cache = _ensure_slots_cache()
    canonical_rack = _normalize_rack_name(rack)
    with _CACHE_LOCK:
        if canonical_rack:
            out = [copy.deepcopy(v) for v in cache.values() if v.get("rack") == canonical_rack]
        else:
            out = [copy.deepcopy(v) for v in cache.values()]
    out.sort(key=lambda x: x["slot_code"])
    return out


def slot_summary() -> dict[str, Any]:
    """Ringkasan kapasitas seluruh 224 slot untuk KPI di Home."""
    s = list_slots()
    used = round(sum(x["used_kg"] for x in s), 2)
    total = round(sum(x["max_kg"] for x in s), 2)
    empty_c = sum(1 for x in s if x["status"] == "EMPTY")
    near_c = sum(1 for x in s if x["status"] == "NEAR_CAPACITY")
    full_c = sum(1 for x in s if x["status"] == "FULL")
    return {
        "total_slots": len(s),
        "used_kg": used,
        "max_kg": total,
        "empty": empty_c,
        "near": near_c,
        "full": full_c,
        "util_pct": round(used / total * 100, 1) if total > 0 else 0.0,
    }


def _ensure_master_cache() -> dict[str, dict[str, Any]]:
    global _MASTER_CACHE, _FIRESTORE_QUOTA_EXCEEDED
    with _CACHE_LOCK:
        if _MASTER_CACHE is not None:
            return _MASTER_CACHE
        if _FIRESTORE_QUOTA_EXCEEDED:
            load_local_fallback()
            return _MASTER_CACHE or {}

    try:
        db = firebase_client.get_db()
        docs = list(db.collection("master_materials").stream())
        if len(docs) == 0:
            load_local_fallback()
            return _MASTER_CACHE or {}
        loaded = {
            d.id: _normalize_master_record(d.id, d.to_dict() or {})
            for d in docs
        }
        with _CACHE_LOCK:
            _MASTER_CACHE = loaded
            return _MASTER_CACHE
    except ResourceExhausted as exc:
        logger.warning("Firestore quota exhausted while loading master_materials, using local fallback: %s", exc)
        _FIRESTORE_QUOTA_EXCEEDED = True
        load_local_fallback()
        return _MASTER_CACHE or {}


def list_master_materials() -> list[dict[str, Any]]:
    cache = _ensure_master_cache()
    with _CACHE_LOCK:
        items = [copy.deepcopy(v) for v in cache.values()]
    items.sort(key=lambda x: str(x.get("code", "")))
    return items


def get_material_by_code(material_code: str) -> Optional[dict[str, Any]]:
    clean = (material_code or "").strip().upper()
    if not clean:
        return None
    for m in list_master_materials():
        if str(m.get("code", "")).upper() == clean:
            return m
    return None


def save_master_material(
    *,
    material_id: str,
    code: str,
    name: str,
    length_cm: float,
    width_cm: float,
    height_cm: float,
    weight_kg: float,
    aircraft_component: str,
    moving_class: str = "Medium",
    spesifikasi_material: str = "",
) -> dict[str, Any]:
    _ensure_master_cache()
    db = firebase_client.get_db()
    col = db.collection("master_materials")
    clean_code = code.strip().upper()
    clean_comp = aircraft_component.strip()
    now_iso = datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
    densitas = REF_DENSITAS.get(spesifikasi_material.strip(), 0.0)
    vol_cm3 = round(float(length_cm) * float(width_cm) * float(height_cm), 2)

    record = {
        "id": clean_code,
        "code": clean_code,
        "name": name.strip(),
        "length_cm": float(length_cm),
        "width_cm": float(width_cm),
        "height_cm": float(height_cm),
        "panjang_mm": round(float(length_cm) * 10.0, 1),
        "lebar_mm": round(float(width_cm) * 10.0, 1),
        "tebal_mm": round(float(height_cm) * 10.0, 1),
        "volume_cm3": vol_cm3,
        "densitas_g_cm3": densitas,
        "weight_kg": round(float(weight_kg), 3),
        "aircraft_component": clean_comp,
        "assigned_rack": COMPONENT_TO_RACK.get(clean_comp, "Rack A"),
        "moving_class": moving_class.strip() or "Medium",
        "spesifikasi_material": spesifikasi_material.strip(),
        "updated_at": now_iso,
    }

    old_id = material_id.strip().upper()
    try:
        if old_id and old_id != clean_code:
            old_ref = col.document(old_id)
            if old_ref.get().exists:
                old_ref.delete()
        col.document(clean_code).set(record)
    except ResourceExhausted as exc:
        logger.warning("Firestore quota exhausted while saving master material: %s", exc)

    with _CACHE_LOCK:
        if _MASTER_CACHE is None:
            _MASTER_CACHE = {}
        if old_id and old_id != clean_code:
            _MASTER_CACHE.pop(old_id, None)
        _MASTER_CACHE[clean_code] = _normalize_master_record(clean_code, record)
    return record


def get_material_names_map() -> dict[str, str]:
    return {
        str(it["code"]).upper(): str(it["name"])
        for it in list_master_materials()
        if it.get("code") and it.get("name")
    }


def _bay_order_for_moving_class(moving_class: str) -> list[int]:
    mc = (moving_class or "Medium").strip().lower()
    if mc == "fast":
        return [1, 2, 3, 4, 5, 6, 7, 8]
    if mc == "slow":
        return [8, 7, 6, 5, 4, 3, 2, 1]
    return [4, 5, 3, 6, 2, 7, 1, 8]


def _target_levels_for_material(
    material: dict[str, Any],
    component_materials: list[dict[str, Any]],
) -> tuple[list[int], int]:
    """
    Mengurutkan material dalam 1 komponen dari PALING BERAT -> PALING RINGAN.
    Material terberat mendapat prioritas Level 01 (bawah), teringan Level 07 (atas).
    Mengembalikan (daftar_urutan_level_prioritas, level_utama).
    """
    ordered = sorted(
        component_materials,
        key=lambda m: (-float(m.get("weight_kg", 0) or 0), str(m.get("code", ""))),
    )
    n = max(1, len(ordered))
    idx = 0
    for i, m in enumerate(ordered):
        if str(m.get("code", "")).upper() == str(material.get("code", "")).upper():
            idx = i
            break

    if n == 1:
        primary_level = 1
    else:
        # Pemetaan proporsional dari index 0..(n-1) ke Level 1 (terberat) .. Level 7 (teringan)
        primary_level = 1 + round((idx / (n - 1)) * (LEVELS_PER_RACK - 1))
        primary_level = max(1, min(LEVELS_PER_RACK, primary_level))

    # Susun urutan level fallback dari yang paling dekat dengan primary_level
    # Untuk material berat (idx < n/2), cenderung ke bawah dulu; untuk ringan, ke atas dulu.
    is_heavy = idx < (n / 2.0)
    all_levels = list(range(1, LEVELS_PER_RACK + 1))
    all_levels.sort(
        key=lambda lv: (
            abs(lv - primary_level),
            lv if is_heavy else -lv,
        )
    )
    return all_levels, primary_level


def recommend_putaway_slot(material_code: str, quantity: int) -> dict[str, Any]:
    """
    Algoritma Penempatan Rak:
    1. 1 Rak = 1 Komponen (Aileron->Rack A, Spoiler->Rack B, Elevator->Rack C, Yaw Damper->Rack D).
    2. Level berjenjang berdasarkan berat material (terberat di L01 bawah -> teringan di L07 atas).
    3. Total beban per level <= 2.400 kg (8 slot x 300 kg).
    4. Konsolidasi SKU sejenis di level target sebelum membuka slot kosong baru.
    5. Pilihan Bay mengikuti kelas pergerakan (Fast=depan, Medium=tengah, Slow=belakang).
    """
    mat = get_material_by_code(material_code)
    if not mat:
        raise MovementError(404, f"Material '{material_code}' tidak terdaftar di Master Material Data.")

    unit_weight = float(mat.get("weight_kg", 0) or 0)
    if unit_weight <= 0:
        raise MovementError(400, f"Berat satuan untuk '{material_code}' belum diisi di Master Material Data.")

    add_weight_kg = round(quantity * unit_weight, 3)
    comp = str(mat.get("aircraft_component", "Aileron"))
    assigned_rack = str(mat.get("assigned_rack") or COMPONENT_TO_RACK.get(comp, "Rack A"))
    moving_class = str(mat.get("moving_class") or "Medium")

    all_materials = list_master_materials()
    comp_materials = [
        m for m in all_materials if str(m.get("aircraft_component", "")) == comp
    ] or [mat]

    level_priority, primary_level = _target_levels_for_material(mat, comp_materials)
    bay_priority = _bay_order_for_moving_class(moving_class)
    bay_rank = {b: i for i, b in enumerate(bay_priority)}

    rack_slots = list_slots(assigned_rack)
    level_used_map: dict[int, float] = {}
    for s in rack_slots:
        lv = int(s["level"])
        level_used_map[lv] = round(level_used_map.get(lv, 0.0) + float(s["used_kg"]), 3)

    if add_weight_kg > DEFAULT_SLOT_MAX_KG:
        raise MovementError(
            400,
            f"Capacity Limit Exceeded: {quantity} pcs x {unit_weight:g} kg = {add_weight_kg:g} kg "
            f"melebihi batas maksimal 1 slot ({DEFAULT_SLOT_MAX_KG:g} kg). Kurangi jumlah per put-away.",
        )

    def _fits(slot_obj: dict[str, Any]) -> bool:
        lv = int(slot_obj["level"])
        slot_rem = float(slot_obj["max_kg"]) - float(slot_obj["used_kg"])
        level_rem = LEVEL_MAX_KG - level_used_map.get(lv, 0.0)
        return add_weight_kg <= slot_rem + 1e-6 and add_weight_kg <= level_rem + 1e-6

    chosen: Optional[dict[str, Any]] = None
    reason = ""

    # Tahap 1: Cari di level prioritas (konsolidasi SKU sama dulu, lalu slot kosong, lalu partial campur)
    for lv in level_priority:
        lv_slots = sorted(
            [s for s in rack_slots if int(s["level"]) == lv and _fits(s)],
            key=lambda s: bay_rank.get(int(s["bay"]), 99),
        )
        if not lv_slots:
            continue

        same_sku = [
            s for s in lv_slots
            if any(it["material_code"] == mat["code"] for it in s["items"])
        ]
        empty_slots = [s for s in lv_slots if len(s["items"]) == 0]

        tier_note = "Level ideal (berat berjenjang)" if lv == primary_level else f"Level cadangan terdekat dari L{primary_level:02d}"
        if same_sku:
            chosen = same_sku[0]
            reason = f"Konsolidasi SKU sama di {assigned_rack} · {tier_note} · Kelas {moving_class}"
            break
        if empty_slots:
            chosen = empty_slots[0]
            reason = f"Slot kosong baru di {assigned_rack} · {tier_note} · Kelas {moving_class}"
            break

    # Tahap 2: Fallback ke slot partial campuran di rack komponen jika tidak ada yang kosong/sama
    if not chosen:
        for lv in level_priority:
            lv_slots = sorted(
                [s for s in rack_slots if int(s["level"]) == lv and _fits(s)],
                key=lambda s: bay_rank.get(int(s["bay"]), 99),
            )
            if lv_slots:
                chosen = lv_slots[0]
                reason = f"Fallback slot tersedia di {assigned_rack} (Level {lv:02d})"
                break

    if not chosen:
        max_rem = max((s["max_kg"] - s["used_kg"] for s in rack_slots), default=0.0)
        raise MovementError(
            400,
            f"Capacity Limit Exceeded: Tidak ada slot di {assigned_rack} ({comp}) yang muat untuk "
            f"{add_weight_kg:g} kg ({quantity} pcs). Sisa slot terbesar: {max_rem:g} kg.",
        )

    lv_chosen = int(chosen["level"])
    rem_slot_kg = round(float(chosen["max_kg"]) - float(chosen["used_kg"]), 3)
    lv_used = level_used_map.get(lv_chosen, 0.0)
    panjang_mm = float(mat.get("panjang_mm", 0) or 0)
    dim_warning = (
        f"Perhatian Dimensi: Panjang material {panjang_mm:g} mm > kedalaman rak 1.000 mm (cek lebar slot)."
        if panjang_mm > 1000.0
        else ""
    )

    if lv_chosen == 1:
        tier_label = "Bottom Heavy Tier (L01)"
    elif lv_chosen <= 3:
        tier_label = f"Lower-Mid Tier (L{lv_chosen:02d})"
    elif lv_chosen <= 5:
        tier_label = f"Mid-Upper Tier (L{lv_chosen:02d})"
    else:
        tier_label = f"Top Light Tier (L{lv_chosen:02d})"

    return {
        "material_code": mat["code"],
        "material_name": mat["name"],
        "aircraft_component": comp,
        "assigned_rack": assigned_rack,
        "recommended_slot": chosen["slot_code"],
        "target_level": primary_level,
        "chosen_level": lv_chosen,
        "zone_label": tier_label,
        "moving_class": f"Class {moving_class}",
        "unit_weight_kg": unit_weight,
        "total_weight_kg": add_weight_kg,
        "capacity_label": f"{add_weight_kg:g} kg ({quantity} pcs) / {rem_slot_kg:g} kg slot free",
        "level_capacity_label": f"Level {lv_chosen:02d}: {lv_used:g} / {LEVEL_MAX_KG:g} kg",
        "placement_reason": reason,
        "dimension_warning": dim_warning,
    }


def apply_movement(
    op: str,
    mat: str,
    name: str,
    qty: int,
    loc: str,
    operator: str,
    method: Optional[str] = None,
) -> str:
    """
    Mengubah stok slot DAN menulis activity_logs dalam SATU Firestore Transaction,
    lalu langsung memperbarui cache memori (write-through) agar pembacaan berikutnya 0 kuota.
    """
    mat_code = mat.strip().upper()
    master_item = get_material_by_code(mat_code)
    if not master_item:
        raise MovementError(404, f"Material '{mat_code}' belum terdaftar di Master Material Data.")

    unit_weight_kg = float(master_item.get("weight_kg", 0) or 0)
    if unit_weight_kg <= 0:
        raise MovementError(400, f"Berat satuan untuk '{mat_code}' harus lebih dari 0 kg.")

    resolved_name = str(master_item.get("name") or name)
    move_weight_kg = round(float(qty) * unit_weight_kg, 3)

    db = firebase_client.get_db()
    now = datetime.now()
    today = now.strftime("%Y-%m-%d")
    now_iso = now.strftime("%Y-%m-%dT%H:%M:%S")
    now_disp = now.strftime("%H:%M:%S | %d %b %Y")

    slot_ref = db.collection("slots").document(loc)
    prefix = loc.split("-")[0] if "-" in loc else "RA"
    level_part = loc.split("-")[-1] if "-" in loc else "L01"
    level_slot_refs = [
        db.collection("slots").document(f"{prefix}-B{b:02d}-{level_part}")
        for b in range(1, BAYS_PER_RACK + 1)
    ]
    log_ref = db.collection("activity_logs").document()
    transaction = db.transaction()
    cache_update: dict[str, Any] = {}

    @firestore.transactional
    def _txn(trans: firestore.Transaction) -> str:
        # Semua READ dilakukan di awal sebelum WRITE
        snap = slot_ref.get(transaction=trans)
        if not snap.exists:
            raise MovementError(404, f"Rack location '{loc}' is not registered.")

        level_snaps = [ref.get(transaction=trans) for ref in level_slot_refs]
        level_used_total = 0.0
        for l_snap in level_snaps:
            if l_snap.exists:
                ld = l_snap.to_dict() or {}
                l_items = ld.get("items") or {}
                level_used_total += sum(
                    float(v.get("weight_kg", v.get("quantity", 0)) or 0)
                    for v in l_items.values()
                )
        level_used_total = round(level_used_total, 3)

        slot_data = snap.to_dict() or {}
        max_kg = float(slot_data.get("max_kg", DEFAULT_SLOT_MAX_KG) or DEFAULT_SLOT_MAX_KG)
        raw_items = dict(slot_data.get("items") or {})
        used = round(
            sum(float(v.get("weight_kg", v.get("quantity", 0)) or 0) for v in raw_items.values()),
            3,
        )
        existing_item = raw_items.get(mat_code)

        if op == "PUTAWAY":
            remaining = round(max_kg - used, 3)
            level_remaining = round(LEVEL_MAX_KG - level_used_total, 3)
            if move_weight_kg > remaining + 1e-6:
                raise MovementError(
                    400,
                    f"Capacity Limit Exceeded: {qty} pcs x {unit_weight_kg:g} kg = {move_weight_kg:g} kg "
                    f"melebihi sisa kapasitas slot {loc} ({remaining:g} kg tersisa dari max {max_kg:g} kg).",
                )
            if move_weight_kg > level_remaining + 1e-6:
                raise MovementError(
                    400,
                    f"Level Limit Exceeded: Total beban level {level_part} akan melebihi {LEVEL_MAX_KG:g} kg "
                    f"(sisa level: {level_remaining:g} kg).",
                )
            if existing_item:
                new_qty = int(round(float(existing_item.get("quantity", 0) or 0) + float(qty)))
                new_item_w = round(new_qty * unit_weight_kg, 3)
                raw_items[mat_code] = {
                    "material_code": mat_code,
                    "material_name": resolved_name,
                    "quantity": new_qty,
                    "unit_weight_kg": unit_weight_kg,
                    "weight_kg": new_item_w,
                    "entry_date": str(existing_item.get("entry_date") or today),
                }
            else:
                raw_items[mat_code] = {
                    "material_code": mat_code,
                    "material_name": resolved_name,
                    "quantity": int(qty),
                    "unit_weight_kg": unit_weight_kg,
                    "weight_kg": move_weight_kg,
                    "entry_date": today,
                }
            msg = (
                f"PUT-AWAY berhasil: {mat_code} - {resolved_name} "
                f"({qty} pcs = {move_weight_kg:g} kg) masuk ke slot {loc}."
            )

        elif op == "PICKING":
            if not existing_item:
                raise MovementError(
                    400,
                    f"Insufficient Stock for Picking: Material {mat_code} tidak tersimpan di slot {loc}.",
                )
            avail_qty = float(existing_item.get("quantity", 0) or 0)
            if avail_qty < qty:
                raise MovementError(
                    400,
                    f"Insufficient Stock for Picking: Diminta {qty} pcs {mat_code}, "
                    f"tersedia hanya {avail_qty:g} pcs di slot {loc}.",
                )
            rem_qty = int(round(avail_qty - float(qty)))
            if rem_qty <= 0:
                raw_items.pop(mat_code, None)
            else:
                raw_items[mat_code] = {
                    "material_code": mat_code,
                    "material_name": str(existing_item.get("material_name") or resolved_name),
                    "quantity": rem_qty,
                    "unit_weight_kg": unit_weight_kg,
                    "weight_kg": round(rem_qty * unit_weight_kg, 3),
                    "entry_date": str(existing_item.get("entry_date") or today),
                }
            msg = (
                f"PICKING berhasil: {mat_code} - {resolved_name} "
                f"({qty} pcs = {move_weight_kg:g} kg) diambil dari slot {loc}."
            )
        else:
            raise MovementError(400, "Invalid operation type.")

        new_used_kg = round(
            sum(float(v.get("weight_kg", v.get("quantity", 0)) or 0) for v in raw_items.values()),
            3,
        )
        new_status = _compute_status(new_used_kg, max_kg)

        trans.update(
            slot_ref,
            {
                "items": raw_items,
                "used_kg": new_used_kg,
                "status": new_status,
                "updated_at": now_iso,
            },
        )
        log_payload = {
            "timestamp_iso": now_iso,
            "timestamp_display": now_disp,
            "activity_type": OP_LABEL[op],
            "quantity": int(qty),
            "unit_weight_kg": unit_weight_kg,
            "weight_kg": move_weight_kg,
            "rack_code": loc,
            "material_code": mat_code,
            "material_name": resolved_name,
            "operator_name": operator,
            "status": "Completed",
            "note": f"Via {method or 'MANUAL'} ({qty} pcs x {unit_weight_kg:g} kg)",
        }
        trans.set(log_ref, log_payload)

        cache_update["slot"] = _doc_to_slot(
            {
                **slot_data,
                "items": raw_items,
                "used_kg": new_used_kg,
                "status": new_status,
            }
        )
        cache_update["log"] = _raw_log_to_item(log_ref.id, log_payload)
        return msg

    try:
        result_msg = _txn(transaction)
    except ResourceExhausted as exc:
        raise MovementError(
            503,
            "Kuota Firestore harian sedang penuh (ResourceExhausted). Silakan coba lagi setelah kuota di-reset.",
        ) from exc

    with _CACHE_LOCK:
        if _SLOTS_CACHE is not None and "slot" in cache_update:
            _SLOTS_CACHE[loc] = cache_update["slot"]
        if _LOGS_CACHE is not None and "log" in cache_update:
            _LOGS_CACHE.insert(0, cache_update["log"])

    return result_msg


def _format_weight(weight_kg: float) -> str:
    val = round(float(weight_kg), 3)
    if float(val).is_integer():
        return f"{int(val)} kg"
    return f"{val:g} kg"


def _ensure_logs_cache() -> list[dict[str, Any]]:
    global _LOGS_CACHE, _FIRESTORE_QUOTA_EXCEEDED
    with _CACHE_LOCK:
        if _LOGS_CACHE is not None:
            return _LOGS_CACHE
        if _FIRESTORE_QUOTA_EXCEEDED:
            load_local_fallback()
            return _LOGS_CACHE or []

    try:
        db = firebase_client.get_db()
        docs = list(db.collection("activity_logs").stream())
        rows = [_raw_log_to_item(doc.id, doc.to_dict() or {}) for doc in docs]
        rows.sort(key=lambda x: (x["timestamp_iso"], str(x["id"])), reverse=True)
        with _CACHE_LOCK:
            _LOGS_CACHE = rows
            return _LOGS_CACHE
    except ResourceExhausted as exc:
        logger.warning("Firestore quota exhausted while loading activity_logs, using local fallback: %s", exc)
        _FIRESTORE_QUOTA_EXCEEDED = True
        load_local_fallback()
        return _LOGS_CACHE or []


def query_activity_logs(
    *,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    activity_type: str = "All",
    search: str = "",
    sort: str = "desc",
) -> list[dict[str, Any]]:
    all_rows = _ensure_logs_cache()
    valid_types = {"Picking", "Putting Away"}
    s_date = start_date.strip() if start_date else None
    e_date = end_date.strip() if end_date else None
    q_search = search.strip().lower() if search else ""

    rows: list[dict[str, Any]] = []
    with _CACHE_LOCK:
        snapshot = [copy.deepcopy(r) for r in all_rows]

    for r in snapshot:
        day_iso = str(r.get("timestamp_iso", ""))[:10]
        act_type = str(r.get("event_title", ""))

        if s_date and day_iso < s_date:
            continue
        if e_date and day_iso > e_date:
            continue
        if activity_type in valid_types and act_type != activity_type:
            continue

        if q_search:
            haystack = " ".join(
                [
                    act_type,
                    str(r.get("rack_code", "")),
                    str(r.get("material_code", "")),
                    str(r.get("material_name", "")),
                    str(r.get("operator", "")),
                    str(r.get("note", "")),
                ]
            ).lower()
            if q_search not in haystack:
                continue

        rows.append(r)

    rows.sort(key=lambda x: (x["timestamp_iso"], str(x["id"])), reverse=(sort != "asc"))
    return rows


def update_activity_note(log_id: str, note: str) -> bool:
    clean_note = note.strip()
    try:
        db = firebase_client.get_db()
        ref = db.collection("activity_logs").document(log_id)
        if not ref.get().exists:
            return False
        ref.update({"note": clean_note})
    except ResourceExhausted as exc:
        logger.warning("Firestore quota exhausted while updating note: %s", exc)
        return False

    with _CACHE_LOCK:
        if _LOGS_CACHE is not None:
            for item in _LOGS_CACHE:
                if str(item.get("id")) == str(log_id):
                    item["note"] = clean_note
                    break
    return True
