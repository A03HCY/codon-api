from typing import Optional, Dict, Any, List
from fastapi import APIRouter, Request, Header, HTTPException, Depends
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select
from sqlalchemy.orm import joinedload
from decimal import Decimal
import httpx
import time

from model import Key, get_async_session, ModelConfig
from services.proxy_service import map_model_id, refresh_model_list, handle_proxy_request

router = APIRouter()

async def get_key_record(auth_header: str, session: AsyncSession) -> Optional[Key]:
    if not auth_header.startswith("Bearer "):
        return None
    token = auth_header.replace("Bearer ", "")
    
    # 使用 joinedload 预加载 Account
    statement = select(Key).options(joinedload(Key.account)).where(Key.key == token).where(Key.is_enabled == True)
    result = await session.execute(statement)
    key_record = result.scalars().first()
    
    # 检查 Key 是否过期
    if key_record and key_record.expires_at:
        from datetime import datetime
        if datetime.now() > key_record.expires_at:
            return None
        
    return key_record

@router.post('/chat/completions')
async def proxy_test(
    request: Request, 
    authorization: Optional[str] = Header(None),
    session: AsyncSession = Depends(get_async_session)
):
    if not authorization:
        raise HTTPException(status_code=401, detail="Missing Authorization Header")
    
    key_record = await get_key_record(authorization, session)
    if not key_record:
        raise HTTPException(status_code=401, detail="Invalid API Key")
    
    # 2、预检查：检查 account.balance 是否大于 0 且 key.remaining_quota 充足
    if key_record.account.balance <= Decimal(0):
        return JSONResponse(
            status_code=402,
            content={
                "error": {
                    "message": "Insufficient balance",
                    "type": "insufficient_quota",
                    "param": None,
                    "code": "insufficient_balance"
                }
            }
        )
        
    if key_record.remaining_quota != Decimal(-1) and key_record.used_quota >= key_record.remaining_quota:
        return JSONResponse(
            status_code=403,
            content={
                "error": {
                    "message": "Key quota exceeded",
                    "type": "insufficient_quota",
                    "param": None,
                    "code": "quota_exceeded"
                }
            }
        )

    user_payload: Dict[str, Any] = await request.json()
    
    model_name = user_payload.get('model', None)
    if not model_name:
        return JSONResponse(
            status_code=400,
            content={
                "error": {
                    "message": "You must provide a 'model' parameter.",
                    "type": "invalid_request_error",
                    "param": "model",
                    "code": None
                }
            }
        )
    
    try:
        # 传递 session 给 map_model_id 以复用连接
        model_configs: List[ModelConfig] = await map_model_id(model_name, key_record.id, session=session)
    except ValueError as e:
        return JSONResponse(
            status_code=400,
            content={
                "error": {
                    "message": "模型不可用",
                    "type": "invalid_request_error",
                    "param": "model",
                    "code": "model_disabled"
                }
            }
        )
    
    return await handle_proxy_request(request, user_payload, key_record, model_configs, session)


@router.get("/models")
async def list_models(
    request: Request, 
    authorization: Optional[str] = Header(None),
    session: AsyncSession = Depends(get_async_session)
):
    """补全 /v1/models 接口"""
    key_record = None
    if authorization:
        key_record = await get_key_record(authorization, session)
        if not key_record:
             raise HTTPException(status_code=401, detail="Invalid API Key")
    else:
        raise HTTPException(status_code=401, detail="Missing Authorization Header")

    # 复用全局 client
    client: httpx.AsyncClient = request.app.state.client
    models = await refresh_model_list(key_record.id, client)
    
    return {
        "object": "list",
        "data": [
            {
                "id": m,
                "object": "model",
                "created": int(time.time()),
                "owned_by": "upstream"
            } for m in models
        ]
    }
