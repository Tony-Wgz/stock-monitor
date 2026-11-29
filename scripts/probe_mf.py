import akshare as ak
import warnings
warnings.filterwarnings("ignore")
df = ak.stock_fund_flow_market_em()
df["日期"] = df["日期"].astype(str).str.slice(0, 10)
row = df[df["日期"] == "2026-11-27"]
if row.empty:
    print("没有 11-27，最后三天：")
    print(df.tail(3).to_string())
else:
    r = row.iloc[0]
    print("DATE", r["日期"])
    for k in ("主力净流入-净额", "超大单净流入-净额", "大单净流入-净额",
              "中单净流入-净额", "小单净流入-净额"):
        v = float(r[k]) / 1e8
        print(f"{k} = {v:+.2f} 亿")
    print(f"上证 {r['上证-收盘价']} ({r['上证-涨跌幅']}%) · 深证 {r['深证-收盘价']} ({r['深证-涨跌幅']}%)")
