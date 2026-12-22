import time
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import pandas as pd
import requests
import streamlit as st
from streamlit_autorefresh import st_autorefresh

BASE = "https://trade.mudrex.com/fapi/v1/price/kline"
SYMBOLS = {"BTCUSDT": "BTC/USDT", "ETHUSDT": "ETH/USDT"}
INTERVAL = "5t"
CANDLE_MINUTES = 5
IST = ZoneInfo("Asia/Kolkata")

st.set_page_config(page_title="BTC / ETH Auto Paper Bot", page_icon="📈", layout="wide")
st.title("BTC / ETH — Automatic Paper Trading")
st.caption("PAPER SIMULATION ONLY • No API key • No real orders • Long-only strategy")

with st.sidebar:
    st.header("Paper account")
    starting_equity = st.number_input("Starting equity (₹)", min_value=1000.0, max_value=1000000.0,
                                      value=8000.0, step=500.0)
    inr_per_usdt = st.number_input("Indicative INR per USDT", min_value=50.0, max_value=150.0,
                                   value=90.0, step=0.5,
                                   help="Approximation for paper P&L display only; not a live FX quote.")
    risk_pct = st.slider("Risk per trade (%)", 0.1, 1.0, 0.5, 0.1)
    daily_loss_pct = st.slider("Daily loss stop (%)", 0.5, 3.0, 1.0, 0.5)
    max_trades_day = st.selectbox("Maximum completed/open trades per day", [1, 2, 3], index=1)
    stop_pct = st.slider("Stop distance (%)", 0.2, 1.5, 0.5, 0.1)
    reward_risk = st.slider("Target reward:risk", 1.0, 3.0, 2.0, 0.5)
    fee_pct = st.number_input("Estimated fee per side (%)", min_value=0.0, max_value=0.5,
                              value=0.06, step=0.01)
    slippage_pct = st.number_input("Estimated slippage per side (%)", min_value=0.0, max_value=0.5,
                                   value=0.02, step=0.01)
    auto_refresh = st.checkbox("Auto-refresh every 60 seconds", value=True)
    st.caption("The strategy evaluates completed 5-minute candles only.")

if auto_refresh:
    st_autorefresh(interval=60_000, limit=None, key="paper_auto_refresh")

def fetch_candles(symbol):
    now = int(time.time())
    params = {
        "assets": SYMBOLS[symbol],
        "aggregation": INTERVAL,
        "start_time": now - 600 * 300,
        "end_time": now,
    }
    response = requests.get(BASE, params=params, timeout=20)
    response.raise_for_status()
    payload = response.json()
    wanted = {SYMBOLS[symbol].lower(), symbol.lower()}

    def find_candle_list(obj):
        if isinstance(obj, list):
            if not obj:
                return None
            first = obj[0]
            if isinstance(first, (list, tuple)) and len(first) >= 6:
                return obj
            if isinstance(first, dict) and any(k in first for k in ("open", "o")):
                return obj
            for value in obj:
                found = find_candle_list(value)
                if found is not None:
                    return found
        elif isinstance(obj, dict):
            for key in wanted:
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

    candles = find_candle_list(payload)
    if candles is None:
        keys = list(payload.keys()) if isinstance(payload, dict) else type(payload).__name__
        raise ValueError(f"No candle list for {symbol}; response keys/type: {keys}")

    rows = []
    for item in candles:
        if isinstance(item, dict):
            rows.append([
                item.get("open_time", item.get("t", item.get("timestamp"))),
                item.get("open", item.get("o")),
                item.get("high", item.get("h")),
                item.get("low", item.get("l")),
                item.get("close", item.get("c")),
                item.get("volume", item.get("v", 0)),
            ])
        else:
            rows.append(list(item[:6]))

    df = pd.DataFrame(rows, columns=["time", "open", "high", "low", "close", "volume"])
    for column in ["time", "open", "high", "low", "close", "volume"]:
        df[column] = pd.to_numeric(df[column], errors="coerce")
    # Handle timestamps returned in seconds or milliseconds.
    if df["time"].dropna().median() > 10_000_000_000:
        df["time"] = pd.to_datetime(df["time"], unit="ms", utc=True)
    else:
        df["time"] = pd.to_datetime(df["time"], unit="s", utc=True)
    df = df.dropna().drop_duplicates("time").sort_values("time").reset_index(drop=True)
    # Ignore the candle that is still forming.
    now_utc = pd.Timestamp.now(tz="UTC")
    df = df[df["time"] + pd.Timedelta(minutes=CANDLE_MINUTES) <= now_utc].reset_index(drop=True)
    if len(df) < 50:
        raise ValueError(f"Only {len(df)} completed candles received for {symbol}; need 50.")
    return df

def add_indicators(df):
    out = df.copy()
    out["ema9"] = out["close"].ewm(span=9, adjust=False).mean()
    out["ema21"] = out["close"].ewm(span=21, adjust=False).mean()
    delta = out["close"].diff()
    gains = delta.clip(lower=0)
    losses = -delta.clip(upper=0)
    avg_gain = gains.ewm(alpha=1/14, adjust=False).mean()
    avg_loss = losses.ewm(alpha=1/14, adjust=False).mean()
    rs = avg_gain / avg_loss.replace(0, pd.NA)
    out["rsi"] = (100 - 100 / (1 + rs)).fillna(50)
    return out

def signal_for(df):
    previous, current = df.iloc[-2], df.iloc[-1]
    cross_up = previous.ema9 <= previous.ema21 and current.ema9 > current.ema21
    cross_down = previous.ema9 >= previous.ema21 and current.ema9 < current.ema21
    if cross_up and 50 <= current.rsi <= 70:
        return "LONG"
    if cross_down:
        return "EXIT"
    return "WAIT"

def ist_day():
    return datetime.now(IST).date().isoformat()

def init_state():
    defaults = {
        "position": None,
        "trades": [],
        "last_processed": {},
        "initialized": False,
        "day": ist_day(),
        "daily_realized_inr": 0.0,
        "daily_trade_count": 0,
        "events": [],
    }
    for key, value in defaults.items():
        if key not in st.session_state:
            st.session_state[key] = value

init_state()

# Reset daily guard counters on the next Indian calendar day. Open positions remain tracked.
if st.session_state.day != ist_day():
    st.session_state.day = ist_day()
    st.session_state.daily_realized_inr = 0.0
    st.session_state.daily_trade_count = 0

market, errors = {}, {}
for symbol in SYMBOLS:
    try:
        market[symbol] = add_indicators(fetch_candles(symbol))
    except Exception as exc:
        errors[symbol] = str(exc)

if errors:
    for symbol, message in errors.items():
        st.error(f"{symbol}: {message}")

if not market:
    st.warning("Market data is unavailable. Check the public endpoint and try again.")
    st.stop()

# On first successful load, establish a baseline candle. Do not enter on a signal
# that happened before this app session started.
if not st.session_state.initialized:
    for symbol, frame in market.items():
        st.session_state.last_processed[symbol] = str(frame.iloc[-1].time)
    st.session_state.initialized = True
    st.session_state.events.append("Started monitoring. Waiting for the next completed candle.")

def close_position(exit_price, reason, candle_time):
    pos = st.session_state.position
    if pos is None:
        return
    # Conservative simulated sell fill: apply slippage against the position.
    fill = exit_price * (1 - slippage_pct / 100)
    gross_usdt = (fill - pos["entry_fill"]) * pos["qty"]
    exit_fee = fill * pos["qty"] * fee_pct / 100
    net_usdt = gross_usdt - pos["entry_fee"] - exit_fee
    net_inr = net_usdt * inr_per_usdt
    st.session_state.daily_realized_inr += net_inr
    st.session_state.trades.append({
        "entry_time_utc": pos["entry_time"],
        "exit_time_utc": str(candle_time),
        "symbol": pos["symbol"],
        "side": "LONG",
        "entry_fill": round(pos["entry_fill"], 6),
        "exit_fill": round(fill, 6),
        "quantity": round(pos["qty"], 8),
        "reason": reason,
        "net_pnl_usdt": round(net_usdt, 6),
        "net_pnl_inr_est": round(net_inr, 2),
    })
    st.session_state.events.append(
        f"{pos['symbol']} paper exit ({reason}); estimated net P&L ₹{net_inr:,.2f}"
    )
    st.session_state.position = None

def process_new_candle(symbol, frame):
    candle = frame.iloc[-1]
    candle_id = str(candle.time)
    if st.session_state.last_processed.get(symbol) == candle_id:
        return
    st.session_state.last_processed[symbol] = candle_id

    pos = st.session_state.position
    # Manage an open position first. If stop and target are both touched in one
    # candle, assume stop first (conservative, since OHLC does not reveal sequence).
    if pos is not None and pos["symbol"] == symbol:
        stop_hit = float(candle.low) <= pos["stop"]
        target_hit = float(candle.high) >= pos["target"]
        if stop_hit:
            close_position(pos["stop"], "STOP", candle_id)
        elif target_hit:
            close_position(pos["target"], "TARGET", candle_id)
        elif signal_for(frame) == "EXIT":
            close_position(float(candle.close), "EMA EXIT", candle_id)
        return

    # One position total across BTC and ETH; no short positions.
    daily_limit_inr = starting_equity * daily_loss_pct / 100
    if st.session_state.position is not None:
        return
    if st.session_state.daily_realized_inr <= -daily_limit_inr:
        return
    if st.session_state.daily_trade_count >= max_trades_day:
        return
    if signal_for(frame) != "LONG":
        return

    raw_entry = float(candle.close)
    entry_fill = raw_entry * (1 + slippage_pct / 100)
    stop_distance = raw_entry * stop_pct / 100
    stop = raw_entry - stop_distance
    target = raw_entry + stop_distance * reward_risk
    risk_budget_inr = starting_equity * risk_pct / 100
    risk_budget_usdt = risk_budget_inr / inr_per_usdt
    # Approximate risk includes entry and stop-exit fees.
    per_unit_risk = (entry_fill - stop) + (entry_fill + stop) * fee_pct / 100
    qty = risk_budget_usdt / per_unit_risk if per_unit_risk > 0 else 0
    if qty <= 0:
        return
    entry_fee = entry_fill * qty * fee_pct / 100
    st.session_state.position = {
        "symbol": symbol,
        "entry_time": candle_id,
        "entry_fill": entry_fill,
        "qty": qty,
        "stop": stop,
        "target": target,
        "entry_fee": entry_fee,
    }
    st.session_state.daily_trade_count += 1
    st.session_state.events.append(
        f"{symbol} paper LONG opened at {entry_fill:,.4f}; stop {stop:,.4f}; target {target:,.4f}"
    )

# Process at most the newest completed candle per symbol on each refresh.
# Avoid processing a just-loaded old candle on app startup.
if st.session_state.initialized and len(st.session_state.last_processed) > 0:
    for symbol, frame in market.items():
        if st.session_state.last_processed.get(symbol) != str(frame.iloc[-1].time):
            process_new_candle(symbol, frame)

# Dashboard
daily_limit = starting_equity * daily_loss_pct / 100
position = st.session_state.position
m1, m2, m3, m4 = st.columns(4)
m1.metric("Paper equity", f"₹{starting_equity + st.session_state.daily_realized_inr:,.2f}")
m2.metric("Today's realized P&L", f"₹{st.session_state.daily_realized_inr:,.2f}")
m3.metric("Daily loss limit", f"₹{daily_limit:,.2f}")
m4.metric("Trades today", f"{st.session_state.daily_trade_count}/{max_trades_day}")

if st.session_state.daily_realized_inr <= -daily_limit:
    st.error("DAILY LOSS LIMIT REACHED — new paper entries are blocked.")
elif st.session_state.daily_trade_count >= max_trades_day:
    st.warning("Daily trade-count limit reached — new entries are blocked.")

st.info("Automatic paper mode is ON. New entries/exits are simulated only when a new completed 5-minute candle is detected. No real orders are sent.")

if position:
    st.subheader("Open paper position")
    latest_price = float(market[position["symbol"]].iloc[-1].close)
    mark_fill = latest_price * (1 - slippage_pct / 100)
    gross = (mark_fill - position["entry_fill"]) * position["qty"]
    estimated_fees = position["entry_fee"] + mark_fill * position["qty"] * fee_pct / 100
    unrealized_inr = (gross - estimated_fees) * inr_per_usdt
    st.write(
        f"**{position['symbol']} LONG** · Entry {position['entry_fill']:,.4f} · "
        f"Stop {position['stop']:,.4f} · Target {position['target']:,.4f}"
    )
    st.metric("Estimated unrealized P&L", f"₹{unrealized_inr:,.2f}")
else:
    st.write("Open paper position: **None**")

columns = st.columns(2)
for idx, symbol in enumerate(SYMBOLS):
    if symbol not in market:
        continue
    frame = market[symbol]
    candle = frame.iloc[-1]
    sig = signal_for(frame)
    with columns[idx]:
        st.subheader(symbol)
        st.metric("Latest completed candle close", f"{float(candle.close):,.4f}")
        st.metric("Signal", sig)
        st.write(f"EMA 9: **{candle.ema9:,.4f}** · EMA 21: **{candle.ema21:,.4f}** · RSI: **{candle.rsi:.1f}**")
        st.caption(f"Candle time (UTC): {candle.time}")
        st.line_chart(frame.set_index("time")[["close", "ema9", "ema21"]].tail(120))

st.subheader("Paper trade history")
if st.session_state.trades:
    history = pd.DataFrame(st.session_state.trades)
    st.dataframe(history, use_container_width=True, hide_index=True)
    st.download_button("Download trade history CSV", history.to_csv(index=False).encode("utf-8"),
                       file_name="mudrex_paper_trade_history.csv", mime="text/csv")
else:
    st.info("No completed paper trades yet. The bot waits for a new qualifying signal.")

st.subheader("Recent bot events")
if st.session_state.events:
    for event in reversed(st.session_state.events[-12:]):
        st.write("• " + event)

st.warning(
    "Simulation limitations: candle OHLC is used to approximate stop/target fills; if both are hit in one candle, "
    "the stop is assumed first. Fees, slippage and INR/USDT conversion are estimates. Funding, exact exchange "
    "execution, liquidation and outages are not modeled. Session state can reset if the free hosting service "
    "restarts, so this is not suitable for unattended or live trading."
)
st.caption("Strategy: EMA 9/21 bullish crossover with RSI 50–70; long-only; 5-minute completed candles.")
