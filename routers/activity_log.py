from __future__ import annotations

from datetime import date, datetime
from io import BytesIO
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, Form, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, StreamingResponse
from fastapi.templating import Jinja2Templates
import openpyxl
from openpyxl.styles import Alignment, Font, PatternFill

import inventory_store
import security

router = APIRouter()

BASE_DIR = Path(__file__).resolve().parent.parent
templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))


def _require_activity_log_access(request: Request) -> None:
    user = getattr(request.state, "user", None) or {}
    role = security.normalize_role(user.get("role"))
    if not security.can_access(role, "activity_log"):
        raise HTTPException(
            status_code=403,
            detail="Akses ditolak: menu Activity Log hanya tersedia untuk Leader dan Supervisor.",
        )


@router.get("/activity-log", response_class=HTMLResponse)
async def activity_log_page(request: Request):
    _require_activity_log_access(request)
    current_user = getattr(request.state, "user", None) or {
        "full_name": "Warehouse Leader",
        "role": "leader",
    }
    ctx = {
        "request": request,
        "active_page": "activity_log",
        "user": current_user,
        "today_iso": date.today().isoformat(),
    }
    return templates.TemplateResponse(
        request=request,
        name="activity_log.html",
        context=ctx,
    )


@router.get("/api/activity-log")
async def api_activity_log(
    request: Request,
    start_date: Optional[str] = Query(default=None),
    end_date: Optional[str] = Query(default=None),
    activity_type: str = Query(default="All"),
    search: str = Query(default=""),
    sort: str = Query(default="desc"),
):
    _require_activity_log_access(request)
    items = inventory_store.query_activity_logs(
        start_date=start_date,
        end_date=end_date,
        activity_type=activity_type,
        search=search,
        sort=sort,
    )
    return JSONResponse({"items": items, "total": len(items)})


@router.post("/api/activity-log/{log_id}/note")
async def update_activity_note(request: Request, log_id: str, note: str = Form("")):
    _require_activity_log_access(request)
    clean_note = note.strip()
    ok = inventory_store.update_activity_note(log_id, clean_note)
    if not ok:
        return JSONResponse({"ok": False, "error": "Log entry not found."}, status_code=404)
    return JSONResponse({"ok": True, "id": log_id, "note": clean_note})


@router.get("/api/activity-log/export")
async def export_activity_log_excel(
    request: Request,
    start_date: Optional[str] = Query(default=None),
    end_date: Optional[str] = Query(default=None),
    activity_type: str = Query(default="All"),
    search: str = Query(default=""),
    sort: str = Query(default="desc"),
):
    _require_activity_log_access(request)
    items = inventory_store.query_activity_logs(
        start_date=start_date,
        end_date=end_date,
        activity_type=activity_type,
        search=search,
        sort=sort,
    )

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Activity Log"

    headers = [
        "Timestamp",
        "Event",
        "Placement Details",
        "Material Code / Name",
        "Operator",
        "Note",
    ]
    header_fill = PatternFill(start_color="1E293B", end_color="1E293B", fill_type="solid")
    header_font = Font(color="FFFFFF", bold=True, size=10)

    ws.append(headers)
    for col_idx in range(1, len(headers) + 1):
        cell = ws.cell(row=1, column=col_idx)
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(vertical="center", horizontal="left")
    ws.row_dimensions[1].height = 24

    for item in items:
        ws.append(
            [
                item["timestamp"],
                item["event_title"],
                item["placement_sub"],
                item["material_display"],
                item["operator"],
                item["note"],
            ]
        )

    col_widths = {
        "A": 24,
        "B": 16,
        "C": 24,
        "D": 36,
        "E": 20,
        "F": 38,
    }
    for col_letter, width in col_widths.items():
        ws.column_dimensions[col_letter].width = width

    ws.freeze_panes = "A2"

    buf = BytesIO()
    wb.save(buf)
    buf.seek(0)

    stamp = datetime.now().strftime("%Y%m%d_%H%M")
    filename = f"activity_log_{stamp}.xlsx"
    return StreamingResponse(
        buf,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f"attachment; filename={filename}"},
    )
