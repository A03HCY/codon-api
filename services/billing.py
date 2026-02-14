from decimal import Decimal
from typing import Optional
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import sessionmaker
from sqlmodel import select

from model import Log, Account, Key, engine, ModelConfig

def calculate_cost(p_tokens: int, c_tokens: int, config: ModelConfig) -> Decimal:
    """
    根据 p_tokens, c_tokens 与 ModelRate 和 ChannelModel 的倍率计算扣费。
    ModelRate 使用单位为 /K。
    使用 Decimal 进行高精度计算，不保留 round(..., 6)
    """
    # 确保所有数字都是 Decimal 类型
    p_dec = Decimal(p_tokens)
    c_dec = Decimal(c_tokens)
    k_unit = Decimal(1000)
    
    base_cost = (p_dec * config.input_rate + c_dec * config.output_rate) / k_unit
    total_cost = base_cost * config.rate_multiplier
    
    # 可以在最后才做一次量化，比如保留8位小数，或者直接返回高精度
    return total_cost

async def commit_billing(
    key_id: int,
    account_id: int,
    channel_id: Optional[int],
    model_name: str,
    prompt_tokens: int,
    completion_tokens: int,
    cost: Decimal,
    error_msg: Optional[str] = None
):
    """
    原子性扣费与日志记录。
    使用独立的 Session，与 Request 生命周期解耦。
    """
    async_session = sessionmaker(
        engine, class_=AsyncSession, expire_on_commit=False
    )
    
    async with async_session() as session:
        try:
            # 判断是否为 PostgreSQL，如果是则使用 with_for_update 进行行级锁
            # 如果是 SQLite，则不使用锁（因为库级锁在事务中自动处理）
            dialect_name = session.bind.dialect.name
            
            stmt_acc = select(Account).where(Account.id == account_id)
            stmt_key = select(Key).where(Key.id == key_id)
            
            if dialect_name == 'postgresql':
                stmt_acc = stmt_acc.with_for_update()
                stmt_key = stmt_key.with_for_update()
            
            account_res = await session.execute(stmt_acc)
            account = account_res.scalars().one()
            
            key_res = await session.execute(stmt_key)
            key = key_res.scalars().one()
            
            # 4. 执行扣费逻辑
            account.balance -= cost
            account.total_call_count += 1
            key.used_quota += cost
            key.call_count += 1
            
            # 5. 创建日志
            new_log = Log(
                model=model_name,
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                total_cost=cost,
                user_id=account_id,
                channel_id=channel_id,
                key_id=key_id,
                error_message=error_msg
            )
            session.add(new_log)
            
            # 6. 标记修改
            session.add(account)
            session.add(key)
            
            # 7. 提交事务 (原子性提交：要么全成功，要么全失败)
            await session.commit()
            
            print(f"Billing Success: Cost={cost}, New Balance={account.balance}")
                
        except Exception as e:
            print(f"Billing Transaction Failed: {e}")
            await session.rollback()
            
            # 即使扣费失败，也必须记录日志 (使用同一 Session 记录错误，因为事务已回滚)
            try:
                error_log = Log(
                    model=model_name,
                    prompt_tokens=prompt_tokens,
                    completion_tokens=completion_tokens,
                    total_cost=cost, # 记录原本应该扣除的费用
                    user_id=account_id,
                    channel_id=channel_id,
                    key_id=key_id,
                    error_message=f"Billing Failed: {str(e)}"
                )
                session.add(error_log)
                await session.commit()
            except Exception as log_e:
                print(f"CRITICAL: Failed to save error log: {log_e}")
