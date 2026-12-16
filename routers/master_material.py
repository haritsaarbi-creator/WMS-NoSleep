from __future__ import annotations

from pathlib import Path
from typing import Any, Optional

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

import inventory_store
import security

router = APIRouter()

BASE_DIR = Path(__file__).resolve().parent.parent
templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))

AIRCRAFT_COMPONENTS: list[str] = list(inventory_store.COMPONENT_TO_RACK.keys())
MOVING_CLASSES: list[str] = ["Fast", "Medium", "Slow"]


def _can_edit_master(request: Request) -> bool:
    user = getattr(request.state, "user", None) or {}
    role = security.normalize_role(user.get("role"))
    return security.can_edit(role, "master")


def _require_master_edit(request: Request) -> None:
    if not _can_edit_master(request):
        raise HTTPException(
            status_code=403,
            detail="Akses ditolak: Role Operator hanya memiliki izin View Only pada Master Material Data.",
        )


def _build_context(request: Request, error: Optional[str] = None) -> dict[str, Any]:
    return {
        "request": request,
        "active_page": "master",
        "materials": inventory_store.list_master_materials(),
        "aircraft_components": AIRCRAFT_COMPONENTS,
        "component_to_rack": inventory_store.COMPONENT_TO_RACK,
        "ref_densitas": inventory_store.REF_DENSITAS,
        "moving_classes": MOVING_CLASSES,
        "can_edit_master": _can_edit_master(request),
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
    moving_class: str = Form("Medium"),
    spesifikasi_material: str = Form(""),
):
    _require_master_edit(request)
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

    if length_cm < 0 or width_cm < 0 or height_cm < 0 or weight_kg <= 0:
        ctx = _build_context(request, error="Dimensi tidak boleh negatif dan berat satuan harus > 0 kg.")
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
        moving_class=moving_class,
        spesifikasi_material=spesifikasi_material,
    )

    return RedirectResponse(url="/master", status_code=303)


@router.api_route("/master", methods=["POST", "PUT", "PATCH", "DELETE"])
@router.api_route("/master/{subpath:path}", methods=["POST", "PUT", "PATCH", "DELETE"])
async def master_write_guard(request: Request, subpath: str = ""):
    _require_master_edit(request)
    raise HTTPException(status_code=405, detail="Method Not Allowed")
