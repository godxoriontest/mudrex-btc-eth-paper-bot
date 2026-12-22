# Mudrex BTC/ETH Paper Trading Dashboard

This is a **paper-trading prototype only**. It does not ask for a Mudrex API key and does not place real orders.

## Run locally
1. Install Python 3.10+.
2. In this folder run:
   `pip install -r requirements.txt`
3. Run:
   `streamlit run app.py`
4. Open the local URL shown by Streamlit.

## Deploy free with Streamlit Community Cloud
1. Create a GitHub repository and upload `app.py` and `requirements.txt`.
2. Sign in to Streamlit Community Cloud and deploy the repository, selecting `app.py`.
3. Open the app URL on your Android phone.

## What it does
- Fetches public 5-minute BTC/USDT and ETH/USDT candles from Mudrex.
- Calculates EMA 9, EMA 21 and RSI 14.
- Displays a simple crossover signal.
- Lets you manually apply a simulated paper entry/exit in the browser session.

## Important limitations
- No live order execution, no API key, no wallet access.
- This is not a proven profitable strategy.
- Paper trade state is kept only in the app session and may reset after reload/restart.
- The prototype does not accurately model exchange fees, funding, spread, slippage, margin, liquidation, or INR conversion.
- Do not connect it to live trading without extensive independent testing and a separate risk review.
- Mudrex public API documentation: https://docs.trade.mudrex.com/reference/gethistoricalklines
