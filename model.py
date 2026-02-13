import bcrypt
from datetime import datetime
from typing   import List, Optional
from sqlmodel import Field, Relationship, SQLModel, create_engine, Session, select

class Account(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    name: str = Field(index=True, unique=True)
    
    # 存储哈希后的密码 (字符串形式)
    hashed_password: str = Field()

    balance: float = Field(default=0.0)
    is_active: bool = Field(default=True)

    keys: List['Key'] = Relationship(back_populates='account')

    @staticmethod
    def hash_password(password: str) -> str:
        """加密：将明文密码转换为哈希字符串"""
        # bcrypt 需要 bytes 类型
        pwd_bytes = password.encode('utf-8')
        salt = bcrypt.gensalt()
        hashed = bcrypt.hashpw(pwd_bytes, salt)
        # 存入数据库时转回字符串
        return hashed.decode('utf-8')

    @staticmethod
    def verify_account(session: Session, name: str, password: str) -> Optional["Account"]:
        """验证：检查账号名和密码是否匹配"""
        statement = select(Account).where(Account.name == name)
        account = session.exec(statement).first()
        
        if not account or not account.is_active:
            return None
            
        # 验证密码
        # bcrypt.checkpw(明文bytes, 哈希bytes)
        password_bytes = password.encode('utf-8')
        hashed_bytes = account.hashed_password.encode('utf-8')
        
        if bcrypt.checkpw(password_bytes, hashed_bytes):
            return account
            
        return None

class Key(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    key: str = Field(index=True, unique=True)
    label: str
    is_enabled: bool = Field(default=True)
    account_id: int = Field(foreign_key='account.id')

    account: Optional[Account] = Relationship(back_populates='keys')
    logs: List['Log'] = Relationship(back_populates='key')

class Log(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    model: str
    prompt_tokens: int = Field(default=0)
    completion_tokens: int = Field(default=0)
    total_cost: float = Field(default=0.0)
    
    created_at: datetime = Field(default_factory=datetime.now)
    
    key_id: Optional[int] = Field(default=None, foreign_key="key.id")
    key: Optional[Key] = Relationship(back_populates="logs")

class ModelRate(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    
    # 用户请求的模型 ID
    model_id: str = Field(index=True, unique=True)
    # 映射到后端的真实 ID
    model_id_map: str = Field()
    input_rate: float = Field(default=0.0, description="输入/提示词费率")
    output_rate: float = Field(default=0.0, description="输出/补全费率")

    @staticmethod
    def get_map(session: Session, model_id: str) -> str:
        """
        根据输入的 model_id 获取映射后的 model_id_map。
        如果数据库中不存在该配置，则默认返回原始的 model_id。
        """
        statement = select(ModelRate).where(ModelRate.model_id == model_id)
        result = session.exec(statement).first()
        
        if result: return result.model_id_map
        return model_id
    
    @staticmethod
    def get_rate_info(session: Session, model_id: str) -> Optional["ModelRate"]:
        """
        获取指定模型的完整费率对象
        """
        statement = select(ModelRate).where(ModelRate.model_id == model_id)
        return session.exec(statement).first()


sqlite_file = './db.sqlite'
sqlite_url  = f'sqlite:///{sqlite_file}'

engine = create_engine(sqlite_url, echo=False, connect_args={"check_same_thread": False})

def create_db_and_tables():
    SQLModel.metadata.create_all(engine)

def get_session():
    with Session(engine) as session:
        yield session