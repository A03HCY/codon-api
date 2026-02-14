from fastapi import APIRouter, Request, Depends, status, HTTPException
from fastapi.templating import Jinja2Templates
from fastapi.responses import HTMLResponse, RedirectResponse
from model import Account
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

@router.get("/console", response_class=HTMLResponse)
async def admin_console(request: Request, user: Account = Depends(get_current_user_from_cookie)):
    """Admin Console"""
    if not user:
        return RedirectResponse(url="/auth", status_code=status.HTTP_302_FOUND)
    
    if user.role != "admin":
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Access denied: Admin privileges required")
        
    return templates.TemplateResponse("console.html", {"request": request, "user": user})
