from contextlib import asynccontextmanager
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
import httpx

from model import create_db_and_tables, get_async_session, Account
from routers import relay, auth, user, admin, views, payment
from sqlmodel import select

@asynccontextmanager
async def lifespan(app: FastAPI):
    # 启动时初始化数据库表
    await create_db_and_tables()
    
    # 确保存在初始管理员账户
    async for session in get_async_session():
        statement = select(Account).where(Account.name == "admin")
        result = await session.execute(statement)
        user = result.scalars().first()
        if not user:
            print("Creating default admin user...")
            hashed_pwd = await Account.hash_password("password")
            new_user = Account(name="admin", hashed_password=hashed_pwd, role="admin")
            session.add(new_user)
            await session.commit()
            print("Default admin user created.")
        break  # 只需一次 session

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
app.include_router(payment.router, prefix="/api/payment", tags=["Payment"])

# 注册视图路由
app.include_router(views.router, tags=["Views"])

if __name__ =='__main__':
    import uvicorn
    uvicorn.run(app, host='0.0.0.0', port=8000)
