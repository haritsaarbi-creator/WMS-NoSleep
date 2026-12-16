from __future__ import annotations

from datetime import datetime
from io import BytesIO
from pathlib import Path
from typing import Any, Optional

import numpy as np
import pandas as pd
from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, StreamingResponse
from fastapi.templating import Jinja2Templates

import firebase_client
import security

router = APIRouter()

BASE_DIR = Path(__file__).resolve().parent.parent
templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))

MIN_PERIODS: dict[str, int] = {
    "sma": 6,
    "linier": 12,
    "holt_winters": 24,
}

METHOD_LABELS: dict[str, str] = {
    "sma": "Moving Average",
    "linier": "Linear Regression",
    "holt_winters": "Holt-Winters",
}


_FORECAST_CACHE: dict[str, dict[str, Any]] = {}


def _require_forecasting_access(request: Request) -> None:
    user = getattr(request.state, "user", None) or {}
    role = security.normalize_role(user.get("role"))
    if not security.can_access(role, "forecasting"):
        raise HTTPException(
            status_code=403,
            detail="Akses ditolak: menu Outbound Forecasting hanya tersedia untuk Leader dan Supervisor.",
        )


def _forecast_doc_id(request: Request) -> str:
    user = getattr(request.state, "user", None) or {}
    uid = str(user.get("uid") or "").strip()
    return uid if uid else "latest"


def _save_forecast_to_firestore(doc_id: str, model_name: str, export_rows: list[dict[str, Any]]) -> None:
    payload = {
        "model_name": model_name,
        "rows": export_rows,
        "updated_at": datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
    }
    _FORECAST_CACHE[doc_id] = payload
    try:
        db = firebase_client.get_db()
        db.collection("forecasts").document(doc_id).set(payload)
    except Exception:
        pass


def _clear_forecast_in_firestore(doc_id: str) -> None:
    _FORECAST_CACHE.pop(doc_id, None)
    try:
        db = firebase_client.get_db()
        ref = db.collection("forecasts").document(doc_id)
        if ref.get().exists:
            ref.delete()
    except Exception:
        pass


def _load_forecast_from_firestore(doc_id: str) -> Optional[dict[str, Any]]:
    if doc_id in _FORECAST_CACHE:
        return _FORECAST_CACHE[doc_id]
    try:
        db = firebase_client.get_db()
        snap = db.collection("forecasts").document(doc_id).get()
        if snap.exists:
            data = snap.to_dict()
            if data:
                _FORECAST_CACHE[doc_id] = data
            return data
    except Exception:
        pass
    return None


def _parse_uploaded_dataset(file_bytes: bytes, filename: str) -> tuple[list[str], np.ndarray]:
    lower_name = (filename or "").lower()
    if lower_name.endswith(".csv"):
        df = pd.read_csv(BytesIO(file_bytes))
    elif lower_name.endswith(".xlsx") or lower_name.endswith(".xls"):
        df = pd.read_excel(BytesIO(file_bytes), engine="openpyxl")
    else:
        raise ValueError("Unsupported file format. Please upload a .xlsx or .csv file.")

    if df is None or df.empty or df.shape[1] < 2:
        raise ValueError("The file must contain at least 2 columns: Column 1 (Period/Month) and Column 2 (Actual Demand).")

    cleaned = df.iloc[:, :2].copy()
    cleaned.columns = ["period", "actual"]
    cleaned["actual"] = pd.to_numeric(cleaned["actual"], errors="coerce")
    cleaned = cleaned.dropna(subset=["actual"]).reset_index(drop=True)

    if cleaned.empty:
        raise ValueError("No valid numeric data found in the actual demand column.")

    periods = [
        str(val).strip() if pd.notna(val) and str(val).strip() != "" else f"Period {idx + 1}"
        for idx, val in enumerate(cleaned["period"])
    ]
    actuals = cleaned["actual"].to_numpy(dtype=float)
    return periods, actuals


def _safe_mape(actuals: np.ndarray, fitted: np.ndarray) -> float:
    mask = actuals != 0
    if not np.any(mask):
        return 0.0
    ape = np.abs((actuals[mask] - fitted[mask]) / actuals[mask]) * 100.0
    return float(np.mean(ape))


def _future_labels(periods: list[str], steps: int) -> list[str]:
    return [f"Period +{i + 1}" for i in range(steps)]


def _calc_sma(y: np.ndarray, future_steps: int = 3, window: int = 3) -> tuple[np.ndarray, np.ndarray, str]:
    series = pd.Series(y)
    fitted = series.shift(1).rolling(window=window, min_periods=1).mean().to_numpy(dtype=float)
    fitted[0] = y[0]
    last_val = float(np.mean(y[-window:]))
    forecasts = np.repeat(last_val, future_steps)
    return fitted, forecasts, "Moving Average"


def _calc_linear(y: np.ndarray, future_steps: int = 6) -> tuple[np.ndarray, np.ndarray, str]:
    x = np.arange(len(y), dtype=float)
    slope, intercept = np.polyfit(x, y, 1)
    fitted = intercept + slope * x
    future_x = np.arange(len(y), len(y) + future_steps, dtype=float)
    forecasts = np.maximum(0.0, intercept + slope * future_x)
    return fitted, forecasts, "Linear Regression"


def _calc_holt_winters(y: np.ndarray, future_steps: int = 12, season_len: int = 12) -> tuple[np.ndarray, np.ndarray, str]:
    y_use = y[-(season_len * 2) :] if len(y) > season_len * 2 else y
    n = len(y_use)

    alpha = 0.3
    beta = 0.1
    gamma = 0.2

    season_1 = y_use[:season_len]
    season_2 = y_use[season_len : season_len * 2]
    season_1_mean = float(np.mean(season_1))
    season_2_mean = float(np.mean(season_2))

    level = season_2_mean
    trend = (season_2_mean - season_1_mean) / season_len
    seasonals = [float(val - season_1_mean) for val in season_1]

    fitted_list: list[float] = []
    for t in range(n):
        s_idx = t % season_len
        if t == 0:
            fitted_list.append(float(y_use[0]))
            continue
        prev_level = level
        prev_trend = trend
        prev_season = seasonals[s_idx]

        pred_t = prev_level + prev_trend + prev_season
        fitted_list.append(max(0.0, float(pred_t)))

        val = float(y_use[t])
        level = alpha * (val - prev_season) + (1.0 - alpha) * (prev_level + prev_trend)
        trend = beta * (level - prev_level) + (1.0 - beta) * prev_trend
        seasonals[s_idx] = gamma * (val - level) + (1.0 - gamma) * prev_season

    forecasts_list: list[float] = []
    for h in range(1, future_steps + 1):
        s_idx = (n + h - 1) % season_len
        fc = level + h * trend + seasonals[s_idx]
        forecasts_list.append(max(0.0, float(fc)))

    return np.array(fitted_list, dtype=float), np.array(forecasts_list, dtype=float), "Holt-Winters"


def _build_context(
    request: Request,
    *,
    selected_method: str = "sma",
    error: Optional[str] = None,
    has_data: bool = False,
    kpi: Optional[dict[str, Any]] = None,
    predictions: Optional[list[dict[str, Any]]] = None,
    chart_data: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    return {
        "request": request,
        "active_page": "forecasting",
        "selected_method": selected_method,
        "error": error,
        "data": has_data,
        "kpi": kpi,
        "predictions": predictions or [],
        "chart_data": chart_data,
    }


@router.get("/forecasting", response_class=HTMLResponse)
async def forecasting_page(request: Request):
    _require_forecasting_access(request)
    ctx = _build_context(request, selected_method="sma", error=None, has_data=False)
    return templates.TemplateResponse(request=request, name="forecasting.html", context=ctx)


@router.post("/forecasting", response_class=HTMLResponse)
async def forecasting_process(
    request: Request,
    file: UploadFile = File(...),
    method: str = Form("sma"),
):
    _require_forecasting_access(request)
    chosen_method = method if method in MIN_PERIODS else "sma"
    min_required = MIN_PERIODS[chosen_method]
    method_label = METHOD_LABELS[chosen_method]
    doc_id = _forecast_doc_id(request)

    try:
        file_bytes = await file.read()
        if not file_bytes:
            _clear_forecast_in_firestore(doc_id)
            ctx = _build_context(
                request,
                selected_method=chosen_method,
                error="Minimum historical period requirement not met (uploaded file is empty).",
                has_data=False,
            )
            return templates.TemplateResponse(request=request, name="forecasting.html", context=ctx)

        periods, actuals = _parse_uploaded_dataset(file_bytes, file.filename or "")
        actual_count = len(actuals)

        if actual_count < min_required:
            _clear_forecast_in_firestore(doc_id)
            ctx = _build_context(
                request,
                selected_method=chosen_method,
                error=(
                    f"Minimum historical period requirement not met: {method_label} "
                    f"requires at least {min_required} months of historical data, whereas the uploaded file "
                    f"only contains {actual_count} months/periods. File was not processed."
                ),
                has_data=False,
            )
            return templates.TemplateResponse(request=request, name="forecasting.html", context=ctx)

        if chosen_method == "sma":
            fitted, forecasts, model_name = _calc_sma(actuals, future_steps=3, window=3)
        elif chosen_method == "linier":
            fitted, forecasts, model_name = _calc_linear(actuals, future_steps=6)
        else:
            fitted, forecasts, model_name = _calc_holt_winters(actuals, future_steps=12, season_len=12)

        mape_val = _safe_mape(actuals, fitted)
        hist_mean = float(np.mean(actuals))
        threshold = hist_mean * 1.2

        peak_vol = int(round(float(np.max(forecasts)))) if len(forecasts) > 0 else 0
        has_high_volume = bool(np.any(forecasts > threshold)) if len(forecasts) > 0 else False

        kpi = {
            "model": model_name,
            "mape": f"{mape_val:.1f}%",
            "peak_volume": f"{peak_vol:,}",
            "risk": "High Volume" if has_high_volume else "Normal Capacity",
            "risk_color": "rose" if has_high_volume else "emerald",
        }

        future_labels = _future_labels(periods, len(forecasts))
        predictions: list[dict[str, Any]] = []
        export_rows: list[dict[str, Any]] = []

        for label, fc_val in zip(future_labels, forecasts):
            fc_int = int(round(float(fc_val)))
            is_high = float(fc_val) > threshold
            status_text = "High Volume" if is_high else "Normal"
            status_color = "rose" if is_high else "emerald"

            predictions.append(
                {
                    "period": label,
                    "historical": "-",
                    "forecast": f"{fc_int:,} units",
                    "status": status_text,
                    "status_color": status_color,
                }
            )
            export_rows.append(
                {
                    "Month / Year": label,
                    "Historical Units": None,
                    "Forecasted Volume (Units)": fc_int,
                    "Status Flag": status_text,
                }
            )

        _save_forecast_to_firestore(doc_id, model_name, export_rows)

        actual_chart_vals: list[Optional[float]] = [round(float(v), 2) for v in actuals] + [None] * len(forecasts)
        forecast_chart_vals: list[Optional[float]] = [None] * (len(actuals) - 1) + [
            round(float(actuals[-1]), 2)
        ] + [round(float(v), 2) for v in forecasts]

        chart_data = {
            "labels": periods + future_labels,
            "actuals": actual_chart_vals,
            "forecast": forecast_chart_vals,
        }

        ctx = _build_context(
            request,
            selected_method=chosen_method,
            error=None,
            has_data=True,
            kpi=kpi,
            predictions=predictions,
            chart_data=chart_data,
        )
        return templates.TemplateResponse(request=request, name="forecasting.html", context=ctx)

    except ValueError as exc:
        _clear_forecast_in_firestore(doc_id)
        ctx = _build_context(
            request,
            selected_method=chosen_method,
            error=str(exc),
            has_data=False,
        )
        return templates.TemplateResponse(request=request, name="forecasting.html", context=ctx)
    except Exception as exc:
        _clear_forecast_in_firestore(doc_id)
        ctx = _build_context(
            request,
            selected_method=chosen_method,
            error=f"Failed to process file: {exc}",
            has_data=False,
        )
        return templates.TemplateResponse(request=request, name="forecasting.html", context=ctx)


@router.get("/forecasting/download")
async def download_forecast_excel(request: Request):
    _require_forecasting_access(request)
    doc_id = _forecast_doc_id(request)
    saved = _load_forecast_from_firestore(doc_id)
    rows = (saved or {}).get("rows") or []
    model_name = (saved or {}).get("model_name") or "Forecasting"

    if not rows:
        return StreamingResponse(
            BytesIO(b"No forecast output data available for download."),
            media_type="text/plain; charset=utf-8",
            status_code=400,
            headers={"Content-Disposition": "attachment; filename=forecast_empty.txt"},
        )

    df = pd.DataFrame(rows)
    output = BytesIO()
    with pd.ExcelWriter(output, engine="openpyxl") as writer:
        df.to_excel(writer, index=False, sheet_name="Forecast Output")
    output.seek(0)

    safe_slug = model_name.lower().replace(" ", "_")
    filename = f"forecast_{safe_slug}.xlsx"
    return StreamingResponse(
        output,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f"attachment; filename={filename}"},
    )
