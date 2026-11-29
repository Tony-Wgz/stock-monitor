import akshare as ak
import warnings
warnings.filterwarnings("ignore")
try:
    df = ak.stock_market_fund_flow()
    print("COLS:", list(df.columns))
    print(df.tail(3).to_string())
except Exception as e:
    print("FAIL:", type(e).__name__, str(e)[:200])
