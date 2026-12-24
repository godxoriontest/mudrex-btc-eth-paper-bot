import json
from itertools import product
from concurrent.futures import ThreadPoolExecutor, as_completed
import numpy as np
import sqlite3
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd
import requests
import streamlit as st
from streamlit_autorefresh import st_autorefresh

APP_DIR = Path(__file__).resolve().parent
DB_PATH = APP_DIR / "paper_bot_state.sqlite3"
BASE = "https://trade.mudrex.com/fapi/v1/price/kline"
SYMBOLS = {"BTCUSDT": "BTC/USDT", "ETHUSDT": "ETH/USDT"}
INTERVAL = "5t"
CANDLE_MINUTES = 5
IST = ZoneInfo("Asia/Kolkata")
DEFAULT_STATE = {
    "position": None, "trades": [], "last_processed": {}, "initialized": False,
    "day": datetime.now(IST).date().isoformat(), "daily_realized_inr": 0.0,
    "daily_trade_count": 0, "events": [], "last_decisions": {}, "last_success_utc": None,
    "error_state": {}, "starting_equity": 8000.0,
}

st.set_page_config(page_title="Mudrex Turbo Final Paper Test V9", page_icon="📈", layout="wide")
st.title("Turbo All-in-One BTC/ETH + New Futures + 1,000-Strategy Test Lab V9")
st.caption("PAPER SIMULATION ONLY • Cached market data • Parallel shortlisted coin scans • Read-only Mudrex futures discovery • New-coin momentum paper simulation • No real orders")


def db_connect():
    con = sqlite3.connect(DB_PATH, timeout=20)
    con.execute("PRAGMA journal_mode=WAL")
