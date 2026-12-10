"""
inventory_store.py
Satu-satunya tempat yang boleh mengubah dan membaca stok rak, activity logs,
dan master material melalui Cloud Firestore (Full Firebase).
Semua menu (Material Movement, Rack Detail, Home, Activity Log, Master Material)
menggunakan modul ini agar datanya selalu konsisten.
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Optional

from google.cloud import firestore

import firebase_client

OP_LABEL = {"PUTAWAY": "Putting Away", "PICKING": "Picking"}

RACKS = {"Rack A": "RA", "Rack B": "RB", "Rack C": "RC", "Rack D": "RD"}
BAYS_PER_RACK = 8
LEVELS_PER_RACK = 7
DEFAULT_SLOT_MAX_KG = 2400.0
SCANNER_MODEL = "EZCODE 1D Cable"
BARCODE_SYMBOLOGY = "Code 128 (1D)"

_INVENTORY_INITIALIZED = False
_MASTER_INITIALIZED = False

# Isi awal rak (data contoh). Hanya dipakai saat koleksi slots di Firestore masih kosong.
SAMPLE_FILLED = {
    "RA-B01-L05": ("M-01", "Fastener Bolt Set", 2400, "2026-08-15"),
    "RA-B01-L03": ("M-02", "Hydraulic Seal Kit", 2400, "2026-08-16"),
    "RA-B02-L02": ("M-03", "Aluminum Bracket", 1800, "2026-08-17"),
    "RA-B02-L06": ("M-03", "Aluminum Bracket", 1900, "2026-08-17"),
    "RA-B03-L02": ("M-07", "Chemical Degreaser", 1900, "2026-08-18"),
    "RA-B03-L03": ("M-01", "Fastener Bolt Set", 1750, "2026-08-19"),
    "RA-B03-L05": ("M-02", "Hydraulic Seal Kit", 1600, "2026-08-19"),
    "RA-B04-L02": ("M-07", "Chemical Degreaser", 1850, "2026-08-20"),
    "RA-B04-L06": ("M-03", "Aluminum Bracket", 1700, "2026-08-20"),
}

DEFAULT_MASTER_MATERIALS: list[dict[str, Any]] = [
    {
        "id": "SPR-1042",
        "code": "SPR-1042",
        "name": "Actuator Valve Assembly",
        "length_cm": 45.0,
        "width_cm": 30.0,
        "height_cm": 25.0,
        "weight_kg": 12.5,
        "aircraft_component": "Flight Control / Wing",
    },
    {
        "id": "SPR-2089",
        "code": "SPR-2089",
        "name": "Fuel Injector Nozzle",
        "length_cm": 22.0,
        "width_cm": 18.0,
        "height_cm": 15.0,
        "weight_kg": 3.2,
        "aircraft_component": "Engine / Nacelle",
    },
    {
        "id": "M-01",
        "code": "M-01",
        "name": "Fastener Bolt Set",
        "length_cm": 30.0,
        "width_cm": 20.0,
        "height_cm": 15.0,
        "weight_kg": 5.0,
        "aircraft_component": "Fuselage / Cabin",
    },
    {
        "id": "M-02",
        "code": "M-02",
        "name": "Hydraulic Seal Kit",
        "length_cm": 25.0,
        "width_cm": 20.0,
        "height_cm": 12.0,
        "weight_kg": 4.0,
        "aircraft_component": "Landing Gear",
    },
    {
        "id": "M-03",
        "code": "M-03",
        "name": "Aluminum Bracket",
        "length_cm": 40.0,
        "width_cm": 25.0,
        "height_cm": 20.0,
        "weight_kg": 8.0,
        "aircraft_component": "Flight Control / Wing",
    },
    {
        "id": "M-07",
        "code": "M-07",
        "name": "Chemical Degreaser",
        "length_cm": 35.0,
        "width_cm": 25.0,
        "height_cm": 30.0,
        "weight_kg": 10.0,
        "aircraft_component": "Engine / Nacelle",
    },
]


class MovementError(Exception):
    """Dipakai untuk melaporkan kesalahan (stok kurang, rak penuh, dst)."""

    def __init__(self, status: int, detail: str):
        super().__init__(detail)
        self.status = status
        self.detail = detail


def _compute_status(used_kg: float, max_kg: float) -> str:
    if used_kg <= 0:
        return "EMPTY"
    if used_kg >= max_kg:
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


def init_inventory(force: bool = False) -> None:
    """Memastikan 224 slot rak (Rack A-D) tersedia dan rapi di Cloud Firestore."""
    global _INVENTORY_INITIALIZED
    if _INVENTORY_INITIALIZED and not force:
        return

    db = firebase_client.get_db()
    slots_col = db.collection("slots")

    existing_docs = list(slots_col.select(["items"]).stream())
    existing_ids = {d.id for d in existing_docs}
    is_fresh_db = len(existing_ids) == 0

    expected = expected_rack_slots()
    expected_codes = {code for code, _, _, _, _ in expected}

    batch = db.batch()
    ops = 0
    now_iso = datetime.now().strftime("%Y-%m-%dT%H:%M:%S")

    for code, rack_name, bay, level, max_kg in expected:
        if code not in existing_ids:
            items_map: dict[str, Any] = {}
            used_kg = 0.0
            if is_fresh_db and code in SAMPLE_FILLED:
                m_code, m_name, qty, entry_date = SAMPLE_FILLED[code]
                items_map[m_code] = {
                    "material_code": m_code,
                    "material_name": m_name,
                    "quantity": float(qty),
                    "entry_date": entry_date,
                }
                used_kg = float(qty)

            doc_ref = slots_col.document(code)
            batch.set(
                doc_ref,
                {
                    "slot_code": code,
                    "rack": rack_name,
                    "bay": bay,
                    "level": level,
                    "max_kg": float(max_kg),
                    "used_kg": used_kg,
                    "status": _compute_status(used_kg, float(max_kg)),
                    "items": items_map,
                    "updated_at": now_iso,
                },
            )
            ops += 1
            if ops >= 400:
                batch.commit()
                batch = db.batch()
                ops = 0

    # Hapus slot usang yang bukan bagian 8x7 hanya jika kosong
    for d in existing_docs:
        if d.id not in expected_codes:
            data = d.to_dict() or {}
            items_map = data.get("items") or {}
            if not items_map:
                batch.delete(slots_col.document(d.id))
                ops += 1
                if ops >= 400:
                    batch.commit()
                    batch = db.batch()
                    ops = 0

    if ops > 0:
        batch.commit()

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
        used_kg += qty
        normalized_items.append(
            {
                "material_code": str(it.get("material_code", "")).upper(),
                "material_name": str(it.get("material_name", "")),
                "quantity": qty,
                "entry_date": str(it.get("entry_date", "-")),
            }
        )

    max_kg = float(doc_dict.get("max_kg", DEFAULT_SLOT_MAX_KG) or DEFAULT_SLOT_MAX_KG)
    return {
        "slot_code": doc_dict.get("slot_code", ""),
        "rack": doc_dict.get("rack", ""),
        "max_kg": max_kg,
        "used_kg": used_kg,
        "status": _compute_status(used_kg, max_kg),
        "items": normalized_items,
    }


def list_slots(rack: Optional[str] = None) -> list[dict[str, Any]]:
    """Daftar semua slot beserta isi, terpakai (kg), dan statusnya dari Firestore."""
    init_inventory()
    db = firebase_client.get_db()
    slots_col = db.collection("slots")

    canonical_rack = _normalize_rack_name(rack)
    if canonical_rack:
        docs = slots_col.where("rack", "==", canonical_rack).stream()
    else:
        docs = slots_col.stream()

    out = [_doc_to_slot(d.to_dict() or {}) for d in docs]
    out.sort(key=lambda x: x["slot_code"])
    return out


def slot_summary() -> dict[str, Any]:
    """Ringkasan kapasitas seluruh 224 slot untuk KPI di Home."""
    s = list_slots()
    used = sum(x["used_kg"] for x in s)
    total = sum(x["max_kg"] for x in s)
    return {
        "total_slots": len(s),
        "used_kg": used,
        "max_kg": total,
        "empty": sum(1 for x in s if x["status"] == "EMPTY"),
        "near": sum(1 for x in s if x["status"] == "NEAR_CAPACITY"),
        "full": sum(1 for x in s if x["status"] == "FULL"),
        "util_pct": round(used / total * 100, 1) if total > 0 else 0.0,
    }


def apply_movement(
    op: str,
    mat: str,
    name: str,
    qty: float,
    loc: str,
    operator: str,
    method: Optional[str] = None,
) -> str:
    """
    Mengubah stok slot DAN menulis activity_logs dalam SATU Firestore Transaction.
    Kalau validasi gagal, keduanya batal otomatis.
    """
    init_inventory()
    db = firebase_client.get_db()
    now = datetime.now()
    today = now.strftime("%Y-%m-%d")
    now_iso = now.strftime("%Y-%m-%dT%H:%M:%S")
    now_disp = now.strftime("%H:%M:%S | %d %b %Y")

    slot_ref = db.collection("slots").document(loc)
    log_ref = db.collection("activity_logs").document()
    transaction = db.transaction()

    @firestore.transactional
    def _txn(trans: firestore.Transaction) -> str:
        snap = slot_ref.get(transaction=trans)
        if not snap.exists:
            raise MovementError(404, f"Rack location '{loc}' is not registered.")

        slot_data = snap.to_dict() or {}
        max_kg = float(slot_data.get("max_kg", DEFAULT_SLOT_MAX_KG) or DEFAULT_SLOT_MAX_KG)
        raw_items = dict(slot_data.get("items") or {})
        used = sum(float(v.get("quantity", 0) or 0) for v in raw_items.values())
        existing_item = raw_items.get(mat)

        if op == "PUTAWAY":
            remaining = max_kg - used
            if qty > remaining:
                raise MovementError(
                    400,
                    f"Capacity Limit Exceeded: Cannot put away {qty:g} kg into slot {loc}. "
                    f"Remaining capacity is {remaining:g} kg (Max: {max_kg:g} kg).",
                )
            if existing_item:
                new_qty = float(existing_item.get("quantity", 0) or 0) + float(qty)
                raw_items[mat] = {
                    "material_code": mat,
                    "material_name": name,
                    "quantity": new_qty,
                    "entry_date": today,
                }
            else:
                raw_items[mat] = {
                    "material_code": mat,
                    "material_name": name,
                    "quantity": float(qty),
                    "entry_date": today,
                }
            msg = f"PUT-AWAY successful: {mat} - {name} ({qty:g} pcs) stored in slot {loc}."

        elif op == "PICKING":
            if not existing_item:
                raise MovementError(
                    400,
                    f"Insufficient Stock for Picking: Material {mat} is not stored in slot {loc}.",
                )
            avail = float(existing_item.get("quantity", 0) or 0)
            if avail < qty:
                raise MovementError(
                    400,
                    f"Insufficient Stock for Picking: Requested {qty:g} pcs of {mat}, "
                    f"but only {avail:g} pcs available at slot {loc}.",
                )
            rem_item_qty = avail - float(qty)
            if rem_item_qty <= 0:
                raw_items.pop(mat, None)
            else:
                raw_items[mat] = {
                    "material_code": mat,
                    "material_name": str(existing_item.get("material_name") or name),
                    "quantity": rem_item_qty,
                    "entry_date": str(existing_item.get("entry_date") or today),
                }
            msg = f"PICKING successful: {mat} - {name} ({qty:g} pcs) picked from slot {loc}."
        else:
            raise MovementError(400, "Invalid operation type.")

        new_used_kg = sum(float(v.get("quantity", 0) or 0) for v in raw_items.values())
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
        trans.set(
            log_ref,
            {
                "timestamp_iso": now_iso,
                "timestamp_display": now_disp,
                "activity_type": OP_LABEL[op],
                "weight_kg": float(qty),
                "rack_code": loc,
                "material_code": mat,
                "material_name": name,
                "operator_name": operator,
                "status": "Completed",
                "note": f"Via {method or 'MANUAL'}",
            },
        )
        return msg

    return _txn(transaction)


def _format_weight(weight_kg: float) -> str:
    if float(weight_kg).is_integer():
        return f"{int(weight_kg)} kg"
    return f"{weight_kg:g} kg"


def query_activity_logs(
    *,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    activity_type: str = "All",
    search: str = "",
    sort: str = "desc",
) -> list[dict[str, Any]]:
    db = firebase_client.get_db()
    docs = db.collection("activity_logs").stream()

    valid_types = {"Picking", "Putting Away"}
    s_date = start_date.strip() if start_date else None
    e_date = end_date.strip() if end_date else None
    q_search = search.strip().lower() if search else ""

    rows: list[dict[str, Any]] = []
    for doc in docs:
        r = doc.to_dict() or {}
        ts_iso = str(r.get("timestamp_iso", ""))
        day_iso = ts_iso[:10]
        act_type = str(r.get("activity_type", ""))

        if s_date and day_iso < s_date:
            continue
        if e_date and day_iso > e_date:
            continue
        if activity_type in valid_types and act_type != activity_type:
            continue

        rack_code = str(r.get("rack_code", ""))
        mat_code = str(r.get("material_code", ""))
        mat_name = str(r.get("material_name", ""))
        op_name = str(r.get("operator_name", ""))
        note = str(r.get("note", "") or "")

        if q_search:
            haystack = " ".join([act_type, rack_code, mat_code, mat_name, op_name, note]).lower()
            if q_search not in haystack:
                continue

        weight_val = float(r.get("weight_kg", 0) or 0)
        weight_str = _format_weight(weight_val)
        rows.append(
            {
                "id": doc.id,
                "timestamp_iso": ts_iso,
                "timestamp": str(r.get("timestamp_display", "")),
                "event_title": act_type,
                "placement_sub": f"({weight_str} - {rack_code})",
                "material_display": f"{mat_code} ({mat_name})",
                "material_code": mat_code,
                "material_name": mat_name,
                "weight_kg": weight_val,
                "rack_code": rack_code,
                "operator": op_name,
                "note": note,
            }
        )

    rows.sort(key=lambda x: (x["timestamp_iso"], str(x["id"])), reverse=(sort != "asc"))
    return rows


def update_activity_note(log_id: str, note: str) -> bool:
    db = firebase_client.get_db()
    ref = db.collection("activity_logs").document(log_id)
    if not ref.get().exists:
        return False
    ref.update({"note": note.strip()})
    return True


def init_master_materials(force: bool = False) -> None:
    global _MASTER_INITIALIZED
    if _MASTER_INITIALIZED and not force:
        return

    db = firebase_client.get_db()
    col = db.collection("master_materials")
    existing = list(col.select([]).stream())
    if len(existing) == 0:
        batch = db.batch()
        now_iso = datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
        for item in DEFAULT_MASTER_MATERIALS:
            doc_id = item["code"]
            batch.set(col.document(doc_id), {**item, "updated_at": now_iso})
        batch.commit()
    _MASTER_INITIALIZED = True


def list_master_materials() -> list[dict[str, Any]]:
    init_master_materials()
    db = firebase_client.get_db()
    docs = db.collection("master_materials").stream()
    items = []
    for d in docs:
        data = d.to_dict() or {}
        data.setdefault("id", d.id)
        items.append(data)
    items.sort(key=lambda x: str(x.get("updated_at", "")), reverse=True)
    return items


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
) -> dict[str, Any]:
    init_master_materials()
    db = firebase_client.get_db()
    col = db.collection("master_materials")
    clean_code = code.strip().upper()
    now_iso = datetime.now().strftime("%Y-%m-%dT%H:%M:%S")

    record = {
        "id": clean_code,
        "code": clean_code,
        "name": name.strip(),
        "length_cm": float(length_cm),
        "width_cm": float(width_cm),
        "height_cm": float(height_cm),
        "weight_kg": float(weight_kg),
        "aircraft_component": aircraft_component.strip(),
        "updated_at": now_iso,
    }

    old_id = material_id.strip().upper()
    if old_id and old_id != clean_code:
        old_ref = col.document(old_id)
        if old_ref.get().exists:
            old_ref.delete()

    col.document(clean_code).set(record)
    return record


def get_material_names_map() -> dict[str, str]:
    items = list_master_materials()
    mapping: dict[str, str] = {}
    for it in items:
        code = str(it.get("code", "")).strip().upper()
        name = str(it.get("name", "")).strip()
        if code and name:
            mapping[code] = name
    return mapping
