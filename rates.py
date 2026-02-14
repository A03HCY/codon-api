from typing import Union, Dict, Any, List
from model  import ModelRate, engine, Session, select
import httpx
import time

_models_cache: Dict[str, Union[List[str], int]] = {
    'models': [],      # 存储从上游获取的模型 ID 列表
    'expires_at': 0,   # 列表过期时间
    'map': {}          # 存储数据库中的映射和费率：{ "user_id": {"model_id_map": "...", "input_rate": 0.0, ...} }
}
CACHE_TTL = 3600

def map_model_id(user_model_id: str) -> Dict[str, Any]:
    """
    根据用户请求的模型ID获取配置。
    如果缓存过期，会临时创建一个数据库会话进行刷新。
    不需要外部传入 session。
    """
    global _models_cache
    current_time = int(time.time())
    
    if current_time >= _models_cache['expires_at']:
        print(f"[{time.strftime('%H:%M:%S')}] 缓存已过期，正在从数据库加载最新费率...")
        
        try:
            with Session(engine) as session:
                statement = select(ModelRate)
                results = session.exec(statement).all()
                
                new_map = {}
                for row in results:
                    new_map[row.model_id] = {
                        "model_id_map": row.model_id_map,
                        "input_rate": row.input_rate,
                        "output_rate": row.output_rate
                    }
                
                _models_cache['map'] = new_map
                _models_cache['expires_at'] = current_time + CACHE_TTL
                print(f"缓存刷新成功，加载了 {len(new_map)} 个模型配置")
                
        except Exception as e:
            print(f"读取数据库失败，保持旧缓存: {e}")
            _models_cache['expires_at'] = current_time + 60
            
    config = _models_cache['map'].get(user_model_id)
    if config: return config
    else:
        return {
            "model_id_map": user_model_id,
            "input_rate": 0.0,
            "output_rate": 0.0
        }

async def refresh_model_list() -> List[str]:
    """刷新并获取模型列表"""
    global _models_cache
    current_time = int(time.time())
    if _models_cache['models'] and current_time < _models_cache['expires_at']:
        return _models_cache['models']
    
    headers = {"Authorization": f"Bearer {key}"}
    try:
        async with httpx.AsyncClient() as client:
            response = await client.get(f"{url}/models", headers=headers, timeout=10)
            
            if response.status_code == 200:
                data = response.json()
                model_ids = [m['id'] for m in data.get('data', [])]
                
                if model_ids:
                    _models_cache['models'] = model_ids
                    _models_cache['expires_at'] = current_time + CACHE_TTL
                    return model_ids
            else:
                print(f"获取模型失败: HTTP {response.status_code}")
    except Exception as e:
        print(f"刷新模型列表异常: {e}")
    return _models_cache['models']