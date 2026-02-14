from contextlib import asynccontextmanager
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
import httpx

from model import create_db_and_tables
from routers import relay, auth, user, admin, views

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

# 挂载静态文件
app.mount("/static", StaticFiles(directory="static"), name="static")

# 注册各个模块的路由
app.include_router(relay.router, prefix="/v1", tags=["Relay"])
app.include_router(auth.router, prefix="/api/auth", tags=["Auth"])
app.include_router(user.router, prefix="/api/user", tags=["User"])
app.include_router(admin.router, prefix="/api/admin", tags=["Admin"])

# 注册视图路由
app.include_router(views.router, tags=["Views"])

if __name__ =='__main__':
    import uvicorn
    uvicorn.run(app, host='0.0.0.0', port=8000)
