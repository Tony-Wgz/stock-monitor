import akshare as ak
import warnings
warnings.filterwarnings("ignore")
for fn in ("stock_fund_flow_market_em", "stock_market_fund_flow"):
    if not hasattr(ak, fn):
        print(f"{fn}: 不存在")
        continue
    try:
        df = getattr(ak, fn)()
        print(f"=== {fn} 成功 ===")
        print("COLS:", list(df.columns))
        print(df.tail(3).to_string())
        break
    except Exception as e:
        print(f"{fn}: FAIL {type(e).__name__} {str(e)[:150]}")
