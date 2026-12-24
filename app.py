    con.execute("PRAGMA journal_mode=WAL")
    con.execute("CREATE TABLE IF NOT EXISTS bot_state (id INTEGER PRIMARY KEY CHECK(id=1), payload TEXT NOT NULL, updated_utc TEXT NOT NULL)")
    con.execute("CREATE TABLE IF NOT EXISTS scanner_state (id INTEGER PRIMARY KEY CHECK(id=1), payload TEXT NOT NULL, updated_utc TEXT NOT NULL)")
    con.execute("CREATE TABLE IF NOT EXISTS seen_assets (symbol TEXT PRIMARY KEY, first_seen_utc TEXT NOT NULL, last_seen_utc TEXT NOT NULL, payload TEXT NOT NULL)")
    return con


def load_state():
    try:
        with db_connect() as con:
            row = con.execute("SELECT payload FROM bot_state WHERE id=1").fetchone()
        if row:
            loaded = json.loads(row[0])
            state = DEFAULT_STATE.copy()
            state.update(loaded)
            return state, True, None
        return DEFAULT_STATE.copy(), False, None
    except Exception as exc:
        return DEFAULT_STATE.copy(), False, str(exc)


def save_state(state):
    payload = json.dumps(state, ensure_ascii=False, default=str)
    with db_connect() as con:
        con.execute("INSERT INTO bot_state(id,payload,updated_utc) VALUES(1,?,?) ON CONFLICT(id) DO UPDATE SET payload=excluded.payload, updated_utc=excluded.updated_utc",
                    (payload, datetime.now(ZoneInfo("UTC")).isoformat()))



# ---------------- Mudrex futures discovery: authenticated GET only ----------------
MUDREX_ASSETS_URL = "https://trade.mudrex.com/fapi/v1/futures"
SCANNER_INTERVAL_SECONDS = 600
SCANNER_PAGE_SIZE = 500  # fetch most contracts in 1-2 requests instead of dozens


def get_mudrex_secret():
    """Read the secret from Streamlit Secrets without ever printing it."""
    try:
        value = st.secrets["mudrex"]["api_secret"]
        return str(value).strip() if value else ""
    except Exception:
        return ""


def _is_asset_row(item):
    if not isinstance(item, dict):
        return False
