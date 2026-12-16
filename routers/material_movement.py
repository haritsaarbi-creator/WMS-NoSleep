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


def _resolve_material_name(material_code: str, provided_name: Optional[str]) -> str:
    mat = inventory_store.get_material_by_code(material_code)
    if mat and mat.get("name"):
        return str(mat["name"])
    clean_provided = (provided_name or "").strip()
    if clean_provided:
        return clean_provided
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
        {"full_name": "Warehouse Operator", "role": "operator", "avatar": ""},
    )
    materials = inventory_store.list_master_materials()
    return render_html(
        "material_movement.html",
        request,
        {
            "user": user,
            "active_page": "material_movement",
            "materials": materials,
            "component_to_rack": inventory_store.COMPONENT_TO_RACK,
            "rack_to_component": inventory_store.RACK_TO_COMPONENT,
            "level_max_kg": inventory_store.LEVEL_MAX_KG,
        },
    )


@router.get("/rack-detail", response_class=HTMLResponse)
async def rack_detail_page(request: Request):
    user = getattr(
        request.state,
        "user",
        {"full_name": "Warehouse Operator", "role": "operator", "avatar": ""},
    )
    return render_html(
        "rack_detail.html",
        request,
        {
            "user": user,
            "active_page": "rack_detail",
            "rack_to_component": inventory_store.RACK_TO_COMPONENT,
            "level_max_kg": inventory_store.LEVEL_MAX_KG,
        },
    )


@router.get("/api/material-movement/racks")
async def get_rack_slots(rack: str = "Rack A"):
    return {
        "rack": rack,
        "component": inventory_store.RACK_TO_COMPONENT.get(rack, ""),
        "level_max_kg": inventory_store.LEVEL_MAX_KG,
        "slots": inventory_store.list_slots(rack),
    }


@router.get("/api/material-movement/recommendation")
async def get_slot_recommendation(
    material_code: str,
    material_name: Optional[str] = None,
    quantity: int = 10,
):
    try:
        return inventory_store.recommend_putaway_slot(material_code, quantity)
    except inventory_store.MovementError as e:
        raise HTTPException(status_code=e.status, detail=e.detail)


@router.get("/api/material-movement/locate-picking")
async def locate_picking_slot(
    material_code: str,
    material_name: Optional[str] = None,
    quantity: int = 1,
):
    mat_code = material_code.strip().upper()
    master_item = inventory_store.get_material_by_code(mat_code)
    unit_weight = float((master_item or {}).get("weight_kg", 0) or 0)
    resolved_name = _resolve_material_name(mat_code, material_name)
    total_pick_kg = round(quantity * unit_weight, 3)

    candidates: list[tuple[dict[str, Any], dict[str, Any]]] = []
    for slot in inventory_store.list_slots():
        for item in slot["items"]:
            if item["material_code"] == mat_code:
                candidates.append((slot, item))

    # Urutkan FIFO (entry_date terlama dulu), lalu slot dengan stok cukup
    candidates.sort(key=lambda pair: (str(pair[1].get("entry_date", "9999-12-31")), pair[0]["slot_code"]))

    sufficient_match = next(
        ((sl, it) for sl, it in candidates if float(it["quantity"]) >= quantity),
        None,
    )

    if sufficient_match:
        slot, item = sufficient_match
        avail_pcs = int(item["quantity"]) if float(item["quantity"]).is_integer() else item["quantity"]
        avail_kg = round(float(item.get("weight_kg") or (float(item["quantity"]) * unit_weight)), 3)
        return {
            "material_code": mat_code,
            "material_name": item.get("material_name") or resolved_name,
            "located_slot": slot["slot_code"],
            "rack_label": f"{slot['rack']} ({inventory_store.RACK_TO_COMPONENT.get(slot['rack'], '')})",
            "unit_weight_kg": unit_weight,
            "total_weight_kg": total_pick_kg,
            "stock_label": f"Available: {avail_pcs} pcs ({avail_kg:g} kg)",
            "entry_label": f"FIFO Entry {item.get('entry_date', '-')}",
        }

    if candidates:
        best_slot, best_item = max(candidates, key=lambda pair: pair[1]["quantity"])
        raise HTTPException(
            status_code=400,
            detail=(
                f"Insufficient Stock for Picking: Diminta {quantity} pcs ({total_pick_kg:g} kg) {mat_code}, "
                f"tetapi stok terbanyak di 1 slot hanya {best_item['quantity']:g} pcs di {best_slot['slot_code']}."
            ),
        )

    raise HTTPException(
        status_code=404,
        detail=f"Material Not Found: {mat_code} belum memiliki stok di rak penyimpanan.",
    )


@router.post("/api/material-movement/confirm")
async def confirm_movement(request: Request, payload: MovementRequest):
    op = payload.operation_type.strip().upper()
    loc = payload.location_code.strip().upper()
    mat = payload.material_code.strip().upper()
    mat_name = _resolve_material_name(mat, payload.material_name)
    qty = payload.quantity

    user = getattr(request.state, "user", None) or {"full_name": "Warehouse Operator"}
    operator = user.get("full_name", "Warehouse Operator")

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
