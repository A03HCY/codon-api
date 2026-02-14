from fastapi import APIRouter, Request, Depends, status, HTTPException
from fastapi.templating import Jinja2Templates
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import Session, select
from typing import List, Dict, Any

from model import Account, ModelRate, ModelSeries, get_async_session
from routers.auth import get_current_user_from_cookie

router = APIRouter()
templates = Jinja2Templates(directory="templates")

@router.get("/", response_class=HTMLResponse)
async def read_root(request: Request, user: Account = Depends(get_current_user_from_cookie)):
    """Landing Page"""
    return templates.TemplateResponse("index.html", {"request": request, "user": user})

@router.get("/auth", response_class=HTMLResponse)
async def auth_page(request: Request, user: Account = Depends(get_current_user_from_cookie)):
    """Login / Register Page"""
    if user:
        return RedirectResponse(url="/dashboard", status_code=status.HTTP_302_FOUND)
    return templates.TemplateResponse("auth.html", {"request": request})

@router.get("/dashboard", response_class=HTMLResponse)
async def dashboard_page(request: Request, user: Account = Depends(get_current_user_from_cookie)):
    """User Dashboard"""
    if not user:
        return RedirectResponse(url="/auth", status_code=status.HTTP_302_FOUND)
    return templates.TemplateResponse("dashboard.html", {"request": request, "user": user})

@router.get("/pricing", response_class=HTMLResponse)
async def pricing_page(request: Request, user: Account = Depends(get_current_user_from_cookie)):
    """Pricing Page"""
    return templates.TemplateResponse("pricing.html", {"request": request, "user": user})

@router.get("/console", response_class=HTMLResponse)
async def admin_console(request: Request, user: Account = Depends(get_current_user_from_cookie)):
    """Admin Console"""
    if not user:
        return RedirectResponse(url="/auth", status_code=status.HTTP_302_FOUND)
    
    if user.role != "admin":
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Access denied: Admin privileges required")
        
    return templates.TemplateResponse("console.html", {"request": request, "user": user})

@router.get("/api/pricing")
async def get_public_pricing(session: AsyncSession = Depends(get_async_session)):
    """Public API to get pricing information grouped by series"""
    # Get all series
    result_series = await session.execute(select(ModelSeries))
    series_list = result_series.scalars().all()
    
    # Get all rates
    result_rates = await session.execute(select(ModelRate))
    rates = result_rates.scalars().all()
    
    # Group rates by series_id
    series_map: Dict[int, Dict[str, Any]] = {
        s.id: {
            "id": s.id,
            "name": s.name,
            "icon": s.icon_path,
            "description": s.description,
            "rates": []
        } for s in series_list
    }
    
    # Add a "General" group for rates without series
    general_series = {
        "id": None,
        "name": "通用模型",
        "icon": None,
        "description": "适用于一般用途的标准模型。",
        "rates": []
    }
    
    for rate in rates:
        rate_data = {
            "model_id": rate.model_id,
            "input_rate": rate.input_rate,
            "output_rate": rate.output_rate,
            "description": rate.description
        }
        
        if rate.series_id and rate.series_id in series_map:
            series_map[rate.series_id]["rates"].append(rate_data)
        else:
            general_series["rates"].append(rate_data)
            
    # Construct result list
    result = list(series_map.values())
    if general_series["rates"]:
        result.append(general_series)
        
    return result
