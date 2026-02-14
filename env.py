from dotenv import load_dotenv
import os

load_dotenv()

API_URL = os.getenv('API_URL')
API_KEY = os.getenv('API_KEY')
DATABASE_URL = os.getenv('DATABASE_URL', 'sqlite:///./db.sqlite')

def refresh_env():
    global API_URL, API_KEY, DATABASE_URL
    load_dotenv(override=True)
    API_URL = os.getenv('API_URL')
    API_KEY = os.getenv('API_KEY')
    DATABASE_URL = os.getenv('DATABASE_URL', 'sqlite:///./db.sqlite')
    return API_URL, API_KEY, DATABASE_URL
