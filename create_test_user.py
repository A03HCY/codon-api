import asyncio
from sqlmodel import select
from model import Account, get_async_session, create_db_and_tables, engine

async def create_user():
    # Ensure tables exist
    await create_db_and_tables()
    
    async for session in get_async_session():
        # Check if user exists
        statement = select(Account).where(Account.name == "admin")
        result = await session.execute(statement)
        user = result.scalars().first()
        
        if user:
            print("User 'admin' already exists.")
            return

        print("Creating user 'admin'...")
        hashed_pwd = await Account.hash_password("password")
        new_user = Account(name="admin", hashed_password=hashed_pwd)
        session.add(new_user)
        await session.commit()
        print("User 'admin' created with password 'password'")
        return

if __name__ == "__main__":
    asyncio.run(create_user())
