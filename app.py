import json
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

st.set_page_config(page_title="Mudrex Paper Bot V7", page_icon="📈", layout="wide")
st.title("All-in-One BTC/ETH + New Futures Momentum Paper Bot V7")
st.caption("PAPER SIMULATION ONLY • Read-only Mudrex futures discovery • New-coin momentum paper simulation • No real orders")


def db_connect():
    con = sqlite3.connect(DB_PATH, timeout=20)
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
SCANNER_INTERVAL_SECONDS = 300
SCANNER_PAGE_SIZE = 20  # conservative page size; endpoint is paginated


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
    keys = {str(k).lower() for k in item.keys()}
    return bool(keys.intersection({"symbol", "asset_symbol", "trading_symbol", "instrument_symbol", "ticker"}))


def _find_asset_rows(node):
    """Find a list of asset objects across common JSON envelope shapes."""
    if isinstance(node, list):
        if node and any(_is_asset_row(x) for x in node):
            return [x for x in node if _is_asset_row(x)]
        for item in node:
            found = _find_asset_rows(item)
            if found:
                return found
    elif isinstance(node, dict):
        # Prefer conventional response envelope keys before searching all values.
        for key in ("data", "assets", "futures", "items", "results", "result"):
            if key in node:
                found = _find_asset_rows(node[key])
                if found:
                    return found
        for value in node.values():
            found = _find_asset_rows(value)
            if found:
                return found
    return []


def _first_present(row, names):
    lowered = {str(k).lower(): v for k, v in row.items()}
    for name in names:
        value = lowered.get(name.lower())
        if value is not None and value != "":
            return value
    return None


def _as_float(value):
    try:
        if value is None or value == "":
            return None
        return float(str(value).replace(",", ""))
    except (TypeError, ValueError):
        return None


def normalize_asset(row):
    symbol = _first_present(row, ("symbol", "asset_symbol", "trading_symbol", "instrument_symbol", "ticker"))
    if not symbol:
        return None
    symbol = str(symbol).strip().upper().replace(" ", "")
    if not symbol:
        return None
    price = _as_float(_first_present(row, ("price", "last_price", "mark_price", "last")))
    volume = _as_float(_first_present(row, ("volume", "volume_24h", "quote_volume", "quote_volume_24h", "vol")))
    change = _as_float(_first_present(row, ("change_perc", "change_percent", "price_change_percent", "price_change_perc", "change_24h")))
    return {
        "symbol": symbol,
        "name": str(_first_present(row, ("name", "base_asset", "underlying")) or ""),
        "price": price,
        "volume_24h": volume,
        "change_pct": change,
        "asset_id": str(_first_present(row, ("id", "asset_id", "uuid")) or ""),
        "raw": row,
    }


def fetch_mudrex_futures_assets(secret):
    """Paginate the official futures asset list. This function only makes GET requests."""
    headers = {"X-Authentication": secret, "Accept": "application/json"}
    all_rows = []
    offset = 0
    max_pages = 100
    for _ in range(max_pages):
        response = requests.get(
            MUDREX_ASSETS_URL,
            headers=headers,
            params={"sort": "popularity", "order": "desc", "offset": offset, "limit": SCANNER_PAGE_SIZE},
            timeout=20,
        )
        if response.status_code == 401:
            raise RuntimeError("Mudrex returned 401: API secret is invalid, expired, or pasted incorrectly in Streamlit Secrets.")
        if response.status_code == 403:
            raise RuntimeError("Mudrex returned 403: API access may be geo-restricted or require IP whitelisting. Contact Mudrex support; do not change API permissions to trading.")
        if response.status_code == 429:
            raise RuntimeError("Mudrex rate limit reached (429). Wait before scanning again.")
        response.raise_for_status()
        payload = response.json()
        if isinstance(payload, dict) and payload.get("success") is False:
            errors = payload.get("errors") or []
            message = errors[0].get("text", "Mudrex API reported an error") if errors and isinstance(errors[0], dict) else "Mudrex API reported an error"
            raise RuntimeError(str(message))
        page = _find_asset_rows(payload)
        if not page:
            if offset == 0:
                raise RuntimeError("Mudrex response did not contain a recognizable futures symbol list. API response format may have changed; no assets were stored.")
            break
        normalized = [normalize_asset(item) for item in page]
        normalized = [item for item in normalized if item]
        all_rows.extend(normalized)
        if len(page) < SCANNER_PAGE_SIZE:
            break
        offset += len(page)
    # Deduplicate by symbol while retaining first occurrence.
    unique = {}
    for row in all_rows:
        unique[row["symbol"]] = row
    return list(unique.values())


def load_scanner_cache():
    try:
        with db_connect() as con:
            row = con.execute("SELECT payload, updated_utc FROM scanner_state WHERE id=1").fetchone()
        if not row:
            return None, None
        return json.loads(row[0]), row[1]
    except Exception:
        return None, None


def save_scanner_cache(rows, scan_time_utc):
    safe_rows = [{k: v for k, v in row.items() if k != "raw"} for row in rows]
    with db_connect() as con:
        con.execute(
            "INSERT INTO scanner_state(id,payload,updated_utc) VALUES(1,?,?) ON CONFLICT(id) DO UPDATE SET payload=excluded.payload, updated_utc=excluded.updated_utc",
            (json.dumps(safe_rows, ensure_ascii=False, default=str), scan_time_utc),
        )


def update_seen_assets(rows, scan_time_utc):
    """Track first observation after scanner baseline, not an exchange listing date."""
    newly_observed = []
    with db_connect() as con:
        baseline_count = con.execute("SELECT COUNT(*) FROM seen_assets").fetchone()[0]
        for row in rows:
            symbol = row["symbol"]
            exists = con.execute("SELECT first_seen_utc FROM seen_assets WHERE symbol=?", (symbol,)).fetchone()
            if exists is None and baseline_count > 0:
                newly_observed.append({k: v for k, v in row.items() if k != "raw"})
            first_seen = exists[0] if exists else scan_time_utc
            payload = json.dumps({k: v for k, v in row.items() if k != "raw"}, ensure_ascii=False, default=str)
            con.execute(
                "INSERT INTO seen_assets(symbol,first_seen_utc,last_seen_utc,payload) VALUES(?,?,?,?) "
                "ON CONFLICT(symbol) DO UPDATE SET last_seen_utc=excluded.last_seen_utc,payload=excluded.payload",
                (symbol, first_seen, scan_time_utc, payload),
            )
    return newly_observed, baseline_count == 0


def newly_observed_symbols_after_baseline():
    """Return symbols added after the scanner's first baseline (not every baseline symbol)."""
    try:
        with db_connect() as con:
            rows = con.execute("SELECT symbol, first_seen_utc FROM seen_assets").fetchall()
        if not rows:
            return set()
        baseline = min(row[1] for row in rows if row[1])
        return {row[0] for row in rows if row[1] and row[1] > baseline}
    except Exception:
        return set()


def render_mudrex_scanner(force_scan=False):
    st.subheader("Mudrex futures listing & momentum scanner")
    st.caption("Read-only discovery. New-coin paper entries require completed-candle price momentum + volume expansion + RSI filters. No real orders are sent.")
    secret = get_mudrex_secret()
    if not secret:
        st.warning('Mudrex secret not found. In Streamlit Settings → Secrets, add: [mudrex] then api_secret = "YOUR_SECRET". Do not paste credentials in chat or GitHub.')
        return

    cached, cached_at = load_scanner_cache()
    now = datetime.now(ZoneInfo("UTC"))
    stale = True
    if cached_at:
        try:
            stale = (now - datetime.fromisoformat(cached_at.replace("Z", "+00:00"))).total_seconds() >= SCANNER_INTERVAL_SECONDS
        except Exception:
            stale = True

    newly_observed = []
    baseline_created = False
    scan_error = None
    if force_scan or stale or cached is None:
        try:
            rows = fetch_mudrex_futures_assets(secret)
            scan_time = now.isoformat()
            newly_observed, baseline_created = update_seen_assets(rows, scan_time)
            save_scanner_cache(rows, scan_time)
            cached = [{k: v for k, v in row.items() if k != "raw"} for row in rows]
            cached_at = scan_time
            st.success(f"Read-only Mudrex scan successful: {len(rows)} futures symbols received.")
        except requests.RequestException as exc:
            scan_error = f"Network/API request failed: {exc}"
        except Exception as exc:
            scan_error = str(exc)
    else:
        st.caption(f"Using cached symbol list from {cached_at}; next automatic scan after 5 minutes.")

    if scan_error:
        st.error(scan_error)
        if cached:
            st.info("Showing the last successfully saved symbol list. No new scan data was received.")
        else:
            return
    if not cached:
        st.info("No futures symbol list is cached yet.")
        return

    df = pd.DataFrame(cached)
    if "change_pct" not in df.columns:
        df["change_pct"] = None
    if "volume_24h" not in df.columns:
        df["volume_24h"] = None
    if "price" not in df.columns:
        df["price"] = None

    a, b, c = st.columns(3)
    a.metric("Tradable futures symbols", len(df))
    b.metric("Newly observed since baseline", len(newly_observed))
    c.metric("Last scan UTC", str(cached_at or "Not scanned")[:19])

    if baseline_created:
        st.info("Scanner baseline saved. Existing contracts are not labelled as new. Later additions will be labelled 'newly observed'.")
    if newly_observed:
        st.success("Newly observed contracts since the first scan baseline:")
        st.dataframe(pd.DataFrame(newly_observed), use_container_width=True, hide_index=True)
    else:
        st.caption("No newly observed contracts in this scan. 'Newly observed' means first seen by this scanner after its baseline, not a verified exchange launch timestamp.")

    # Snapshot momentum watch: display API-provided fields only; do not infer an entry.
    df["change_pct"] = pd.to_numeric(df["change_pct"], errors="coerce")
    df["volume_24h"] = pd.to_numeric(df["volume_24h"], errors="coerce")
    momentum = df[df["change_pct"].notna() & (df["change_pct"] >= 5)].sort_values("change_pct", ascending=False)
    if not momentum.empty:
        st.markdown("**High positive 24h change watch (not a buy signal)**")
        show_cols = [col for col in ("symbol", "name", "price", "change_pct", "volume_24h") if col in momentum.columns]
        st.dataframe(momentum[show_cols].head(20), use_container_width=True, hide_index=True)
    else:
        st.info("No assets currently meet the simple +5% 24h change watch threshold, or the API response does not provide that field.")

    show_cols = [col for col in ("symbol", "name", "price", "change_pct", "volume_24h", "asset_id") if col in df.columns]
    st.markdown("**Available Mudrex futures contracts**")
    st.dataframe(df[show_cols].sort_values("symbol"), use_container_width=True, hide_index=True)
    st.caption("The public docs do not expose a listing-created timestamp in the list endpoint. This scanner therefore detects symbols newly observed after its own baseline, not the exact original listing date. No scanner result triggers a trade.")



persisted, had_saved_state, db_error = load_state()
if "bot_state" not in st.session_state:
    st.session_state.bot_state = persisted
state = st.session_state.bot_state

with st.sidebar:
    st.header("Paper account settings")
    starting_equity = st.number_input("Starting equity (₹)", 1000.0, 1000000.0, float(state.get("starting_equity", 8000.0)), 500.0)
    inr_per_usdt = st.number_input("Indicative INR per USDT", 50.0, 150.0, 90.0, 0.5)
    risk_pct = st.slider("Risk per trade (%)", 0.1, 1.0, 0.5, 0.1)
    daily_loss_pct = st.slider("Daily loss stop (%)", 0.5, 3.0, 1.0, 0.5)
    max_trades_day = st.selectbox("Maximum entries per day", [1, 2, 3, 5, 10], index=4, help="Maximum simulated entries allowed per IST day. A valid signal and daily loss limit are still required.")
    stop_pct = st.slider("Stop distance (%)", 0.2, 1.5, 0.5, 0.1)
    reward_risk = st.slider("Target reward:risk", 1.0, 3.0, 2.0, 0.5)
    fee_pct = st.number_input("Estimated fee per side (%)", 0.0, 0.5, 0.06, 0.01)
    slippage_pct = st.number_input("Estimated slippage per side (%)", 0.0, 0.5, 0.02, 0.01)
    auto_refresh = st.checkbox("Auto-refresh every 60 seconds", True)
    st.caption("Settings affect future simulated fills. Existing open position keeps its saved stop/target.")
    force_symbol_scan = st.button("Refresh Mudrex futures list now", use_container_width=True)

state["starting_equity"] = float(starting_equity)
if auto_refresh:
    st_autorefresh(interval=60_000, limit=None, key="v3_refresh")


def event(message):
    state["events"].append(f"{datetime.now(IST).strftime('%Y-%m-%d %H:%M:%S')} IST — {message}")
    state["events"] = state["events"][-200:]


def fetch_candles(symbol):
    now = int(time.time())
    pair = SYMBOLS.get(symbol)
    if pair is None and symbol.endswith("USDT") and len(symbol) > 4:
        pair = f"{symbol[:-4]}/USDT"
    if pair is None:
        raise ValueError(f"Unsupported market-data symbol format: {symbol}")
    params = {"assets": pair, "aggregation": INTERVAL, "start_time": now - 600 * 300, "end_time": now}
    response = requests.get(BASE, params=params, timeout=20)
    response.raise_for_status()
    payload = response.json()
    wanted = {pair.lower(), pair.replace("/", "").lower(), symbol.lower()}

    def find_list(obj):
        if isinstance(obj, list):
            if obj and ((isinstance(obj[0], (list, tuple)) and len(obj[0]) >= 6) or
                        (isinstance(obj[0], dict) and any(k in obj[0] for k in ("open", "o")))):
                return obj
            for value in obj:
                found = find_list(value)
                if found is not None: return found
        elif isinstance(obj, dict):
            for key in list(wanted) + ["data", "result", "klines", "candles", "prices"]:
                if key in obj:
                    found = find_list(obj[key])
                    if found is not None: return found
            for value in obj.values():
                found = find_list(value)
                if found is not None: return found
        return None

    candles = find_list(payload)
    if candles is None:
        raise ValueError(f"No candle list found for {symbol}; response shape changed")
    rows = []
    for item in candles:
        if isinstance(item, dict):
            rows.append([item.get("open_time", item.get("t", item.get("timestamp"))), item.get("open", item.get("o")),
                         item.get("high", item.get("h")), item.get("low", item.get("l")), item.get("close", item.get("c")), item.get("volume", item.get("v", 0))])
        else:
            rows.append(list(item[:6]))
    df = pd.DataFrame(rows, columns=["time", "open", "high", "low", "close", "volume"])
    for col in df.columns: df[col] = pd.to_numeric(df[col], errors="coerce")
    median = df["time"].dropna().median()
    df["time"] = pd.to_datetime(df["time"], unit="ms" if median > 10_000_000_000 else "s", utc=True)
    df = df.dropna().drop_duplicates("time").sort_values("time").reset_index(drop=True)
    now_utc = pd.Timestamp.now(tz="UTC")
    df = df[df["time"] + pd.Timedelta(minutes=CANDLE_MINUTES) <= now_utc].reset_index(drop=True)
    if len(df) < 50: raise ValueError(f"Only {len(df)} completed candles received; need at least 50")
    return df


def indicators(df):
    out = df.copy()
    out["ema9"] = out.close.ewm(span=9, adjust=False).mean()
    out["ema21"] = out.close.ewm(span=21, adjust=False).mean()
    delta = out.close.diff()
    gain = delta.clip(lower=0).ewm(alpha=1/14, adjust=False).mean()
    loss = (-delta.clip(upper=0)).ewm(alpha=1/14, adjust=False).mean()
    rs = gain / loss.replace(0, float("nan"))
    out["rsi"] = (100 - 100 / (1 + rs)).fillna(50)
    return out


def signal_for(df):
    prev, cur = df.iloc[-2], df.iloc[-1]
    up = prev.ema9 <= prev.ema21 and cur.ema9 > cur.ema21
    down = prev.ema9 >= prev.ema21 and cur.ema9 < cur.ema21
    return "LONG" if up and 50 <= cur.rsi <= 70 else "EXIT" if down else "WAIT"


def pump_momentum_check(frame):
    """Conservative paper-only filter: completed 5m candle, short momentum and volume expansion."""
    if len(frame) < 25:
        return {"signal": "WAIT", "reason": "Need at least 25 completed 5m candles", "return_3bar_pct": None, "volume_ratio": None}
    last = frame.iloc[-1]
    reference = float(frame.iloc[-4].close)
    avg_volume = float(frame.iloc[-21:-1].volume.mean())
    volume_ratio = float(last.volume / avg_volume) if avg_volume > 0 else 0.0
    return_3bar_pct = (float(last.close) / reference - 1.0) * 100 if reference > 0 else 0.0
    ok = return_3bar_pct >= 1.5 and volume_ratio >= 2.0 and 55 <= float(last.rsi) <= 80
    reasons = []
    if return_3bar_pct < 1.5: reasons.append("3-bar price momentum below 1.5%")
    if volume_ratio < 2.0: reasons.append("volume below 2.0x recent average")
    if not 55 <= float(last.rsi) <= 80: reasons.append("RSI outside 55–80 range")
    return {"signal": "PAPER LONG" if ok else "WAIT", "reason": "All momentum filters passed" if ok else "; ".join(reasons),
            "return_3bar_pct": return_3bar_pct, "volume_ratio": volume_ratio}


def close_position(price, reason, candle_id):
    pos = state["position"]
    if not pos: return
    fill = float(price) * (1 - slippage_pct / 100)
    gross = (fill - pos["entry_fill"]) * pos["qty"]
    exit_fee = fill * pos["qty"] * fee_pct / 100
    net_usdt = gross - pos["entry_fee"] - exit_fee
    net_inr = net_usdt * inr_per_usdt
    state["daily_realized_inr"] += net_inr
    state["trades"].append({"entry_time_utc": pos["entry_time"], "exit_time_utc": candle_id,
        "symbol": pos["symbol"], "side": "LONG", "entry_fill": round(pos["entry_fill"], 6),
        "exit_fill": round(fill, 6), "quantity": round(pos["qty"], 8), "reason": reason,
        "net_pnl_usdt": round(net_usdt, 6), "net_pnl_inr_est": round(net_inr, 2)})
    event(f"{pos['symbol']} paper exit ({reason}); estimated net P&L ₹{net_inr:,.2f}")
    state["position"] = None


def process_candle(symbol, frame, signal_override=None, stop_distance_pct=None, risk_override=None):
    candle = frame.iloc[-1]
    candle_id = str(candle.time)
    if state["last_processed"].get(symbol) == candle_id: return
    state["last_processed"][symbol] = candle_id
    sig = signal_override if signal_override is not None else signal_for(frame)
    state["last_decisions"][symbol] = {"candle": candle_id, "signal": sig, "close": float(candle.close), "rsi": float(candle.rsi)}
    pos = state["position"]
    if pos and pos["symbol"] == symbol:
        if float(candle.low) <= pos["stop"]: close_position(pos["stop"], "STOP", candle_id)
        elif float(candle.high) >= pos["target"]: close_position(pos["target"], "TARGET", candle_id)
        elif sig == "EXIT": close_position(float(candle.close), "EMA EXIT", candle_id)
        return
    if state["position"] is not None: return
    daily_limit = starting_equity * daily_loss_pct / 100
    if state["daily_realized_inr"] <= -daily_limit or state["daily_trade_count"] >= max_trades_day or sig != "LONG": return
    raw = float(candle.close)
    entry = raw * (1 + slippage_pct / 100)
    applied_stop_pct = float(stop_distance_pct if stop_distance_pct is not None else stop_pct)
    applied_risk_pct = float(risk_override if risk_override is not None else risk_pct)
    stop = raw * (1 - applied_stop_pct / 100)
    target = raw + (raw - stop) * reward_risk
    risk_inr = starting_equity * applied_risk_pct / 100
    risk_usdt = risk_inr / inr_per_usdt
    unit_risk = (entry - stop) + (entry + stop) * fee_pct / 100
    qty = risk_usdt / unit_risk if unit_risk > 0 else 0
    if qty <= 0: return
    entry_fee = entry * qty * fee_pct / 100
    state["position"] = {"symbol": symbol, "entry_time": candle_id, "entry_fill": entry, "qty": qty,
                         "stop": stop, "target": target, "entry_fee": entry_fee}
    state["daily_trade_count"] += 1
    event(f"{symbol} paper LONG opened at {entry:,.4f}; stop {stop:,.4f}; target {target:,.4f}")


if state["day"] != datetime.now(IST).date().isoformat():
    state["day"] = datetime.now(IST).date().isoformat()
    state["daily_realized_inr"] = 0.0
    state["daily_trade_count"] = 0
    event("New IST trading day; daily guards reset. Existing position retained.")

market, errors = {}, {}
for sym in SYMBOLS:
    try: market[sym] = indicators(fetch_candles(sym))
    except Exception as exc: errors[sym] = str(exc)
state["error_state"] = errors
if market:
    state["last_success_utc"] = datetime.now(ZoneInfo("UTC")).isoformat()
    if not state["initialized"]:
        for sym, frame in market.items(): state["last_processed"][sym] = str(frame.iloc[-1].time)
        state["initialized"] = True
        event("Monitoring initialized; waiting for next completed 5-minute candle.")
    else:
        for sym, frame in market.items(): process_candle(sym, frame)
    save_state(state)
else:
    st.error("Market data unavailable. No trading decision was made.")
    save_state(state)

if db_error:
    st.error(f"Could not read saved state: {db_error}. A fresh in-memory state is being used; do not assume old trade is restored.")
if errors:
    with st.expander("Market data errors", expanded=True):
        for sym, msg in errors.items(): st.error(f"{sym}: {msg}")

st.success("Saved paper state loaded from SQLite." if had_saved_state else "New paper account state initialized.")
st.info("Automatic paper mode only. No real orders are sent. Decisions use completed 5-minute candles.")

pos = state["position"]
cols = st.columns(4)
cols[0].metric("Paper starting equity", f"₹{starting_equity:,.2f}")
cols[1].metric("Today's realized P&L", f"₹{state['daily_realized_inr']:,.2f}")
cols[2].metric("Entries today", f"{state['daily_trade_count']}/{max_trades_day}")
cols[3].metric("Completed trades saved", str(len(state["trades"])))

st.subheader("Open paper position")
if pos:
    latest = float(market[pos["symbol"]].iloc[-1].close) if pos["symbol"] in market else pos["entry_fill"]
    mark = latest * (1 - slippage_pct / 100)
    unreal = ((mark - pos["entry_fill"]) * pos["qty"] - pos["entry_fee"] - mark * pos["qty"] * fee_pct / 100) * inr_per_usdt
    st.write(f"**{pos['symbol']} LONG** · Entry {pos['entry_fill']:,.4f} · Stop {pos['stop']:,.4f} · Target {pos['target']:,.4f}")
    st.metric("Estimated unrealized P&L", f"₹{unreal:,.2f}")
else: st.write("No open paper position.")

st.subheader("Market and strategy diagnostics")
for sym in SYMBOLS:
    if sym not in market: continue
    frame = market[sym]; c = frame.iloc[-1]
    decision = state["last_decisions"].get(sym, {})
    with st.expander(sym, expanded=True):
        a, b, d = st.columns(3)
        a.metric("Last completed close", f"{c.close:,.4f}")
        b.metric("Current signal", signal_for(frame))
        d.metric("RSI 14", f"{c.rsi:.1f}")
        st.write(f"EMA 9: **{c.ema9:,.4f}** · EMA 21: **{c.ema21:,.4f}**")
        st.caption(f"Latest candle UTC: {c.time} | Last processed UTC: {decision.get('candle', 'Not processed')}")
        st.line_chart(frame.set_index("time")[["close", "ema9", "ema21"]].tail(120))

st.subheader("Persistent paper trade history")
if state["trades"]:
    history = pd.DataFrame(state["trades"])
    st.dataframe(history, use_container_width=True, hide_index=True)
    st.download_button("Download trade history CSV", history.to_csv(index=False).encode(), "mudrex_v5_paper_trade_history.csv", "text/csv")
else: st.info("No completed paper trades saved yet. Open position is shown separately above.")

st.subheader("Bot health")
h1, h2, h3 = st.columns(3)
h1.metric("Database file", "Available" if DB_PATH.exists() else "Initializing")
h2.metric("Last successful data fetch (UTC)", state.get("last_success_utc") or "Not yet")
h3.metric("Auto-refresh", "ON" if auto_refresh else "OFF")
st.caption(f"SQLite path: {DB_PATH.name} · Last processed candles: {json.dumps(state['last_processed'])}")

st.subheader("Recent bot events")
if state["events"]:
    for item in reversed(state["events"][-20:]): st.write("• " + item)
else: st.write("No events recorded yet.")

render_mudrex_scanner(force_scan=force_symbol_scan)

# ---------------- New-contract momentum paper simulation ----------------
st.subheader("New-contract pump radar · paper-only")
st.caption("Only contracts present in the Mudrex futures list are considered. 'Newly observed' means added after this scanner's saved baseline, not a verified exchange listing date.")
scanner_rows, scanner_updated = load_scanner_cache()
new_symbols = newly_observed_symbols_after_baseline()
pump_rows = []
scan_candidates = []
if scanner_rows:
    for item in scanner_rows:
        symbol = str(item.get("symbol", "")).upper()
        if not symbol.endswith("USDT") or symbol in SYMBOLS:
            continue
        change = item.get("change_pct")
        try:
            change_value = float(change) if change is not None else None
        except (TypeError, ValueError):
            change_value = None
        if symbol in new_symbols or (change_value is not None and change_value >= 5.0):
            scan_candidates.append((symbol, change_value, item))

# Always include an open dynamic position so its simulated stop/target can still be evaluated.
open_symbol = (state.get("position") or {}).get("symbol")
if open_symbol and open_symbol not in SYMBOLS and open_symbol.endswith("USDT"):
    if all(x[0] != open_symbol for x in scan_candidates):
        scan_candidates.insert(0, (open_symbol, None, {"symbol": open_symbol, "name": "Open paper position"}))

# Prioritize the currently open position so stop/target monitoring cannot be crowded out.
# Then prioritize newly observed contracts, followed by API-provided 24h gain.
scan_candidates.sort(key=lambda x: (0 if x[0] == open_symbol else 1, x[0] not in new_symbols,
                                    -(x[1] if x[1] is not None else -999)))
scan_candidates = scan_candidates[:8]
for symbol, change_value, meta in scan_candidates:
    try:
        frame = indicators(fetch_candles(symbol))
        pump = pump_momentum_check(frame)
        candle_id = str(frame.iloc[-1].time)
        existing = state.get("position")
        is_open_symbol = bool(existing and existing.get("symbol") == symbol)
        if is_open_symbol:
            # Use normal EMA bearish cross to exit, while stop/target remain primary exits.
            process_candle(symbol, frame, signal_override=signal_for(frame), stop_distance_pct=1.5, risk_override=0.25)
        elif state.get("position") is None:
            process_candle(symbol, frame, signal_override=("LONG" if pump["signal"] == "PAPER LONG" else "WAIT"),
                           stop_distance_pct=1.5, risk_override=0.25)
        else:
            # Mark the candle processed without opening a second simultaneous position.
            state.setdefault("last_processed", {})[symbol] = candle_id
            state.setdefault("last_decisions", {})[symbol] = {"candle": candle_id, "signal": "WAIT - one open position limit",
                "close": float(frame.iloc[-1].close), "rsi": float(frame.iloc[-1].rsi)}
        # Preserve scanner diagnostics alongside the core strategy decision.
        state.setdefault("last_decisions", {}).setdefault(symbol, {})
        state["last_decisions"][symbol].update({"pump_signal": pump["signal"], "pump_reason": pump["reason"],
            "return_3bar_pct": pump["return_3bar_pct"], "volume_ratio": pump["volume_ratio"],
            "change_24h_pct": change_value, "newly_observed": symbol in new_symbols})
        pump_rows.append({"symbol": symbol, "newly_observed": symbol in new_symbols, "change_24h_pct": change_value,
            "3-bar_change_pct": round(pump["return_3bar_pct"], 2) if pump["return_3bar_pct"] is not None else None,
            "volume_vs_20bar_avg": round(pump["volume_ratio"], 2) if pump["volume_ratio"] is not None else None,
            "RSI": round(float(frame.iloc[-1].rsi), 1), "paper_signal": pump["signal"], "reason": pump["reason"]})
    except Exception as exc:
        pump_rows.append({"symbol": symbol, "newly_observed": symbol in new_symbols, "paper_signal": "DATA UNAVAILABLE", "reason": str(exc)[:180]})

save_state(state)
if pump_rows:
    st.dataframe(pd.DataFrame(pump_rows), use_container_width=True, hide_index=True)
else:
    st.info("No newly observed contracts or assets with +5% 24h change are currently available for the momentum radar. This is not a reason to force a trade.")

st.warning("IMPORTANT: Paper mode only. The new-contract radar can paper-enter only when a completed 5-minute candle has at least +1.5% 3-bar momentum, volume at least 2.0x the preceding 20-candle average, and RSI 55–80. It uses a simulated 1.5% stop, 3.0% target and 0.25% equity risk. No real orders are sent. SQLite on Streamlit Community Cloud is not guaranteed to survive container replacement, rebuilds or redeploys; export CSV backups. Streamlit Cloud is not an always-on execution service.")
st.caption("BTC/ETH strategy: EMA 9/21 bullish crossover + RSI 50–70. New-contract strategy: volume/momentum/RSI filter. Both are long-only paper simulations on completed 5-minute candles; if stop and target are touched in one candle, stop is assumed first.")
