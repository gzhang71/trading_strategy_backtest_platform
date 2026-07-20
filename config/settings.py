import os
from urllib.parse import quote_plus

from dotenv import load_dotenv

load_dotenv()

DB_HOST = os.getenv("DB_HOST", "localhost")
DB_PORT = int(os.getenv("DB_PORT", "3306"))
DB_USER = os.getenv("DB_USER", "root")
DB_PASSWORD = os.getenv("DB_PASSWORD", "")
DB_NAME = os.getenv("DB_NAME", "trading_backtest")

POLYGON_API_KEY = os.getenv("POLYGON_API_KEY", "")

INITIAL_CAPITAL = float(os.getenv("INITIAL_CAPITAL", "100000"))
COMMISSION_RATE = float(os.getenv("COMMISSION_RATE", "0.001"))

DATABASE_URL = os.getenv(
    "DATABASE_URL",
    (
        f"mysql+pymysql://{quote_plus(DB_USER)}:{quote_plus(DB_PASSWORD)}"
        f"@{DB_HOST}:{DB_PORT}/{DB_NAME}"
    ),
)
