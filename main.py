from typing  import Dict, Any, Optional, List
from contextlib import asynccontextmanager
from fastapi import FastAPI, Request, Header, HTTPException, Depends
from fastapi.responses import StreamingResponse, JSONResponse
from sqlmodel import select
from sqlalchemy.orm import joinedload
from sqlalchemy.ext.asyncio import AsyncSession
import httpx
import time
from decimal import Decimal

from model import engine, Key, Log, get_async_session, create_db_and_tables
from endpoint import json_endpoint, stream_endpoint, Usage, req_prompt_tokens
from rates import map_model_id, refresh_model_list, ModelConfig, calculate_cost, commit_billing


@asynccontextmanager
async def lifespan(app: FastAPI):
    # 启动时初始化数据库表
    await create_db_and_tables()
    
    # 启动时创建全局 client
    app.state.client = httpx.AsyncClient()
    yield
    # 关闭时清理资源
    await app.state.client.aclose()

app = FastAPI(lifespan=lifespan)

timeout_stream = 60
timeout_json = 180

async def get_key_record(auth_header: str, session: AsyncSession) -> Optional[Key]:
    if not auth_header.startswith("Bearer "):
        return None
    token = auth_header.replace("Bearer ", "")
    
    # 使用 joinedload 预加载 Account
    statement = select(Key).options(joinedload(Key.account)).where(Key.key == token).where(Key.is_enabled == True)
    result = await session.exec(statement)
    key_record = result.first()
    
    # 注意：在 AsyncSession 中，Lazy Loading 是不支持的。
    # 我们使用了 joinedload(Key.account)，所以 key_record.account 应该已经被加载。
    # 且因为是在同一个 request scope session 中，我们不需要 expunge，可以直接使用。
    
    # 检查 Key 是否过期
    if key_record and key_record.expires_at:
        from datetime import datetime
        if datetime.now() > key_record.expires_at:
            return None
        
    return key_record

@app.post('/v1/chat/completions')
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
    
    # 异步计算 prompt tokens，避免阻塞 Event Loop
    prompt_tokens = await req_prompt_tokens(user_payload)
    is_stream = user_payload.get('stream', False)
    client: httpx.AsyncClient = request.app.state.client
    
    last_exception = None
    
    # 1、循环尝试所有可用渠道
    for model_info in model_configs:
        upstream_model_id = model_info.model_id_map
        upstream_endpoint = model_info.endpoint
        upstream_key = model_info.key
        channel_id = model_info.channel_id
        
        # 复制 payload 以便修改 model
        current_payload = user_payload.copy()
        current_payload['model'] = upstream_model_id

        header = {
            'Authorization': f'Bearer {upstream_key}',
            'Content-Type': 'application/json'
        }
        
        try:
            req_proxy = client.build_request(
                'POST', f'{upstream_endpoint.rstrip("/")}/chat/completions',
                json = current_payload,
                headers = header,
                timeout = timeout_stream if is_stream else timeout_json
            )
            
            resp = await client.send(req_proxy, stream=is_stream)
            
            # 检查状态码，如果是 5xx 或者网络错误，则重试
            if resp.status_code >= 500:
                print(f"Channel {channel_id} failed with status {resp.status_code}")
                await resp.aclose()
                last_exception = Exception(f"Upstream returned {resp.status_code}")
                continue
            
            # 如果是成功或 4xx (客户端错误)，则直接处理返回
            # 定义回调，注意我们要绑定当前的 model_info
            
            async def log_callback(usage: Usage, _info=model_info, _cid=channel_id, _resp=resp):
                error_msg = None
                if _resp.status_code >= 400:
                    error_msg = f"Upstream Error: {_resp.status_code}"
                    
                # 计算费用
                cost = calculate_cost(usage.prompt_tokens, usage.completion_tokens, _info)
                
                # 执行原子性扣费
                # 使用独立 Session，不复用 request session
                await commit_billing(
                    key_id=key_record.id,
                    account_id=key_record.account_id,
                    channel_id=_cid,
                    model_name=model_name,
                    prompt_tokens=usage.prompt_tokens,
                    completion_tokens=usage.completion_tokens,
                    cost=cost,
                    error_msg=error_msg
                )

            if is_stream:
                # StreamingResponse 一旦返回，连接即被视为建立成功 (status < 500)。
                # 即使后续在 stream_endpoint 中发生断流，也不应再重试 (无法撤回 200 OK)。
                return StreamingResponse(
                    stream_endpoint(resp, log_callback, model_name, prompt_tokens, client, request),
                    media_type = 'text/event-stream'
                )
            else:
                return await json_endpoint(resp, log_callback, model_name, prompt_tokens)

        except (httpx.ConnectError, httpx.ReadTimeout, httpx.WriteTimeout, httpx.PoolTimeout, httpx.NetworkError) as e:
            print(f"Channel {channel_id} connection error: {e}")
            last_exception = e
            continue
        except Exception as e:
            # 其他未知错误
            print(f"Channel {channel_id} unexpected error: {e}")
            last_exception = e
            continue

    # 记录错误日志（使用最后一个渠道的信息或者通用错误）
    # 使用注入的 session 记录日志
    try:
        error_log = Log(
            model=model_name,
            prompt_tokens=prompt_tokens,
            completion_tokens=0,
            user_id=key_record.account_id,
            channel_id=None,
            key_id=key_record.id,
            error_message=f"All providers failed. Last error: {str(last_exception)}"
        )
        session.add(error_log)
        await session.commit()
    except Exception as e:
        print(f"Failed to log error: {e}")
    
    return JSONResponse(
        status_code=502, 
        content={
            "error": {
                "message": f"All providers failed. Last error: {str(last_exception)}",
                "type": "server_error",
                "param": None,
                "code": "bad_gateway"
            }
        }
    )


@app.get("/v1/models")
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

if __name__ =='__main__':
    import uvicorn
    uvicorn.run(app, host='0.0.0.0', port=8000)
