from dotenv import load_dotenv
import os

load_dotenv()

API_URL = os.getenv('API_URL')
API_KEY = os.getenv('API_KEY')
DATABASE_URL = os.getenv('DATABASE_URL', 'sqlite:///./db.sqlite')
SECRET_KEY = os.getenv('SECRET_KEY')
ALGORITHM = os.getenv('ALGORITHM', 'HS256')
ACCESS_TOKEN_EXPIRE_MINUTES = int(os.getenv('ACCESS_TOKEN_EXPIRE_MINUTES', 30))

def refresh_env():
    global API_URL, API_KEY, DATABASE_URL, SECRET_KEY, ALGORITHM, ACCESS_TOKEN_EXPIRE_MINUTES
    load_dotenv(override=True)
    API_URL = os.getenv('API_URL')
    API_KEY = os.getenv('API_KEY')
    DATABASE_URL = os.getenv('DATABASE_URL', 'sqlite:///./db.sqlite')
    SECRET_KEY = os.getenv('SECRET_KEY')
    ALGORITHM = os.getenv('ALGORITHM', 'HS256')
    ACCESS_TOKEN_EXPIRE_MINUTES = int(os.getenv('ACCESS_TOKEN_EXPIRE_MINUTES', 30))
    return API_URL, API_KEY, DATABASE_URL, SECRET_KEY, ALGORITHM, ACCESS_TOKEN_EXPIRE_MINUTES
