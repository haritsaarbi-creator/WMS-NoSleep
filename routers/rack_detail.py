from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Optional

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates

import barcode_1d
import inventory_store

router = APIRouter()

BASE_DIR = Path(__file__).resolve().parent.parent
templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))

_SLOT_RE = re.compile(r"^[A-Z]+-B(\d+)-L(\d+)$")


def _parse_bay_level(slot_code: str) -> tuple[int, int]:
    match = _SLOT_RE.match((slot_code or "").strip().upper())
    if not match:
        return (0, 0)
    return (int(match.group(1)), int(match.group(2)))


def _zone_label(level: int) -> str:
    if level in (2, 3):
        return "Golden Zone"
    if level == 1:
        return "Floor / Heavy Zone"
    return "Upper Reserve Zone"


def _build_barcode_items(rack: Optional[str] = None) -> list[dict[str, Any]]:
    inventory_store.init_inventory()
    slots = inventory_store.list_slots(rack=rack)
    items: list[dict[str, Any]] = []
    for s in slots:
        bay, level = _parse_bay_level(s["slot_code"])
        items.append(
            {
                "slot_code": s["slot_code"],
                "rack": s["rack"],
                "bay": bay,
                "level": level,
                "bay_label": f"Bay {bay:02d}",
                "level_label": f"Level {level:02d}",
                "zone_label": _zone_label(level),
                "max_kg": s["max_kg"],
                "used_kg": s["used_kg"],
                "status": s["status"],
                "svg": barcode_1d.render_code128_svg(s["slot_code"]),
            }
        )
    return items


@router.get("/rack-barcodes", response_class=HTMLResponse)
async def rack_barcodes_page(request: Request, rack: Optional[str] = Query(default=None)):
    user = getattr(
        request.state,
        "user",
        {"full_name": "Haritsa Arbi M", "role": "Section Head", "avatar": ""},
    )
    items = _build_barcode_items(rack=rack)
    rack_counts = {
        rack_name: sum(1 for it in items if it["rack"] == rack_name)
        for rack_name in inventory_store.RACKS.keys()
    }
    return templates.TemplateResponse(
        request=request,
        name="rack_barcodes.html",
        context={
            "user": user,
            "active_page": "rack_barcodes",
            "barcodes": items,
            "total_barcodes": len(items),
            "rack_counts": rack_counts,
            "scanner_model": inventory_store.SCANNER_MODEL,
            "symbology": inventory_store.BARCODE_SYMBOLOGY,
            "bays_per_rack": inventory_store.BAYS_PER_RACK,
            "levels_per_rack": inventory_store.LEVELS_PER_RACK,
            "selected_rack": rack or "ALL",
        },
    )


@router.get("/api/rack-barcodes")
async def api_list_rack_barcodes(rack: Optional[str] = Query(default=None)):
    items = _build_barcode_items(rack=rack)
    return {
        "scanner_model": inventory_store.SCANNER_MODEL,
        "symbology": inventory_store.BARCODE_SYMBOLOGY,
        "total": len(items),
        "bays_per_rack": inventory_store.BAYS_PER_RACK,
        "levels_per_rack": inventory_store.LEVELS_PER_RACK,
        "barcodes": items,
    }


@router.get("/api/rack-barcodes/lookup")
async def api_lookup_rack_barcode(code: str = Query(..., min_length=1)):
    clean = re.sub(r"[\x00-\x1f\x7f]+", "", code).strip().upper()
    if not clean:
        raise HTTPException(status_code=400, detail="Barcode slot cannot be empty.")

    inventory_store.init_inventory()
    for s in inventory_store.list_slots():
        if s["slot_code"].upper() == clean:
            bay, level = _parse_bay_level(s["slot_code"])
            return {
                "ok": True,
                "scanner_model": inventory_store.SCANNER_MODEL,
                "slot": {
                    **s,
                    "bay": bay,
                    "level": level,
                    "bay_label": f"Bay {bay:02d}",
                    "level_label": f"Level {level:02d}",
                    "zone_label": _zone_label(level),
                },
            }

    raise HTTPException(
        status_code=404,
        detail=f"Slot barcode '{clean}' is not registered among the 224 warehouse rack slots.",
    )
