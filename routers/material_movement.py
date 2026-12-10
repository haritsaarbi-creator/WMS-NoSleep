from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field

import inventory_store

router = APIRouter()

BASE_DIR = Path(__file__).resolve().parent.parent
templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))

FALLBACK_MATERIAL_NAMES: dict[str, str] = {
    "M-01": "Fastener Bolt Set",
    "M-02": "Hydraulic Seal Kit",
    "M-03": "Aluminum Bracket",
    "M-07": "Chemical Degreaser",
}


def _resolve_material_name(material_code: str, provided_name: Optional[str]) -> str:
    clean_provided = (provided_name or "").strip()
    if clean_provided:
        return clean_provided
    code_upper = (material_code or "").strip().upper()
    master_map = inventory_store.get_material_names_map()
    if code_upper in master_map:
        return master_map[code_upper]
    if code_upper in FALLBACK_MATERIAL_NAMES:
        return FALLBACK_MATERIAL_NAMES[code_upper]
    for slot in inventory_store.list_slots():
        for item in slot.get("items", []):
            if (item.get("material_code") or "").upper() == code_upper and item.get("material_name"):
                return str(item["material_name"])
    return "Warehouse Material"


class MovementRequest(BaseModel):
    operation_type: str = Field(..., description="PUTAWAY or PICKING")
    method_type: Optional[str] = "MANUAL_PUTAWAY"
    material_code: str = Field(..., min_length=1)
    material_name: Optional[str] = ""
    quantity: int = Field(..., gt=0)
    location_code: str = Field(..., min_length=1)


def render_html(template_name: str, request: Request, context: dict[str, Any]):
    full_context = {"request": request, **context}
    try:
        return templates.TemplateResponse(request, template_name, context=context)
    except TypeError:
        return templates.TemplateResponse(template_name, full_context)


@router.get("/scan", include_in_schema=False)
async def legacy_scan_redirect():
    return RedirectResponse(url="/material-movement", status_code=302)


@router.get("/material-movement", response_class=HTMLResponse)
async def material_movement_page(request: Request):
    user = getattr(
        request.state,
        "user",
        {"full_name": "Haritsa Arbi M", "role": "Section Head", "avatar": ""},
    )
    material_names = {**FALLBACK_MATERIAL_NAMES, **inventory_store.get_material_names_map()}
    return render_html(
        "material_movement.html",
        request,
        {
            "user": user,
            "active_page": "material_movement",
            "material_names": material_names,
        },
    )


@router.get("/rack-detail", response_class=HTMLResponse)
async def rack_detail_page(request: Request):
    user = getattr(
        request.state,
        "user",
        {"full_name": "Haritsa Arbi M", "role": "Section Head", "avatar": ""},
    )
    return render_html(
        "rack_detail.html",
        request,
        {
            "user": user,
            "active_page": "rack_detail",
        },
    )


@router.get("/api/material-movement/racks")
async def get_rack_slots(rack: str = "Rack A"):
    return {"rack": rack, "slots": inventory_store.list_slots(rack)}


@router.get("/api/material-movement/recommendation")
async def get_slot_recommendation(
    material_code: Optional[str] = None,
    material_name: Optional[str] = None,
    quantity: int = 100,
):
    code = (material_code or "M-07").strip().upper()
    resolved_name = _resolve_material_name(code, material_name)
    preferred_map = {
        "M-07": "RA-B03-L02",
        "M-01": "RA-B01-L01",
        "M-02": "RA-B02-L04",
    }
    preferred_code = preferred_map.get(code, "RA-B03-L02")

    chosen_slot: Optional[dict[str, Any]] = None
    all_slots = inventory_store.list_slots()
    slots_by_code = {sl["slot_code"]: sl for sl in all_slots}
    preferred_slot = slots_by_code.get(preferred_code)
    if preferred_slot and (preferred_slot["max_kg"] - preferred_slot["used_kg"]) >= quantity:
        chosen_slot = preferred_slot
    else:
        golden_candidates = [
            s
            for s in all_slots
            if ("-L02" in s["slot_code"] or "-L03" in s["slot_code"])
            and (s["max_kg"] - s["used_kg"]) >= quantity
        ]
        other_candidates = [
            s
            for s in all_slots
            if (s["max_kg"] - s["used_kg"]) >= quantity
        ]
        if golden_candidates:
            chosen_slot = golden_candidates[0]
        elif other_candidates:
            chosen_slot = other_candidates[0]

    if not chosen_slot:
        max_remaining = max(
            (s["max_kg"] - s["used_kg"] for s in all_slots),
            default=0,
        )
        raise HTTPException(
            status_code=400,
            detail=(
                f"Capacity Limit Exceeded: Requested quantity ({quantity} kg) exceeds the maximum "
                f"available rack slot capacity ({max_remaining} kg remaining). Please reduce the quantity."
            ),
        )

    is_golden = "-L02" in chosen_slot["slot_code"] or "-L03" in chosen_slot["slot_code"]
    zone_label = "Golden zone" if is_golden else "Standard zone"
    remaining_after = chosen_slot["max_kg"] - chosen_slot["used_kg"]

    return {
        "material_code": code,
        "material_name": resolved_name,
        "recommended_slot": chosen_slot["slot_code"],
        "zone_label": zone_label,
        "capacity_label": f"Sufficient capacity ({quantity} / {remaining_after:g} kg available)",
        "zone_class": "Class A zone",
    }


@router.get("/api/material-movement/locate-picking")
async def locate_picking_slot(
    material_code: str,
    material_name: Optional[str] = None,
    quantity: int = 1,
):
    mat = material_code.strip().upper()
    resolved_name = _resolve_material_name(mat, material_name)

    sufficient_match: Optional[tuple[dict[str, Any], dict[str, Any]]] = None
    insufficient_candidates: list[tuple[dict[str, Any], dict[str, Any]]] = []

    for slot in inventory_store.list_slots():
        for item in slot["items"]:
            if item["material_code"] == mat:
                if item["quantity"] >= quantity:
                    sufficient_match = (slot, item)
                    break
                else:
                    insufficient_candidates.append((slot, item))
        if sufficient_match:
            break

    if sufficient_match:
        slot, item = sufficient_match
        return {
            "material_code": mat,
            "material_name": item.get("material_name") or resolved_name,
            "located_slot": slot["slot_code"],
            "rack_label": slot["rack"],
            "stock_label": f"Available stock ({item['quantity']:g} pcs)",
            "entry_label": f"Entry {item.get('entry_date', '-')}",
        }

    if insufficient_candidates:
        best_slot, best_item = max(
            insufficient_candidates, key=lambda pair: pair[1]["quantity"]
        )
        raise HTTPException(
            status_code=400,
            detail=(
                f"Insufficient Stock for Picking: Requested quantity ({quantity} pcs) for {mat} "
                f"exceeds available stock in slot {best_slot['slot_code']} ({best_item['quantity']:g} pcs available). "
                f"Please adjust the picking quantity."
            ),
        )

    raise HTTPException(
        status_code=404,
        detail=f"Material Not Found: {mat} has no available stock in any storage rack.",
    )


@router.post("/api/material-movement/confirm")
async def confirm_movement(request: Request, payload: MovementRequest):
    op = payload.operation_type.strip().upper()
    loc = payload.location_code.strip().upper()
    mat = payload.material_code.strip().upper()
    mat_name = _resolve_material_name(mat, payload.material_name)
    qty = payload.quantity

    user = getattr(request.state, "user", None) or {"full_name": "Haritsa Arbi M"}
    operator = user.get("full_name", "Haritsa Arbi M")

    try:
        msg = inventory_store.apply_movement(
            op=op, mat=mat, name=mat_name, qty=qty, loc=loc,
            operator=operator, method=payload.method_type,
        )
    except inventory_store.MovementError as e:
        raise HTTPException(status_code=e.status, detail=e.detail)

    entry = {
        "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "operation_type": op,
        "method_type": payload.method_type,
        "material_code": mat,
        "material_name": mat_name,
        "quantity": qty,
        "location_code": loc,
        "operator": operator,
    }
    return {"ok": True, "message": msg, "entry": entry}
