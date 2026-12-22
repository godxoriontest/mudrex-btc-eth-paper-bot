# Mudrex BTC/ETH Automatic Paper Trading Bot (v2)

Paper simulator only. It uses Mudrex public candle data and never places real orders.

## Deploy
- Replace `app.py` and `requirements.txt` in the GitHub repository with these versions.
- Streamlit Community Cloud should rebuild automatically.
- Open the app and keep the browser tab open for the 60-second auto-refresh loop.

## Strategy
- BTC/USDT and ETH/USDT, 5-minute completed candles.
- Long entry: EMA 9 crosses above EMA 21 and RSI is 50–70.
- Exit: stop-loss, take-profit, or EMA 9 crosses below EMA 21.
- One open position total, long-only.
- Default risk 0.5% of starting paper equity; daily realized loss stop 1%; max 2 entries/day.
- Estimated fees, slippage and INR/USDT conversion are configurable approximations.

## Important limitations
- No API key, no authenticated calls, and no real orders.
- Auto-refresh is browser-session based; it is not a reliable always-on server process.
- Streamlit session state is in-memory and can reset after app restart/sleep. Trade history is downloadable but not durably stored.
- Candle OHLC cannot show whether stop or target was hit first; if both are touched in one candle, the simulator assumes stop first.
- This is not a validated or profitable strategy. It does not model funding, liquidation, exchange execution, outages or exact fees.
- Never use this version for live trading.
