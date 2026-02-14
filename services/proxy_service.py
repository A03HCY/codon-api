import httpx
import time
import asyncio
from typing import Dict, Any, List, Optional, Set
from decimal import Decimal
from sqlmodel import select
from sqlalchemy.ext.asyncio import AsyncSession
from fastapi import Request
from fastapi.responses import JSONResponse, StreamingResponse

from model import ModelRate, Channel, ChannelModel, KeyChannel, ModelConfig, Log, Key, get_async_session
from env import API_KEY, API_URL, refresh_env
from endpoint import Usage, req_prompt_tokens, json_endpoint, stream_endpoint
from services.billing import calculate_cost, commit_billing

# Cache structure
_models_cache: Dict[str, Any] = {
    'models': {},            # 存储可用模型 ID 列表 {key_id: [model_ids]}
    'models_expires_at': {}, # 模型列表过期时间 {key_id: timestamp}
    'map': {},               # 存储路由配置：{ "key_id:user_model_id": List[ModelConfig] }
    'map_expires_at': 0      # 路由配置过期时间
}
CACHE_TTL = 3600

timeout_stream = 60
timeout_json = 180

def update_api_settings():
    """从环境变量刷新全局 API 设置"""
    global API_KEY, API_URL
    API_URL, API_KEY = refresh_env()

async def map_model_id(user_model_id: str, key_id: int, session: Optional[AsyncSession] = None) -> List[ModelConfig]:
    """
    根据用户请求的模型ID和Key获取配置列表。
    返回按优先级排序的 ModelConfig 列表，用于 Failover。
    
    Args:
        session: 如果提供，将使用此 Session 进行查询。否则内部创建临时 Session。
    """
    global _models_cache, API_KEY, API_URL
    current_time = int(time.time())
    
    cache_key = f"{key_id}:{user_model_id}"
    configs = _models_cache['map'].get(cache_key)
    
    # Check cache validity
    if configs is not None and current_time < _models_cache['map_expires_at']:
        if not configs: # Cached empty list (Negative Cache)
            raise ValueError(f"没有找到支持模型 {user_model_id} 的可用渠道 (Cached)")
        return configs

    print(f"[{time.strftime('%H:%M:%S')}] 正在为 {user_model_id} (Key: {key_id}) 刷新路由配置...")
    # update_api_settings() # Remove blocking I/O call
    
    selected_configs: List[ModelConfig] = []
    
    should_close_session = False
    if session is None:
        session_gen = get_async_session()
        session = await anext(session_gen)
        should_close_session = True

    try:
        # 使用 provided session or temp session
        rate_statement = select(ModelRate).where(ModelRate.model_id == user_model_id)
        result = await session.execute(rate_statement)
        model_rate = result.scalars().first()
        
        # 检查模型是否启用
        if model_rate and not model_rate.is_active:
            raise ValueError(f"模型 {user_model_id} 已被禁用")
        
        input_rate = model_rate.input_rate if model_rate else Decimal(0)
        output_rate = model_rate.output_rate if model_rate else Decimal(0)

        # 查询 Key 是否绑定了特定 Channel
        # 优先级排序：KeyChannel.priority DESC, Channel.priority DESC
        statement = (
            select(Channel, ChannelModel, KeyChannel)
            .join(ChannelModel, Channel.id == ChannelModel.channel_id)
            .join(KeyChannel, Channel.id == KeyChannel.channel_id)
            .where(ChannelModel.model_id == user_model_id)
            .where(ChannelModel.is_active == True)
            .where(Channel.is_active == True)
            .where(KeyChannel.key_id == key_id)
            .order_by(KeyChannel.priority.desc(), Channel.priority.desc())
        )
        
        results = (await session.execute(statement)).all()
        
        if results:
            for channel, channel_model, _ in results:
                selected_configs.append(ModelConfig(
                    model_id_map=channel_model.upstream_model_id,
                    input_rate=input_rate,
                    output_rate=output_rate,
                    endpoint=channel.base_url,
                    key=channel.api_key,
                    channel_id=channel.id,
                    rate_multiplier=channel_model.rate_multiplier
                ))
            print(f"路由选择: {user_model_id} -> {[c.endpoint for c in selected_configs]}")
        else:
                has_bindings_res = await session.execute(select(KeyChannel).where(KeyChannel.key_id == key_id))
                has_bindings = has_bindings_res.scalars().first()
                
                if not has_bindings:
                    fallback_statement = (
                        select(Channel, ChannelModel)
                        .join(ChannelModel, Channel.id == ChannelModel.channel_id)
                        .where(ChannelModel.model_id == user_model_id)
                        .where(ChannelModel.is_active == True)
                        .where(Channel.is_active == True)
                        .order_by(Channel.priority.desc())
                    )
                    fallback_results = (await session.execute(fallback_statement)).all()
                    if fallback_results:
                        for channel, channel_model in fallback_results:
                            selected_configs.append(ModelConfig(
                                model_id_map=channel_model.upstream_model_id,
                                input_rate=input_rate,
                                output_rate=output_rate,
                                endpoint=channel.base_url,
                                key=channel.api_key,
                                channel_id=channel.id,
                                rate_multiplier=channel_model.rate_multiplier
                            ))
                        print(f"路由选择 (Fallback): {user_model_id} -> {[c.endpoint for c in selected_configs]}")

    except Exception as e:
        print(f"数据库查询异常: {e}")
        if not selected_configs:
            raise e
    finally:
        if should_close_session:
            await session.close()

    _models_cache['map'][cache_key] = selected_configs
    
    # 刷新全局过期时间
    if current_time >= _models_cache['map_expires_at']:
        _models_cache['map'] = {cache_key: selected_configs}
        _models_cache['map_expires_at'] = current_time + CACHE_TTL
    else:
        _models_cache['map'][cache_key] = selected_configs

    if not selected_configs:
        # Negative caching: we stored the empty list, now raise the error
        raise ValueError(f"没有找到支持模型 {user_model_id} 的可用渠道")

    return selected_configs

async def refresh_model_list(key_id: int, http_client: httpx.AsyncClient) -> List[str]:
    """
    分 Channel 获取模型列表，并根据 ChannelModel 过滤。
    返回 Key 启用的 Channel Model 的并集。
    """
    global _models_cache
    current_time = int(time.time())
    
    # 检查缓存
    cached_models = _models_cache['models'].get(key_id)
    expires_at = _models_cache['models_expires_at'].get(key_id, 0)
    
    if cached_models and current_time < expires_at:
        return cached_models
    
    print(f"正在为 Key {key_id} 刷新模型列表...")
    
    valid_models: Set[str] = set()
    
    session_gen = get_async_session()
    session = await anext(session_gen)

    try:
        # 1. 确定该 Key 可以访问哪些 Channel
        # 如果 Key 有绑定 KeyChannel，则仅限这些。如果没有，则允许所有活跃 Channel。
        
        stmt_bindings = select(KeyChannel).where(KeyChannel.key_id == key_id)
        bindings = (await session.execute(stmt_bindings)).scalars().all()
        
        channels_to_query = []
        
        if bindings:
            # 有绑定，取绑定的 Channel
            channel_ids = [b.channel_id for b in bindings]
            channels_to_query = (await session.execute(select(Channel).where(Channel.id.in_(channel_ids)).where(Channel.is_active == True))).scalars().all()
        else:
            # 无绑定，取所有活跃 Channel
            channels_to_query = (await session.execute(select(Channel).where(Channel.is_active == True))).scalars().all()

        # 优化策略：先一次性查询所有相关的 ChannelModel，避免在并发 HTTP 请求中夹杂 DB 查询
        stmt_models = select(ChannelModel).where(ChannelModel.is_active == True)
        if bindings:
             stmt_models = stmt_models.where(ChannelModel.channel_id.in_([c.id for c in channels_to_query]))
        
        all_channel_models = (await session.execute(stmt_models)).scalars().all()
        channel_model_map = {} # {channel_id: {upstream_id: model_id}}
        for cm in all_channel_models:
            if cm.channel_id not in channel_model_map:
                channel_model_map[cm.channel_id] = {}
            channel_model_map[cm.channel_id][cm.upstream_model_id] = cm.model_id

        async def fetch_single_channel(channel):
            if channel.id not in channel_model_map:
                return
            
            upstream_map = channel_model_map[channel.id]
            if not upstream_map:
                return

            try:
                headers = {"Authorization": f"Bearer {channel.api_key}"}
                url = f"{channel.base_url.rstrip('/')}/models"
                
                response = await http_client.get(url, headers=headers, timeout=10)
                
                if response.status_code == 200:
                    data = response.json()
                    items = data.get('data', [])
                    if isinstance(data, list): items = data
                    
                    for item in items:
                        remote_id = item.get('id')
                        if remote_id in upstream_map:
                            valid_models.add(upstream_map[remote_id])
                else:
                    print(f"获取模型列表失败 [{channel.name}]: {response.status_code}")
            except Exception as e:
                print(f"处理渠道 {channel.name} 异常: {e}")

        # 并发执行 HTTP 请求
        await asyncio.gather(*(fetch_single_channel(c) for c in channels_to_query))

    except Exception as e:
        print(f"刷新模型列表全局异常: {e}")
    finally:
        await session.close()
        
    final_list = sorted(list(valid_models))
    
    _models_cache['models'][key_id] = final_list
    _models_cache['models_expires_at'][key_id] = current_time + CACHE_TTL
    
    return final_list

async def handle_proxy_request(
    request: Request,
    user_payload: Dict[str, Any],
    key_record: Key,
    model_configs: List[ModelConfig],
    session: AsyncSession
):
    model_name = user_payload.get('model')
    is_stream = user_payload.get('stream', False)
    
    # 异步计算 prompt tokens
    prompt_tokens = await req_prompt_tokens(user_payload)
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
