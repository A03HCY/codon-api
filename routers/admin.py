from typing import List, Optional
from decimal import Decimal
import shutil
import uuid
import secrets
import string
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, status, Query, UploadFile, File
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import func
from sqlmodel import select, delete, col

from model import Account, Key, Log, Channel, ChannelModel, ModelSeries, ModelRate, RechargeRecord, RedemptionCode, get_async_session
from routers.auth import get_current_user_from_cookie

router = APIRouter()

# --- Dependencies ---

async def get_current_admin_user(
    user: Account = Depends(get_current_user_from_cookie)
):
    if not user or user.role != "admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, 
            detail="需要管理员权限"
        )
    return user

# --- Models ---

class PaginatedResponse(BaseModel):
    items: List[dict]
    total: int
    page: int
    limit: int

class UserResponse(BaseModel):
    id: int
    name: str
    balance: float
    is_active: bool
    role: str

class CreateUserRequest(BaseModel):
    name: str
    password: str
    balance: Decimal = Decimal(0)

class UpdateStatusRequest(BaseModel):
    is_active: bool

class UpdateBalanceRequest(BaseModel):
    amount: Decimal # 正数充值，负数扣费

# Series Models
class SeriesCreate(BaseModel):
    name: str
    description: Optional[str] = None
    icon_path: Optional[str] = None

class SeriesUpdate(BaseModel):
    name: Optional[str] = None
    description: Optional[str] = None
    icon_path: Optional[str] = None

# Channel Models
class ChannelCreate(BaseModel):
    name: str
    base_url: str
    api_key: str
    priority: int = 1
    is_active: bool = True

class ChannelUpdate(BaseModel):
    name: Optional[str] = None
    base_url: Optional[str] = None
    api_key: Optional[str] = None
    priority: Optional[int] = None
    is_active: Optional[bool] = None

# ChannelModel Models
class ChannelModelCreate(BaseModel):
    channel_id: int
    model_id: str
    upstream_model_id: str
    cost_input_rate: Decimal = Decimal(0)
    cost_output_rate: Decimal = Decimal(0)
    rate_multiplier: Decimal = Decimal(1)
    is_active: bool = True

class ChannelModelUpdate(BaseModel):
    model_id: Optional[str] = None
    upstream_model_id: Optional[str] = None
    cost_input_rate: Optional[Decimal] = None
    cost_output_rate: Optional[Decimal] = None
    rate_multiplier: Optional[Decimal] = None
    is_active: Optional[bool] = None

# ModelRate Models
class ModelRateCreate(BaseModel):
    model_id: str
    input_rate: Decimal
    output_rate: Decimal
    description: Optional[str] = None
    is_active: bool = True
    series_id: Optional[int] = None

class ModelRateUpdate(BaseModel):
    input_rate: Optional[Decimal] = None
    output_rate: Optional[Decimal] = None
    description: Optional[str] = None
    is_active: Optional[bool] = None
    series_id: Optional[int] = None

# Redemption Codes
class GenerateCodeRequest(BaseModel):
    count: int = Query(..., ge=1, le=1000)
    amount: Decimal = Query(..., gt=0)

# --- Routes ---

# Uploads
@router.post("/upload/icon")
async def upload_icon(
    file: UploadFile = File(...),
    admin: Account = Depends(get_current_admin_user)
):
    upload_dir = Path("static/uploads/icons")
    upload_dir.mkdir(parents=True, exist_ok=True)
    
    file_ext = Path(file.filename).suffix
    if not file_ext:
        file_ext = ".png" # Default to png if no extension
        
    new_filename = f"{uuid.uuid4()}{file_ext}"
    file_path = upload_dir / new_filename
    
    with open(file_path, "wb") as buffer:
        shutil.copyfileobj(file.file, buffer)
        
    return {"url": f"/static/uploads/icons/{new_filename}"}

# Users
@router.get("/users", response_model=PaginatedResponse)
async def list_users(
    page: int = Query(1, ge=1),
    limit: int = Query(10, ge=1, le=100),
    search: Optional[str] = None,
    session: AsyncSession = Depends(get_async_session),
    admin: Account = Depends(get_current_admin_user)
):
    offset = (page - 1) * limit
    statement = select(Account)
    
    if search:
        if search.isdigit():
            statement = statement.where(Account.id == int(search))
        else:
            statement = statement.where(col(Account.name).contains(search))
    
    # Count total
    count_stmt = select(func.count()).select_from(statement.subquery())
    total_result = await session.execute(count_stmt)
    total = total_result.scalar() or 0
    
    # Get items
    statement = statement.offset(offset).limit(limit)
    result = await session.execute(statement)
    users = result.scalars().all()
    
    users_list = [
        UserResponse(
            id=u.id, 
            name=u.name, 
            balance=float(u.balance), 
            is_active=u.is_active, 
            role=u.role
        ).dict() 
        for u in users
    ]
    
    return {
        "items": users_list,
        "total": total,
        "page": page,
        "limit": limit
    }

@router.post("/users", response_model=UserResponse)
async def create_user(
    payload: CreateUserRequest,
    session: AsyncSession = Depends(get_async_session),
    admin: Account = Depends(get_current_admin_user)
):
    # Check if user exists
    statement = select(Account).where(Account.name == payload.name)
    result = await session.execute(statement)
    if result.scalars().first():
        raise HTTPException(status_code=400, detail="用户已存在")
    
    hashed_pwd = await Account.hash_password(payload.password)
    new_user = Account(
        name=payload.name,
        hashed_password=hashed_pwd,
        balance=payload.balance,
        is_active=True,
        role="user"
    )
    session.add(new_user)
    await session.commit()
    await session.refresh(new_user)
    return new_user

@router.patch("/users/{user_id}/status", response_model=UserResponse)
async def update_user_status(
    user_id: int,
    payload: UpdateStatusRequest,
    session: AsyncSession = Depends(get_async_session),
    admin: Account = Depends(get_current_admin_user)
):
    user = await session.get(Account, user_id)
    if not user:
        raise HTTPException(status_code=404, detail="用户不存在")
    
    user.is_active = payload.is_active
    session.add(user)
    await session.commit()
    await session.refresh(user)
    return user

@router.post("/users/{user_id}/balance", response_model=UserResponse)
async def update_user_balance(
    user_id: int,
    payload: UpdateBalanceRequest,
    session: AsyncSession = Depends(get_async_session),
    admin: Account = Depends(get_current_admin_user)
):
    user = await session.get(Account, user_id)
    if not user:
        raise HTTPException(status_code=404, detail="用户不存在")
    
    balance_before = user.balance
    user.balance += payload.amount
    balance_after = user.balance
    
    # Record Recharge
    record = RechargeRecord(
        user_id=user.id,
        amount=payload.amount,
        balance_before=balance_before,
        balance_after=balance_after,
        type="admin",
        remark=f"Admin {admin.name} adjusted balance"
    )
    session.add(record)
    
    session.add(user)
    await session.commit()
    await session.refresh(user)
    return user

@router.delete("/users/{user_id}")
async def delete_user(
    user_id: int,
    session: AsyncSession = Depends(get_async_session),
    admin: Account = Depends(get_current_admin_user)
):
    user = await session.get(Account, user_id)
    if not user:
        raise HTTPException(status_code=404, detail="用户不存在")
    
    if user.id == admin.id:
        raise HTTPException(status_code=400, detail="不能删除自己")

    # Manually delete dependencies (simple implementation)
    # Note: In production, consider soft delete or proper cascade setup
    
    # Delete Logs (optional, maybe keep for audit?)
    # await session.execute(delete(Log).where(Log.user_id == user_id))
    
    # Delete Keys
    await session.execute(delete(Key).where(Key.account_id == user_id))
    
    await session.delete(user)
    await session.commit()
    return {"message": "用户已删除"}

# --- Channel Management ---

@router.get("/channels", response_model=List[dict])
async def list_channels(
    session: AsyncSession = Depends(get_async_session),
    admin: Account = Depends(get_current_admin_user)
):
    stmt = select(Channel).order_by(Channel.priority.desc())
    result = await session.execute(stmt)
    channels = result.scalars().all()
    return [c.dict() for c in channels]

@router.post("/channels", response_model=dict)
async def create_channel(
    payload: ChannelCreate,
    session: AsyncSession = Depends(get_async_session),
    admin: Account = Depends(get_current_admin_user)
):
    channel = Channel(**payload.dict())
    session.add(channel)
    await session.commit()
    await session.refresh(channel)
    return channel.dict()

@router.patch("/channels/{channel_id}", response_model=dict)
async def update_channel(
    channel_id: int,
    payload: ChannelUpdate,
    session: AsyncSession = Depends(get_async_session),
    admin: Account = Depends(get_current_admin_user)
):
    channel = await session.get(Channel, channel_id)
    if not channel:
        raise HTTPException(status_code=404, detail="Channel not found")
    
    channel_data = payload.dict(exclude_unset=True)
    for key, value in channel_data.items():
        setattr(channel, key, value)
        
    session.add(channel)
    await session.commit()
    await session.refresh(channel)
    return channel.dict()

@router.delete("/channels/{channel_id}")
async def delete_channel(
    channel_id: int,
    session: AsyncSession = Depends(get_async_session),
    admin: Account = Depends(get_current_admin_user)
):
    channel = await session.get(Channel, channel_id)
    if not channel:
        raise HTTPException(status_code=404, detail="Channel not found")
    
    # Delete related ChannelModels
    await session.execute(delete(ChannelModel).where(ChannelModel.channel_id == channel_id))
    
    await session.delete(channel)
    await session.commit()
    return {"message": "Channel deleted"}

# --- Series Management ---

@router.get("/series", response_model=List[dict])
async def list_series(
    session: AsyncSession = Depends(get_async_session),
    admin: Account = Depends(get_current_admin_user)
):
    stmt = select(ModelSeries).order_by(ModelSeries.id)
    result = await session.execute(stmt)
    series = result.scalars().all()
    return [s.dict() for s in series]

@router.post("/series", response_model=dict)
async def create_series(
    payload: SeriesCreate,
    session: AsyncSession = Depends(get_async_session),
    admin: Account = Depends(get_current_admin_user)
):
    stmt = select(ModelSeries).where(ModelSeries.name == payload.name)
    result = await session.execute(stmt)
    if result.scalars().first():
        raise HTTPException(status_code=400, detail="Series name already exists")
        
    series = ModelSeries(**payload.dict())
    session.add(series)
    await session.commit()
    await session.refresh(series)
    return series.dict()

@router.patch("/series/{series_id}", response_model=dict)
async def update_series(
    series_id: int,
    payload: SeriesUpdate,
    session: AsyncSession = Depends(get_async_session),
    admin: Account = Depends(get_current_admin_user)
):
    series = await session.get(ModelSeries, series_id)
    if not series:
        raise HTTPException(status_code=404, detail="Series not found")
        
    series_data = payload.dict(exclude_unset=True)
    for key, value in series_data.items():
        setattr(series, key, value)
        
    session.add(series)
    await session.commit()
    await session.refresh(series)
    return series.dict()

@router.delete("/series/{series_id}")
async def delete_series(
    series_id: int,
    session: AsyncSession = Depends(get_async_session),
    admin: Account = Depends(get_current_admin_user)
):
    series = await session.get(ModelSeries, series_id)
    if not series:
        raise HTTPException(status_code=404, detail="Series not found")
        
    # Check if used? Probably allow deletion and set rates.series_id to null automatically or error?
    # SQLModel foreign key default behavior depends on relationship config. 
    # Usually we should check or cascade. Let's just check for now.
    stmt = select(ModelRate).where(ModelRate.series_id == series_id)
    result = await session.execute(stmt)
    if result.scalars().first():
        raise HTTPException(status_code=400, detail="Series is in use by rates")

    await session.delete(series)
    await session.commit()
    return {"message": "Series deleted"}

# --- ChannelModel Management ---

@router.get("/channels/{channel_id}/models", response_model=List[dict])
async def list_channel_models(
    channel_id: int,
    session: AsyncSession = Depends(get_async_session),
    admin: Account = Depends(get_current_admin_user)
):
    stmt = select(ChannelModel).where(ChannelModel.channel_id == channel_id)
    result = await session.execute(stmt)
    models = result.scalars().all()
    return [m.dict() for m in models]

@router.post("/channel_models", response_model=dict)
async def create_channel_model(
    payload: ChannelModelCreate,
    session: AsyncSession = Depends(get_async_session),
    admin: Account = Depends(get_current_admin_user)
):
    model = ChannelModel(**payload.dict())
    session.add(model)
    await session.commit()
    await session.refresh(model)
    return model.dict()

@router.patch("/channel_models/{model_id}", response_model=dict)
async def update_channel_model(
    model_id: int,
    payload: ChannelModelUpdate,
    session: AsyncSession = Depends(get_async_session),
    admin: Account = Depends(get_current_admin_user)
):
    model = await session.get(ChannelModel, model_id)
    if not model:
        raise HTTPException(status_code=404, detail="ChannelModel not found")
    
    model_data = payload.dict(exclude_unset=True)
    for key, value in model_data.items():
        setattr(model, key, value)
        
    session.add(model)
    await session.commit()
    await session.refresh(model)
    return model.dict()

@router.delete("/channel_models/{model_id}")
async def delete_channel_model(
    model_id: int,
    session: AsyncSession = Depends(get_async_session),
    admin: Account = Depends(get_current_admin_user)
):
    model = await session.get(ChannelModel, model_id)
    if not model:
        raise HTTPException(status_code=404, detail="ChannelModel not found")
    
    await session.delete(model)
    await session.commit()
    return {"message": "ChannelModel deleted"}

# --- ModelRate Management ---

@router.get("/rates", response_model=List[dict])
async def list_rates(
    session: AsyncSession = Depends(get_async_session),
    admin: Account = Depends(get_current_admin_user)
):
    # Join with series to get name
    stmt = select(ModelRate, ModelSeries.name).outerjoin(ModelSeries, ModelRate.series_id == ModelSeries.id).order_by(ModelRate.model_id)
    result = await session.execute(stmt)
    # result is (ModelRate, series_name)
    data = []
    for rate, series_name in result.all():
        d = rate.dict()
        d['series_name'] = series_name
        data.append(d)
    return data

@router.post("/rates", response_model=dict)
async def create_rate(
    payload: ModelRateCreate,
    session: AsyncSession = Depends(get_async_session),
    admin: Account = Depends(get_current_admin_user)
):
    # Check if exists
    stmt = select(ModelRate).where(ModelRate.model_id == payload.model_id)
    result = await session.execute(stmt)
    if result.scalars().first():
        raise HTTPException(status_code=400, detail="Rate for this model already exists")

    rate = ModelRate(**payload.dict())
    session.add(rate)
    await session.commit()
    await session.refresh(rate)
    return rate.dict()

@router.patch("/rates/{rate_id}", response_model=dict)
async def update_rate(
    rate_id: int,
    payload: ModelRateUpdate,
    session: AsyncSession = Depends(get_async_session),
    admin: Account = Depends(get_current_admin_user)
):
    rate = await session.get(ModelRate, rate_id)
    if not rate:
        raise HTTPException(status_code=404, detail="Rate not found")
    
    rate_data = payload.dict(exclude_unset=True)
    for key, value in rate_data.items():
        setattr(rate, key, value)
        
    session.add(rate)
    await session.commit()
    await session.refresh(rate)
    return rate.dict()

@router.delete("/rates/{rate_id}")
async def delete_rate(
    rate_id: int,
    session: AsyncSession = Depends(get_async_session),
    admin: Account = Depends(get_current_admin_user)
):
    rate = await session.get(ModelRate, rate_id)
    if not rate:
        raise HTTPException(status_code=404, detail="Rate not found")
    
    await session.delete(rate)
    await session.commit()
    return {"message": "Rate deleted"}

# --- Redemption Codes ---

@router.get("/codes", response_model=PaginatedResponse)
async def list_codes(
    page: int = Query(1, ge=1),
    limit: int = Query(20, ge=1, le=100),
    status: Optional[str] = None,
    search: Optional[str] = None,
    session: AsyncSession = Depends(get_async_session),
    admin: Account = Depends(get_current_admin_user)
):
    offset = (page - 1) * limit
    # Join with used_by user to get name
    stmt = select(RedemptionCode, Account.name).outerjoin(Account, RedemptionCode.used_by == Account.id)
    
    if status:
        stmt = stmt.where(RedemptionCode.status == status)
        
    if search:
        stmt = stmt.where(col(RedemptionCode.code).contains(search))
        
    stmt = stmt.order_by(RedemptionCode.created_at.desc())
    
    # Count
    count_stmt = select(func.count()).select_from(stmt.subquery())
    total_result = await session.execute(count_stmt)
    total = total_result.scalar() or 0
    
    # Execute
    stmt = stmt.offset(offset).limit(limit)
    result = await session.execute(stmt)
    # result is (RedemptionCode, user_name)
    
    items = []
    for code, user_name in result.all():
        d = code.dict()
        d['used_by_name'] = user_name
        d['amount'] = float(d['amount']) # Convert decimal to float for JSON
        items.append(d)
        
    return {
        "items": items,
        "total": total,
        "page": page,
        "limit": limit
    }

@router.post("/codes", response_model=List[str])
async def generate_codes(
    payload: GenerateCodeRequest,
    session: AsyncSession = Depends(get_async_session),
    admin: Account = Depends(get_current_admin_user)
):
    chars = string.ascii_uppercase + string.digits
    created_codes = []
    
    for _ in range(payload.count):
        code_str = ''.join(secrets.choice(chars) for _ in range(18))
        # Ensure uniqueness (simple check, though collision probability is extremely low)
        # For bulk insert performance, we skip individual check and rely on DB constraint + retry if needed,
        # but 18 chars is huge space.
        
        code = RedemptionCode(
            code=code_str,
            amount=payload.amount,
            created_by=admin.id,
            status="active"
        )
        session.add(code)
        created_codes.append(code_str)
        
    await session.commit()
    return created_codes
