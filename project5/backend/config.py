from pathlib import Path
import os
from dotenv import load_dotenv
from sqlalchemy import URL

ROOT = Path(__file__).resolve().parents[1]
load_dotenv(ROOT / '.env')
SOURCE_BASE_URL = os.getenv('SOURCE_BASE_URL', 'http://127.0.0.1:9000').rstrip('/')
DATABASE_URL = URL.create('mysql+pymysql', username=os.getenv('MYSQL_USER', 'root'),
    password=os.getenv('MYSQL_PASSWORD', ''), host=os.getenv('MYSQL_HOST', '127.0.0.1'),
    port=int(os.getenv('MYSQL_PORT', '3306')), database=os.getenv('MYSQL_DATABASE', 'joblens'),
    query={'charset': 'utf8mb4'})
RAW_DIR = ROOT / 'data' / 'raw'
LOG_DIR = ROOT / 'logs'
