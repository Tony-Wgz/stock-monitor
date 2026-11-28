# -*- coding: utf-8 -*-
"""融资余额采集器 —— 杠杆资金的唯一量化口径

A 股说「杠杆资金」，标准口径就是**融资余额**（借钱买股票的钱）。
融券只有一百多亿，量级上可以忽略。

和 ETF 份额统计正好互补：
    ETF 份额   = 谁在买（借道 ETF 进场的钱，主要是机构/配置盘）
    融资余额   = 谁在借（杠杆盘）

两个一起看，才是完整的「资金结构」。

数据源（单位不一致，必须分开处理）：
    沪市 stock_margin_sse(start_date, end_date)  批量 · 单位「元」
    深市 stock_margin_szse(date)                 逐日 · 单位「亿元」

产出：
    margin/margin_series.json   [{d, sh, sz, tot}]  单位亿元

用法：
    python fetch_margin.py                 # 采最近 30 个交易日
    python fetch_margin.py --days 60
    python fetch_margin.py --date 20261126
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
OUT = os.path.join(HERE, "margin")
SERIES = os.path.join(OUT, "margin_series.json")


def _ak():
    import akshare as ak
    return ak


def trading_days(start, end):
    d, out = start, []
    while d <= end:
        if d.weekday() < 5:
            out.append(d)
        d += datetime.timedelta(days=1)
    return out


def fetch_sh(ak, start, end):
    """沪市批量：返回 {YYYYMMDD: 亿元}"""
    df = ak.stock_margin_sse(start_date=start.strftime("%Y%m%d"),
                             end_date=end.strftime("%Y%m%d"))
    out = {}
    if df is None or df.empty:
        return out
    for _, r in df.iterrows():
        d = str(r["信用交易日期"]).replace("-", "")
        try:
            out[d] = float(r["融资余额"]) / 1e8      # 元 → 亿元
        except Exception:
            pass
    return out


def fetch_sz(ak, days):
    """深市逐日：返回 {YYYYMMDD: 亿元}"""
    out, miss = {}, []
    for d in days:
        ds = d.strftime("%Y%m%d")
        ok = False
        for attempt in range(2):
            try:
                df = ak.stock_margin_szse(date=ds)
                if df is not None and len(df):
                    out[ds] = float(df["融资余额"].iloc[0])   # 已经是亿元
                    ok = True
                    break
            except Exception:
                if attempt == 0:
                    time.sleep(0.6)
        if not ok:
            miss.append(ds)
        time.sleep(0.25)
    return out, miss


def build(ak, start, end, verbose=True):
    sh_prev = None
    days = trading_days(start, end)
    sh = fetch_sh(ak, start, end)
    if verbose:
        print(f"  沪市 {len(sh)} 天")
    sz, miss = fetch_sz(ak, days)
    if verbose:
        print(f"  深市 {len(sz)} 天（缺 {len(miss)} 天）")
    # ⚠ 深交所的融资余额比上交所晚一天发布（沪深 11-27 有、深市没有）。
    #   如果只用两市的交集，最新一天会被整个丢掉（用户看到的就是"停在 11-26"）。
    #   处理：深市缺失时，按「前一日深市 × 当日沪市/前一日沪市」估算，
    #   保持两市比例不变。估算值单独打标记，便于识别。
    all_days = sorted(set(sh) | set(sz))
    rows = []
    last_sh = last_sz = None
    for d in all_days:
        if d in sh:
            last_sh = sh[d]
        if d in sz:
            last_sz = sz[d]
        if last_sh is None:
            continue
        if d in sz:
            sz_val, est = sz[d], False
        elif last_sz is not None and sh_prev:
            # 用「上一次两市都有数据时」的深沪比值外推
            sz_val, est = round(last_sz * (last_sh / sh_prev), 1), True
        else:
            sz_val, est = last_sz, True
        rows.append({"d": d, "sh": round(last_sh, 1), "sz": round(sz_val, 1),
                     "tot": round(last_sh + sz_val, 1), "est": est})
        if not est:
            sh_prev = last_sh
    return rows


def save(rows):
    os.makedirs(OUT, exist_ok=True)
    json.dump(rows, open(SERIES, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    return SERIES


def merge_old(rows):
    """和已有文件合并（保留历史，避免 --days 变小后丢数据）"""
    old = []
    if os.path.exists(SERIES):
        try:
            old = json.load(open(SERIES, encoding="utf-8"))
        except Exception:
            old = []
    m = {r["d"]: r for r in old}
    for r in rows:
        m[r["d"]] = r
    return [m[k] for k in sorted(m)]


def summarize(rows):
    if not rows:
        print("  无数据")
        return
    v = [r["tot"] for r in rows]
    print(f"\n区间 {rows[0]['d']} → {rows[-1]['d']} · {len(rows)} 天")
    print(f"  首末 {v[0]:.0f} → {v[-1]:.0f} 亿 = {v[-1]-v[0]:+.0f} 亿")
    for k in (1, 5, 10, 20):
        if len(v) > k:
            print(f"  最近 {k:>2} 个交易日: {v[-1]-v[-1-k]:+.0f} 亿")


def main():
    ap = argparse.ArgumentParser(description="融资余额采集（沪深合计）")
    ap.add_argument("--days", type=int, default=30, help="往前几个自然日（默认30）")
    ap.add_argument("--date", help="只采某一天 YYYYMMDD")
    a = ap.parse_args()

    ak = _ak()
    if a.date:
        d = datetime.datetime.strptime(a.date, "%Y%m%d").date()
        start, end = d, d
    else:
        end = datetime.date.today()
        start = end - datetime.timedelta(days=a.days)

    print(f"采 {start} ~ {end}")
    rows = build(ak, start, end)
    rows = merge_old(rows)
    p = save(rows)
    summarize(rows)
    print(f"\n已存 {p}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
