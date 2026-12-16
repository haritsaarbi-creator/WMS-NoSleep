from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.templating import Jinja2Templates

import inventory_store
import security

router = APIRouter()

BASE_DIR = Path(__file__).resolve().parent.parent
templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))


def _build_overview(days: int = 7) -> dict[str, Any]:
    safe_days = days if days in {7, 14, 30} else 7
    today_obj = date.today()
    today_iso = today_obj.isoformat()
    start_window_iso = (today_obj - timedelta(days=safe_days - 1)).isoformat()

    all_logs = inventory_store.query_activity_logs(sort="desc")

    today_put = 0
    today_pick = 0
    put_map: dict[str, int] = {}
    pick_map: dict[str, int] = {}

    for row in all_logs:
        day_iso = str(row.get("timestamp_iso", ""))[:10]
        act = row.get("event_title")
        if day_iso == today_iso:
            if act == "Putting Away":
                today_put += 1
            elif act == "Picking":
                today_pick += 1

        if day_iso >= start_window_iso:
            if act == "Putting Away":
                put_map[day_iso] = put_map.get(day_iso, 0) + 1
            elif act == "Picking":
                pick_map[day_iso] = pick_map.get(day_iso, 0) + 1

    rs = inventory_store.slot_summary()
    empty_slots = rs["empty"]
    near_capacity_slots = rs["near"]
    full_slots = rs["full"]
    total_slots = rs["total_slots"]
    rack_util_pct = rs["util_pct"]

    labels: list[str] = []
    putting_series: list[int] = []
    picking_series: list[int] = []

    for i in range(safe_days - 1, -1, -1):
        d_obj = today_obj - timedelta(days=i)
        d_iso = d_obj.isoformat()
        labels.append(d_obj.strftime("%d %b"))
        putting_series.append(put_map.get(d_iso, 0))
        picking_series.append(pick_map.get(d_iso, 0))

    recent_items: list[dict[str, Any]] = []
    for rr in all_logs[:5]:
        recent_items.append(
            {
                "id": rr["id"],
                "timestamp": rr["timestamp"],
                "event_title": rr["event_title"],
                "placement_sub": rr["placement_sub"],
                "material_display": rr["material_display"],
                "operator": rr["operator"],
                "note": rr["note"] or "-",
            }
        )

    return {
        "days": safe_days,
        "kpis": {
            "putting_today": today_put,
            "picking_today": today_pick,
            "available_slots": empty_slots,
            "total_slots": total_slots,
            "rack_utilization_pct": rack_util_pct,
        },
        "throughput": {
            "labels": labels,
            "putting_away": putting_series,
            "picking": picking_series,
        },
        "rack_capacity_summary": {
            "Empty": empty_slots,
            "Near Capacity": near_capacity_slots,
            "Full": full_slots,
        },
        "recent_activities": recent_items,
    }


@router.get("/", response_class=HTMLResponse)
async def root_home_page(request: Request):
    return await home_page(request)


@router.get("/home", response_class=HTMLResponse)
async def home_page(request: Request):
    current_user = getattr(request.state, "user", None) or {
        "full_name": "Warehouse Operator",
        "role": "operator",
    }
    role = security.normalize_role(current_user.get("role"))
    overview = _build_overview(days=7)
    ctx = {
        "request": request,
        "active_page": "home",
        "user": current_user,
        "can_view_activity_log": security.can_access(role, "activity_log"),
        "overview": overview,
    }
    return templates.TemplateResponse(
        request=request,
        name="home.html",
        context=ctx,
    )


@router.get("/api/home/overview")
async def api_home_overview(days: int = Query(default=7)):
    return JSONResponse(_build_overview(days=days))
