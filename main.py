from typing  import Dict, Any
from fastapi import FastAPI, Request
from fastapi.responses import StreamingResponse, JSONResponse
import httpx
import time

from utils.endpoint import json_endpoint, stream_endpoint, Usage, req_prompt_tokens
from rates import map_model_id, refresh_model_list

app = FastAPI()

timeout_stream = 60
timeout_json = 180

async def log(usage: Usage):
    print(usage)

@app.post('/v1/chat/completions')
async def proxy_test(request: Request):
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
    
    model_info = map_model_id(model_name)
    model_id = model_info['model_id_map']

    prompt_tokens = req_prompt_tokens(user_payload)
    is_stream = user_payload.get('stream', False)

    header = {
        'Authorization': f'Bearer {key}',
        'Content-Type': 'application/json'
    }
    client = httpx.AsyncClient()
    req_proxy = client.build_request(
        'POST', f'{url}/chat/completions',
        json = user_payload,
        headers = header,
        timeout = timeout_stream if is_stream else timeout_json
    )
    resp = await client.send(req_proxy, stream=is_stream)

    if is_stream:
        return StreamingResponse(
            stream_endpoint(resp, log, model_id, prompt_tokens, client, request),
            media_type = 'text/event-stream'
        )
    try:
        return await json_endpoint(resp, log, model_id, prompt_tokens)
    finally:
        await client.aclose()

@app.get("/v1/models")
async def list_models():
    """补全 /v1/models 接口"""
    models = await refresh_model_list()
    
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