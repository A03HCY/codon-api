from typing import Callable, Optional, Dict, Any, List
from httpx  import Response, AsyncClient
from fastapi import Request
import tiktoken
import json
import inspect

from dataclasses import dataclass

@dataclass
class Usage:
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    model: str

import asyncio
encoder = tiktoken.get_encoding('cl100k_base')

def _req_prompt_tokens_sync(payload: Dict[str, Any]) -> int:
    """Synchronous version of token calculation to be run in executor"""
    messages: List[Dict[str, str]] = payload.get('messages', [])
    if not messages: return 0

    # OpenAI cl100k_base
    tokens_per_msg = 3
    num_tokens = 0
    for message in messages:
        num_tokens += tokens_per_msg
        for _, val in message.items():
            if val: num_tokens += len(encoder.encode(val))
    
    return num_tokens + 3  # <|start|>assistant<|message|> 开头消耗 3 tokens

async def req_prompt_tokens(payload: Dict[str, Any]) -> int:
    """Async wrapper to run token calculation in thread pool"""
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(None, _req_prompt_tokens_sync, payload)

import inspect

async def json_endpoint(
    response: Response,
    on_finish: Callable[[Usage], Any],
    model_id: str,
    prompt_tokens: int
) -> Dict[str, Any]:
    try:
        try:
            data: Dict[str, Any] = response.json()
        except json.JSONDecodeError:
            # 如果上游返回非JSON格式的错误信息
            data = {"error": "Upstream returned invalid JSON", "content": response.text}
        
        provider_usage: Optional[Dict[str, int]] = data.get('usage')
        content = ''
        
        choices = data.get('choices', [])
        if choices:
            message = choices[0].get('message', {})
            content = message.get('content', '')

        if provider_usage:
            p_tokens = provider_usage.get('prompt_tokens', prompt_tokens)
            c_tokens = provider_usage.get('completion_tokens', 0)
        else:
            p_tokens = prompt_tokens
            if content:
                loop = asyncio.get_running_loop()
                # Run encoding in thread pool
                c_tokens = await loop.run_in_executor(None, lambda: len(encoder.encode(content)))
            else:
                c_tokens = 0

        usage_obj = Usage(
            prompt_tokens=p_tokens,
            completion_tokens=c_tokens,
            total_tokens=p_tokens + c_tokens,
            model=model_id
        )

        if inspect.iscoroutinefunction(on_finish): await on_finish(usage_obj)
        else: on_finish(usage_obj)

        return data

    finally:
        await response.aclose()

async def stream_endpoint(
    response: Response,
    on_finish: Callable[[Usage], Any],
    model_id: str,
    prompt_tokens: int,
    client: AsyncClient,
    request: Request
):
    full_content: str = ''
    full_reasoning: str = ''
    provider_usage: Optional[Dict[str, int]] = None

    try:
        async for line in response.aiter_lines():
            if not line.strip(): continue

            if await request.is_disconnected():
                print('客户端已断开连接，正在中断上游请求...')
                break 
            
            yield f'{line}\n\n'
            
            if not line.startswith('data: '): continue

            data_str = line[6:].strip()
            if data_str == '[DONE]': break

            try:
                data: Dict[str, Any] = json.loads(data_str)
            except json.JSONDecodeError:
                continue

            if 'usage' in data and data['usage']: provider_usage = data['usage']

            choices: List[Dict[str, Any]] = data.get('choices', [])
            if not choices: continue

            delta = choices[0].get('delta', {})
            if 'content' in delta and delta['content']: full_content += delta['content']
            
            reasoning = delta.get('reasoning_content', '')
            if reasoning: full_reasoning += reasoning
            reasoning = delta.get('reasoning', '')
            if reasoning: full_reasoning += reasoning
                
    finally:
        if provider_usage:
            p_tokens = provider_usage.get('prompt_tokens', prompt_tokens)
            c_tokens = provider_usage.get('completion_tokens', 0)
        else:
            p_tokens = prompt_tokens
            text_to_encode = full_content + full_reasoning
            loop = asyncio.get_running_loop()
            c_tokens = await loop.run_in_executor(None, lambda: len(encoder.encode(text_to_encode)))
        
        await response.aclose()
        # client is managed by lifespan, do not close it here
        
        usage_obj = Usage(
            prompt_tokens=p_tokens,
            completion_tokens=c_tokens,
            total_tokens=p_tokens + c_tokens,
            model=model_id
        )
        
        if inspect.iscoroutinefunction(on_finish): await on_finish(usage_obj)
        else: on_finish(usage_obj)
