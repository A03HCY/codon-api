import bcrypt
from datetime import datetime
from typing   import List, Optional
from decimal  import Decimal
from sqlmodel import Field, Relationship, SQLModel, Session, select
from sqlalchemy import Column, DECIMAL
from sqlalchemy.ext.asyncio import create_async_engine, AsyncSession
from sqlalchemy.orm import sessionmaker
from dataclasses import dataclass
from env import DATABASE_URL

@dataclass
class ModelConfig:
    model_id_map: str
    input_rate: Decimal
    output_rate: Decimal
    endpoint: str
    key: str
    channel_id: Optional[int] = None
    rate_multiplier: Decimal = Decimal(1.0)

class KeyChannel(SQLModel, table=True):
    """Key 与 Channel 的多对多关联，支持应用优先级"""
    key_id: Optional[int] = Field(default=None, foreign_key="key.id", primary_key=True)
    channel_id: Optional[int] = Field(default=None, foreign_key="channel.id", primary_key=True)
    priority: int = Field(default=0)  # 应用优先级，数值越高越优先

    key: "Key" = Relationship(back_populates="channels")
    channel: "Channel" = Relationship(back_populates="keys")

class RechargeRecord(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    user_id: int = Field(foreign_key="account.id")
    amount: Decimal = Field(sa_column=Column(DECIMAL(20, 10)))
    balance_before: Optional[Decimal] = Field(default=None, sa_column=Column(DECIMAL(20, 10)))
    balance_after: Optional[Decimal] = Field(default=None, sa_column=Column(DECIMAL(20, 10)))
    type: str = Field(description="manual, code, admin, online")
    remark: Optional[str] = Field(default=None)
    created_at: datetime = Field(default_factory=datetime.now)

    account: "Account" = Relationship(back_populates="recharges")

class RedemptionCode(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    code: str = Field(index=True, unique=True, min_length=18, max_length=18)
    amount: Decimal = Field(sa_column=Column(DECIMAL(20, 10)))
    status: str = Field(default="active", description="active, used, disabled")
    
    created_at: datetime = Field(default_factory=datetime.now)
    used_at: Optional[datetime] = Field(default=None)
    
    created_by: Optional[int] = Field(default=None, foreign_key="account.id") # Admin who created it
    used_by: Optional[int] = Field(default=None, foreign_key="account.id") # User who used it

    creator: Optional["Account"] = Relationship(sa_relationship_kwargs={"foreign_keys": "RedemptionCode.created_by"}, back_populates="created_codes")
    user: Optional["Account"] = Relationship(sa_relationship_kwargs={"foreign_keys": "RedemptionCode.used_by"}, back_populates="used_codes")

class PaymentConfig(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    
    pid: str = Field(description="商户ID")
    key: str = Field(description="商户密钥")
    
    direct_url: str = Field(default="https://z-pay.cn/submit.php", description="跳转支付API")
    request_url: str = Field(default="https://zpayz.cn/mapi.php", description="接口支付API")
    action_url: str = Field(default="https://z-pay.cn/api.php", description="接口操作API")
    
    # Optional overrides, otherwise use system defaults
    return_url: Optional[str] = Field(default=None, description="同步回调地址")
    notify_url: Optional[str] = Field(default=None, description="异步回调地址")
    
    default_paytype: str = Field(default="alipay", description="默认支付方式: alipay/wxpay")
    is_active: bool = Field(default=True)
    
    enable_alipay: bool = Field(default=True, description="启用支付宝")
    enable_wxpay: bool = Field(default=True, description="启用微信支付")

class RechargePackage(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    name: str = Field(description="套餐名称")
    amount: Decimal = Field(sa_column=Column(DECIMAL(20, 2)), description="获得金额")
    discount: Decimal = Field(default=Decimal(1.0), sa_column=Column(DECIMAL(10, 2)), description="折扣 (0.0-1.0)")
    is_active: bool = Field(default=True)
    created_at: datetime = Field(default_factory=datetime.now)

    @property
    def price(self) -> Decimal:
        return self.amount * self.discount

class PaymentOrder(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    user_id: int = Field(foreign_key="account.id")
    
    out_trade_no: str = Field(index=True, unique=True, description="本地订单号")
    trade_no: Optional[str] = Field(default=None, index=True, description="远程订单号")
    
    amount: Decimal = Field(sa_column=Column(DECIMAL(20, 2)))
    pay_type: str = Field(default="alipay", description="alipay/wxpay")
    
    status: str = Field(default="pending", description="pending, success, closed")
    
    created_at: datetime = Field(default_factory=datetime.now)
    updated_at: Optional[datetime] = Field(default=None)
    
    param: Optional[str] = Field(default=None, description="附加参数")

    account: "Account" = Relationship(back_populates="payment_orders")

class Account(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    name: str = Field(index=True, unique=True)
    
    hashed_password: str = Field()

    balance: Decimal = Field(default=Decimal(0), sa_column=Column(DECIMAL(20, 10)))
    is_active: bool = Field(default=True)
    role: str = Field(default="user")
    
    total_call_count: int = Field(default=0)

    keys: List['Key'] = Relationship(back_populates='account')
    recharges: List["RechargeRecord"] = Relationship(back_populates="account")
    payment_orders: List["PaymentOrder"] = Relationship(back_populates="account")
    
    created_codes: List["RedemptionCode"] = Relationship(sa_relationship_kwargs={"foreign_keys": "RedemptionCode.created_by"}, back_populates="creator")
    used_codes: List["RedemptionCode"] = Relationship(sa_relationship_kwargs={"foreign_keys": "RedemptionCode.used_by"}, back_populates="user")

    @staticmethod
    async def hash_password(password: str) -> str:
        """加密：将明文密码转换为哈希字符串 (异步非阻塞)"""
        import asyncio
        loop = asyncio.get_running_loop()
        
        pwd_bytes = password.encode('utf-8')
        salt = bcrypt.gensalt()
        # 将 CPU 密集型操作放入线程池
        hashed = await loop.run_in_executor(None, bcrypt.hashpw, pwd_bytes, salt)
        return hashed.decode('utf-8')

    @staticmethod
    async def verify_account(session: AsyncSession, name: str, password: str) -> Optional["Account"]:
        """验证：检查账号名和密码是否匹配 (异步非阻塞)"""
        import asyncio
        
        statement = select(Account).where(Account.name == name)
        result = await session.execute(statement)
        account = result.scalars().first()
        
        if not account or not account.is_active:
            return None
        
        password_bytes = password.encode('utf-8')
        hashed_bytes = account.hashed_password.encode('utf-8')
        
        # 将 CPU 密集型操作放入线程池
        loop = asyncio.get_running_loop()
        is_valid = await loop.run_in_executor(None, bcrypt.checkpw, password_bytes, hashed_bytes)
        
        if is_valid:
            return account
            
        return None

class Key(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    key: str = Field(index=True, unique=True)
    label: str
    is_enabled: bool = Field(default=True)
    
    # -1 represents infinite
    remaining_quota: Decimal = Field(default=Decimal(-1), sa_column=Column(DECIMAL(20, 10)))
    used_quota: Decimal = Field(default=Decimal(0), sa_column=Column(DECIMAL(20, 10)))
    call_count: int = Field(default=0)
    # None代表永久有效
    expires_at: Optional[datetime] = Field(default=None)
    
    account_id: int = Field(foreign_key='account.id')

    account: Optional[Account] = Relationship(back_populates='keys')
    logs: List['Log'] = Relationship(back_populates='key')
    channels: List["KeyChannel"] = Relationship(back_populates="key")

class Log(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    model: str
    prompt_tokens: int = Field(default=0)
    completion_tokens: int = Field(default=0)
    total_cost: Decimal = Field(default=Decimal(0), sa_column=Column(DECIMAL(20, 10)))
    
    created_at: datetime = Field(default_factory=datetime.now)
    
    # 冗余存储，方便直接查询用户总消耗
    user_id: int = Field(index=True)
    # 记录走了哪个渠道，方便对账
    channel_id: Optional[int] = Field(default=None)
    # 记录失败原因
    error_message: Optional[str] = Field(default=None)
    
    key_id: Optional[int] = Field(default=None, foreign_key="key.id")
    key: Optional[Key] = Relationship(back_populates="logs")

class Channel(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    name: str = Field(index=True) # 渠道名称，如 "DeepSeek-Official"
    base_url: str # 供应商的 API 地址
    api_key: str  # 供应商的 Key
    is_active: bool = Field(default=True)
    priority: int = Field(default=1) # 优先级，数值越高越优先

    models: List["ChannelModel"] = Relationship(back_populates="channel")
    keys: List["KeyChannel"] = Relationship(back_populates="channel")

class ChannelModel(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    channel_id: int = Field(foreign_key="channel.id")
    
    # 逻辑 ID，对应 ModelRate 中的 model_id (如 "gpt-4o")
    model_id: str = Field(index=True) 
    # 物理 ID，对应供应商真实的模型名 (如 "gpt-4o-2024-05-13")
    upstream_model_id: str 
    
    # 成本费率 (你支付给供应商的钱)
    cost_input_rate: Decimal = Field(default=Decimal(0), sa_column=Column(DECIMAL(20, 10)))
    cost_output_rate: Decimal = Field(default=Decimal(0), sa_column=Column(DECIMAL(20, 10)))
    
    is_active: bool = Field(default=True)
    rate_multiplier: Decimal = Field(default=Decimal(1), sa_column=Column(DECIMAL(10, 2), default=1.0), description="费率倍率")

    channel: Optional[Channel] = Relationship(back_populates="models")

class ModelSeries(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    name: str = Field(index=True, unique=True)
    icon_path: Optional[str] = Field(default=None)
    description: Optional[str] = Field(default=None)

    rates: List["ModelRate"] = Relationship(back_populates="series")

class ModelRate(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    
    description: Optional[str] = Field(default=None)

    # 用户请求的模型 ID
    model_id: str = Field(index=True, unique=True)
    # 映射到后端的真实 ID (已废弃，由 ChannelModel 管理)
    # model_id_map: str = Field()
    
    input_rate: Decimal = Field(default=Decimal(0), sa_column=Column(DECIMAL(20, 10), default=0.0), description="输入/提示词费率")
    output_rate: Decimal = Field(default=Decimal(0), sa_column=Column(DECIMAL(20, 10), default=0.0), description="输出/补全费率")
    
    is_active: bool = Field(default=True) # 是否启用该模型

    series_id: Optional[int] = Field(default=None, foreign_key="modelseries.id")
    series: Optional[ModelSeries] = Relationship(back_populates="rates")
    
    @staticmethod
    async def get_rate_info(session: AsyncSession, model_id: str) -> Optional["ModelRate"]:
        """
        获取指定模型的完整费率对象
        """
        statement = select(ModelRate).where(ModelRate.model_id == model_id)
        result = await session.execute(statement)
        return result.scalars().first()

# 处理数据库连接 URL 协议，确保使用正确的异步驱动
db_url = DATABASE_URL
connect_args = {}

if db_url.startswith("sqlite"):
    if "aiosqlite" not in db_url:
        db_url = db_url.replace("sqlite://", "sqlite+aiosqlite://")
    connect_args["check_same_thread"] = False
elif db_url.startswith("postgresql"):
    if "asyncpg" not in db_url:
        db_url = db_url.replace("postgresql://", "postgresql+asyncpg://")

engine = create_async_engine(db_url, echo=False, connect_args=connect_args)

async def create_db_and_tables():
    async with engine.begin() as conn:
        await conn.run_sync(SQLModel.metadata.create_all)

async def get_async_session():
    async_session = sessionmaker(
        engine, class_=AsyncSession, expire_on_commit=False
    )
    async with async_session() as session:
        yield session
