# -*- coding: utf-8 -*-
"""ETF 份额采集器 —— 统计「资金通过 ETF 进场」的规模

为什么做：
  视频里说「宽基 ETF 净申购 8100 亿，回补了 50% 仓位」。
  份额数据能验证这个量级，也是我们自己 ETF 占比因子的另一个侧面。

数据源：
  上交所 query.sse.com.cn（akshare: fund_etf_scale_sse）
  深交所接口在 akshare 里报错，暂时只采沪市 ——
  沪市占 A 股 ETF 大头（沪深300 / 上证50 / 科创50 都在沪市），
  深市缺口的量级另行标注。

产出：
  etf_scale/etf_YYYYMMDD.json   单日明细（含每只 ETF 份额）
  etf_scale/series.json          时间序列摘要（每日总份额、只数、增减）

用法：
  python fetch_etf_scale.py              # 采今天（非交易日会回落到最近交易日）
  python fetch_etf_scale.py --date 20261127
  python fetch_etf_scale.py --backfill 60  # 补最近 60 天
"""
import argparse
import datetime
import json
import os
import sys
import time
import warnings

warnings.filterwarnings("ignore")

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "etf_scale")
SERIES = os.path.join(OUT, "series.json")


def _import_ak():
    import akshare as ak
    return ak


def fetch_day(ak, date):
    """拉某日沪市 ETF 份额。返回 (实际日期, DataFrame) 或 (None, None)"""
    for d in (date, None):
        pass
    try:
        df = ak.fund_etf_scale_sse(date=date)
    except Exception:
        return None, None
    if df is None or df.empty:
        return None, None
    try:
        real = str(df["统计日期"].iloc[0]).replace("-", "")
    except Exception:
        real = date
    return real, df


def save_day(real, df):
    os.makedirs(OUT, exist_ok=True)
    rows = []
    for _, r in df.iterrows():
        rows.append({
            "code": str(r["基金代码"]),
            "name": str(r["基金简称"]),
            "type": str(r.get("ETF类型") or ""),
            "shares": float(r["基金份额"]) if r["基金份额"] == r["基金份额"] else None,
        })
    rows = [x for x in rows if x["shares"]]
    tot = sum(x["shares"] for x in rows)
    payload = {
        "date": real,
        "collectedAt": time.strftime("%Y-%m-%d %H:%M:%S"),
        "n": len(rows),
        "totalShares": tot,          # 份
        "totalSharesYi": round(tot / 1e8, 1),   # 亿份
        "items": rows,
    }
    p = os.path.join(OUT, "etf_%s.json" % real)
    json.dump(payload, open(p, "w", encoding="utf-8"), ensure_ascii=False)
    return p, payload


def update_series():
    """从所有单日文件重建 series.json（只存摘要，便于软件读取）

    ⚠ 必须和已有 series.json 合并：
      GitHub Actions 每次都是全新环境，目录里只有本次采的几天，
      如果不合并，会把之前积累的历史全部冲掉（线上只剩 5 天就是这个 bug）。
    """
    os.makedirs(OUT, exist_ok=True)
    by_date = {}
    # ① 先读已有 series.json（保留历史）
    if os.path.exists(SERIES):
        try:
            old = json.load(open(SERIES, encoding="utf-8"))
            for it in (old.get("items") or []):
                if it.get("d") and it.get("shares") is not None:
                    by_date[it["d"]] = {"d": it["d"], "n": it.get("n", 0),
                                        "shares": float(it["shares"])}
        except Exception:
            pass
    items = []
    for f in sorted(os.listdir(OUT)):
        if not (f.startswith("etf_") and f.endswith(".json")):
            continue
        if f == "series.json":
            continue
        try:
            j = json.load(open(os.path.join(OUT, f), encoding="utf-8"))
        except Exception:
            continue
        by_date[j["date"]] = {
            "d": j["date"],
            "n": j["n"],
            "shares": j["totalSharesYi"],
        }
    items = [by_date[k] for k in sorted(by_date)]
    # 算日/周/月变化
    for i, it in enumerate(items):
        it["chg1"] = round(it["shares"] - items[i - 1]["shares"], 1) if i >= 1 else None
        # 找 5 个交易日前
        it["chg5"] = round(it["shares"] - items[i - 5]["shares"], 1) if i >= 5 else None
        # 找 20 个交易日前
        it["chg20"] = round(it["shares"] - items[i - 20]["shares"], 1) if i >= 20 else None
    series = {
        "updatedAt": time.strftime("%Y-%m-%d %H:%M:%S"),
        "unit": "亿份",
        "note": "仅沪市（深交所接口在 akshare 里报错），沪市占 A 股 ETF 大头",
        "items": items,
    }
    json.dump(series, open(SERIES, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    return series


def main():
    ap = argparse.ArgumentParser(description="ETF 份额采集（沪市）")
    ap.add_argument("--date")
    ap.add_argument("--backfill", type=int, default=0, help="补最近 N 天")
    a = ap.parse_args()

    ak = _import_ak()
    os.makedirs(OUT, exist_ok=True)

    if a.date:
        dates = [a.date]
    elif a.backfill:
        base = datetime.date.today()
        dates = [(base - datetime.timedelta(days=i)).strftime("%Y%m%d")
                 for i in range(a.backfill)]
    else:
        dates = [datetime.date.today().strftime("%Y%m%d")]

    got = skip = miss = 0
    for ds in sorted(dates):
        p = os.path.join(OUT, "etf_%s.json" % ds)
        if os.path.exists(p):
            skip += 1
            continue
        real, df = fetch_day(ak, ds)
        if real is None:
            miss += 1
            print(f"  {ds}: 无数据（非交易日/接口异常）")
            continue
        # 如果实际日期和请求不同（非交易日回落到最近交易日），且文件已存在就跳过
        p2 = os.path.join(OUT, "etf_%s.json" % real)
        if os.path.exists(p2) and real != ds:
            skip += 1
            continue
        path, payload = save_day(real, df)
        got += 1
        print(f"  {real}: {payload['n']} 只 · {payload['totalSharesYi']:.1f} 亿份"
              + ("" if real == ds else f"（请求 {ds} → 实际 {real}）"))
        time.sleep(0.4)

    series = update_series()
    it = series["items"]
    print(f"\n完成 · 新采 {got} · 跳过 {skip} · 无数据 {miss}")
    print(f"序列 {len(it)} 天：{it[0]['d'] if it else '-'} ~ {it[-1]['d'] if it else '-'}")
    if it:
        last = it[-1]
        print(f"  最新 {last['d']}: {last['n']} 只 · {last['shares']:.1f} 亿份"
              + (f" · 日增 {last['chg1']:+.1f}" if last["chg1"] is not None else "")
              + (f" · 5日 {last['chg5']:+.1f}" if last["chg5"] is not None else "")
              + (f" · 20日 {last['chg20']:+.1f}" if last["chg20"] is not None else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
