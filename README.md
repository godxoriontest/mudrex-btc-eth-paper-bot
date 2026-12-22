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

st.set_page_config(page_title="BTC / ETH Auto Paper Bot V3", page_icon="📈", layout="wide")
st.title("BTC / ETH — Automatic Paper Trading V3")
st.caption("PAPER SIMULATION ONLY • No API key • No real orders • Long-only • SQLite state recovery")


def db_connect():
    con = sqlite3.connect(DB_PATH, timeout=20)
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("CREATE TABLE IF NOT EXISTS bot_state (id INTEGER PRIMARY KEY CHECK(id=1), payload TEXT NOT NULL, updated_utc TEXT NOT NULL)")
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
    max_trades_day = st.selectbox("Maximum entries per day", [1, 2, 3], index=1)
    stop_pct = st.slider("Stop distance (%)", 0.2, 1.5, 0.5, 0.1)
    reward_risk = st.slider("Target reward:risk", 1.0, 3.0, 2.0, 0.5)
    fee_pct = st.number_input("Estimated fee per side (%)", 0.0, 0.5, 0.06, 0.01)
    slippage_pct = st.number_input("Estimated slippage per side (%)", 0.0, 0.5, 0.02, 0.01)
    auto_refresh = st.checkbox("Auto-refresh every 60 seconds", True)
    st.caption("Settings affect future simulated fills. Existing open position keeps its saved stop/target.")

state["starting_equity"] = float(starting_equity)
if auto_refresh:
    st_autorefresh(interval=60_000, limit=None, key="v3_refresh")


def event(message):
    state["events"].append(f"{datetime.now(IST).strftime('%Y-%m-%d %H:%M:%S')} IST — {message}")
    state["events"] = state["events"][-200:]


def fetch_candles(symbol):
    now = int(time.time())
    params = {"assets": SYMBOLS[symbol], "aggregation": INTERVAL, "start_time": now - 600 * 300, "end_time": now}
    response = requests.get(BASE, params=params, timeout=20)
    response.raise_for_status()
    payload = response.json()
    wanted = {SYMBOLS[symbol].lower(), symbol.lower()}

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


def process_candle(symbol, frame):
    candle = frame.iloc[-1]
    candle_id = str(candle.time)
    if state["last_processed"].get(symbol) == candle_id: return
    state["last_processed"][symbol] = candle_id
    sig = signal_for(frame)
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
    stop = raw * (1 - stop_pct / 100)
    target = raw + (raw - stop) * reward_risk
    risk_inr = starting_equity * risk_pct / 100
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
    st.download_button("Download trade history CSV", history.to_csv(index=False).encode(), "mudrex_v3_trade_history.csv", "text/csv")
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

st.warning("IMPORTANT: SQLite improves recovery across ordinary app reruns, but Streamlit Community Cloud local files may be ephemeral across container replacement, redeploys, or rebuilds. This is not guaranteed durable storage. Download CSV backups regularly. Browser-based refresh is not an always-on execution service; app sleep means no monitoring while asleep. Never rely on this for live funds.")
st.caption("Strategy: EMA 9/21 bullish crossover + RSI 50–70; long-only; 5-minute completed candles. If stop and target are touched in one candle, stop is assumed first.")
