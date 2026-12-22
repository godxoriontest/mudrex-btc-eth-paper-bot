import time
from datetime import datetime, timezone
import requests
import pandas as pd
import streamlit as st

BASE = "https://trade.mudrex.com/fapi/v1/price/kline"
SYMBOLS = {"BTCUSDT": "BTC/USDT", "ETHUSDT": "ETH/USDT"}
INTERVAL = "5t"
START_EQUITY = 8000.0  # illustrative paper equity in INR; change in sidebar

st.set_page_config(page_title="BTC / ETH Paper Bot", page_icon="📈", layout="wide")
st.title("BTC / ETH — Paper Trading Dashboard")
st.caption("Simulation only • No Mudrex API key • No real orders are sent")

with st.sidebar:
    st.header("Paper settings")
    equity = st.number_input("Starting paper equity (₹)", min_value=1000.0, max_value=1000000.0,
                             value=START_EQUITY, step=500.0)
    risk_pct = st.slider("Risk per trade (%)", 0.1, 1.0, 0.5, 0.1)
    daily_loss_pct = st.slider("Daily stop (%)", 0.5, 3.0, 1.0, 0.5)
    refresh = st.button("Refresh market data", type="primary")
    st.caption("Refresh manually. Do not use this prototype for live execution.")

def fetch_candles(symbol):
    now = int(time.time())
    start = now - 600 * 300  # request 300 five-minute candles
    params = {
        "assets": SYMBOLS[symbol],
        "aggregation": INTERVAL,
        "start_time": start,
        "end_time": now
    }
    r = requests.get(BASE, params=params, timeout=20)
    r.raise_for_status()
    payload = r.json()

    # Mudrex documents lowercase response keys, but wrappers may vary.
    # Accept direct symbol keys, nested data/result wrappers, and raw candle lists.
    wanted_keys = {
        SYMBOLS[symbol].lower(),   # e.g. "btc/usdt"
        symbol.lower(),            # e.g. "btcusdt"
    }

    def find_candle_list(obj):
        if isinstance(obj, list):
            if not obj:
                return None
            first = obj[0]
            if isinstance(first, (list, tuple)) and len(first) >= 6:
                return obj
            if isinstance(first, dict) and any(k in first for k in ("open", "o")):
                return obj
            for item in obj:
                found = find_candle_list(item)
                if found is not None:
                    return found
        elif isinstance(obj, dict):
            for key in wanted_keys:
                if key in obj:
                    found = find_candle_list(obj[key])
                    if found is not None:
                        return found
            for key in ("data", "result", "klines", "candles", "prices"):
                if key in obj:
                    found = find_candle_list(obj[key])
                    if found is not None:
                        return found
            for value in obj.values():
                found = find_candle_list(value)
                if found is not None:
                    return found
        return None

    data = find_candle_list(payload)
    if data is None:
        raise ValueError(
            f"No candle array found for {symbol}. HTTP {r.status_code}; "
            f"response keys: {list(payload.keys()) if isinstance(payload, dict) else type(payload).__name__}. "
            "Check Mudrex market-data API response or symbol availability."
        )
    rows = []
    for item in data:
        if isinstance(item, dict):
            rows.append([item.get("open_time", item.get("t")), item.get("open", item.get("o")),
                         item.get("high", item.get("h")), item.get("low", item.get("l")),
                         item.get("close", item.get("c")), item.get("volume", item.get("v", 0))])
        else:
            rows.append(item[:6])
    df = pd.DataFrame(rows, columns=["time", "open", "high", "low", "close", "volume"])
    for c in ["open", "high", "low", "close", "volume"]:
        df[c] = pd.to_numeric(df[c], errors="coerce")
    df["time"] = pd.to_datetime(pd.to_numeric(df["time"], errors="coerce"), unit="s", utc=True)
    df = df.dropna().drop_duplicates("time").sort_values("time").reset_index(drop=True)
    # Exclude the still-forming 5-minute candle; only evaluate completed candles.
    now_utc = pd.Timestamp.now(tz="UTC")
    df = df[df["time"] + pd.Timedelta(minutes=5) <= now_utc].reset_index(drop=True)
    if len(df) < 50:
        raise ValueError(f"Only {len(df)} candles received; need at least 50.")
    return df

def indicators(df):
    d = df.copy()
    d["ema9"] = d["close"].ewm(span=9, adjust=False).mean()
    d["ema21"] = d["close"].ewm(span=21, adjust=False).mean()
    delta = d["close"].diff()
    gain = delta.clip(lower=0).ewm(alpha=1/14, adjust=False).mean()
    loss = (-delta.clip(upper=0)).ewm(alpha=1/14, adjust=False).mean()
    rs = gain / loss.replace(0, pd.NA)
    d["rsi"] = 100 - (100 / (1 + rs))
    d["rsi"] = d["rsi"].fillna(50)
    return d

def latest_signal(d):
    # Only use the last fully closed candle (REST history is candle data).
    prev, cur = d.iloc[-2], d.iloc[-1]
    crossed_up = prev.ema9 <= prev.ema21 and cur.ema9 > cur.ema21
    crossed_down = prev.ema9 >= prev.ema21 and cur.ema9 < cur.ema21
    if crossed_up and 50 <= cur.rsi <= 70:
        return "LONG", cur
    if crossed_down and 30 <= cur.rsi <= 50:
        return "EXIT / SHORT SIGNAL", cur
    return "WAIT", cur

if "paper" not in st.session_state:
    st.session_state.paper = {s: {"side": "FLAT", "entry": None, "qty": 0.0, "stop": None, "target": None}
                              for s in SYMBOLS}
if "last_seen" not in st.session_state:
    st.session_state.last_seen = {}
if "trades" not in st.session_state:
    st.session_state.trades = []

if refresh or "market" not in st.session_state:
    market = {}
    errors = {}
    for sym in SYMBOLS:
        try:
            market[sym] = indicators(fetch_candles(sym))
        except Exception as e:
            errors[sym] = str(e)
    st.session_state.market = market
    st.session_state.errors = errors

market = st.session_state.market
errors = st.session_state.errors

if errors:
    for sym, err in errors.items():
        st.error(f"{sym}: {err}")

if not market:
    st.info("Tap **Refresh market data** to load public Mudrex candles.")
    st.stop()

st.warning("This is an educational paper simulator, not a validated strategy or investment recommendation. It does not model exact fees, funding, slippage, liquidation or exchange execution.")
cols = st.columns(2)
for i, sym in enumerate(SYMBOLS):
    if sym not in market:
        continue
    d = market[sym]
    signal, candle = latest_signal(d)
    price = float(candle.close)
    state = st.session_state.paper[sym]
    with cols[i]:
        st.subheader(sym)
        st.metric("Latest candle close", f"{price:,.2f}")
        st.metric("Signal", signal)
        st.write(f"EMA 9: **{candle.ema9:,.2f}**  ·  EMA 21: **{candle.ema21:,.2f}**  ·  RSI: **{candle.rsi:.1f}**")
        st.caption(f"Last candle timestamp: {candle.time}")
        st.line_chart(d.set_index("time")[["close", "ema9", "ema21"]].tail(120))
        st.write(f"Paper position: **{state['side']}**")
        if state["side"] == "LONG":
            pnl = (price - state["entry"]) * state["qty"]
            st.write(f"Entry: {state['entry']:,.2f} · Stop: {state['stop']:,.2f} · Target: {state['target']:,.2f}")
            st.write(f"Unrealized paper P&L: **₹{pnl:,.2f}** (price units are not INR-converted; indicative only)")
        candle_id = str(candle.time)
        if st.button(f"Apply paper signal — {sym}", key=f"apply_{sym}"):
            if st.session_state.last_seen.get(sym) == candle_id:
                st.warning("Signal already processed for this candle.")
            elif state["side"] == "FLAT" and signal == "LONG":
                risk_cash = equity * risk_pct / 100
                stop_dist = price * 0.005  # illustrative 0.5% stop distance
                qty = risk_cash / stop_dist
                state.update({"side": "LONG", "entry": price, "qty": qty,
                              "stop": price - stop_dist, "target": price + 2 * stop_dist})
                st.session_state.trades.append({"time": datetime.now(timezone.utc).isoformat(),
                    "symbol": sym, "action": "PAPER BUY", "price": price, "qty": qty})
                st.session_state.last_seen[sym] = candle_id
                st.rerun()
            elif state["side"] == "LONG" and (price <= state["stop"] or price >= state["target"] or signal == "EXIT / SHORT SIGNAL"):
                pnl = (price - state["entry"]) * state["qty"]
                st.session_state.trades.append({"time": datetime.now(timezone.utc).isoformat(),
                    "symbol": sym, "action": "PAPER EXIT", "price": price, "qty": state["qty"], "pnl_price_units": pnl})
                state.update({"side": "FLAT", "entry": None, "qty": 0.0, "stop": None, "target": None})
                st.session_state.last_seen[sym] = candle_id
                st.rerun()
            else:
                st.info("No eligible paper action on this candle.")
                st.session_state.last_seen[sym] = candle_id

st.divider()
st.subheader("Paper trade log")
if st.session_state.trades:
    st.dataframe(pd.DataFrame(st.session_state.trades), use_container_width=True)
else:
    st.info("No simulated trades yet. Refresh data and apply a signal only if one appears.")

st.caption("Market data source: Mudrex public price-kline API. Candle interval: 5 minutes. Refresh manually; this is not a continuously running bot.")
