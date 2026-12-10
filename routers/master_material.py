from __future__ import annotations

from pathlib import Path
from typing import Any, Optional

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

import inventory_store

router = APIRouter()

BASE_DIR = Path(__file__).resolve().parent.parent
templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))

AIRCRAFT_COMPONENTS: list[str] = [
    "Flight Control / Wing",
    "Engine / Nacelle",
    "Landing Gear",
    "Avionics / Electrical",
    "Fuselage / Cabin",
]


def _build_context(request: Request, error: Optional[str] = None) -> dict[str, Any]:
    return {
        "request": request,
        "active_page": "master",
        "materials": inventory_store.list_master_materials(),
        "aircraft_components": AIRCRAFT_COMPONENTS,
        "error": error,
    }


@router.get("/master", response_class=HTMLResponse)
async def master_material_page(request: Request):
    return templates.TemplateResponse(
        request=request,
        name="master_material.html",
        context=_build_context(request),
    )


@router.post("/master/save")
async def save_material(
    request: Request,
    material_id: str = Form(""),
    code: str = Form(...),
    name: str = Form(...),
    length_cm: float = Form(...),
    width_cm: float = Form(...),
    height_cm: float = Form(...),
    weight_kg: float = Form(...),
    aircraft_component: str = Form(...),
):
    clean_code = code.strip().upper()
    clean_name = name.strip()
    clean_comp = aircraft_component.strip()

    if not clean_code or not clean_name or not clean_comp:
        ctx = _build_context(request, error="SKU Code, Material Name, dan Aircraft Component wajib diisi.")
        return templates.TemplateResponse(
            request=request,
            name="master_material.html",
            context=ctx,
            status_code=400,
        )

    if length_cm < 0 or width_cm < 0 or height_cm < 0 or weight_kg < 0:
        ctx = _build_context(request, error="Nilai dimensi (P, L, T) dan berat tidak boleh negatif.")
        return templates.TemplateResponse(
            request=request,
            name="master_material.html",
            context=ctx,
            status_code=400,
        )

    inventory_store.save_master_material(
        material_id=material_id,
        code=clean_code,
        name=clean_name,
        length_cm=length_cm,
        width_cm=width_cm,
        height_cm=height_cm,
        weight_kg=weight_kg,
        aircraft_component=clean_comp,
    )

    return RedirectResponse(url="/master", status_code=303)
