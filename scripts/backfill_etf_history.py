# -*- coding: utf-8 -*-
"""ETF 份额历史回填 —— 补齐 etf_scale 的历史缺口

背景：
    现有的 etf_scale 只有 33 天（20261015 起），跑不了回测。
    实测发现 akshare 的 fund_etf_scale_sse(date=...) 支持任意历史日期，
    所以可以按交易日回填。

    单次约 0.61 秒，2019 年至今约 1700 个交易日 → 约 17 分钟。

数据源：
    akshare.fund_etf_scale_sse(date="YYYYMMDD")
    → 上交所 ETF 份额（深交所接口在 akshare 里报错，暂时只覆盖沪市）

输出：
    etf_scale/history.json
    {updated, n, items: [[日期, 只数, 总份额亿], ...]}

用法：
    python backfill_etf_history.py --start 2019-01-01
    python backfill_etf_history.py --start 2023-01-01 --end 2026-11-30
    python backfill_etf_history.py --resume    # 跳过已采过的日期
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
SERIES = os.path.join(OUT, "history.json")


def trading_days(start, end):
    """生成 [start, end] 之间的所有工作日（不含节假日过滤，靠接口返回空来跳过）"""
    d = start
    out = []
    while d <= end:
        if d.weekday() < 5:      # 周一到周五
            out.append(d)
        d += datetime.timedelta(days=1)
    return out


def main():
    ap = argparse.ArgumentParser(description="ETF 份额历史回填")
    ap.add_argument("--start", default="2019-01-01")
    ap.add_argument("--end", default=datetime.date.today().strftime("%Y-%m-%d"))
    ap.add_argument("--resume", action="store_true", help="跳过已采过的日期")
    ap.add_argument("--sleep", type=float, default=0.25, help="每次请求后等待秒数")
    a = ap.parse_args()

    import akshare as ak

    s = datetime.date.fromisoformat(a.start)
    e = datetime.date.fromisoformat(a.end)
    days = trading_days(s, e)
    print(f"目标区间 {s} ~ {e}，工作日 {len(days)} 天", flush=True)

    # 读已有
    by_date = {}
    if os.path.exists(SERIES):
        try:
            old = json.load(open(SERIES, encoding="utf-8"))
            for it in (old.get("items") or []):
                by_date[str(it[0])] = it
        except Exception:
            pass
    print(f"已有 {len(by_date)} 天", flush=True)

    os.makedirs(OUT, exist_ok=True)
    ok = skip = empty = err = 0
    t0 = time.time()
    for i, d in enumerate(days, 1):
        ds = d.strftime("%Y%m%d")
        if a.resume and ds in by_date:
            skip += 1
            continue
        try:
            df = ak.fund_etf_scale_sse(date=ds)
        except Exception:
            err += 1
            time.sleep(a.sleep)
            continue
        if df is None or df.empty:
            empty += 1
            time.sleep(a.sleep)
            continue
        try:
            real = str(df["统计日期"].iloc[0]).replace("-", "")
            tot = float(df["基金份额"].sum()) / 1e8
            by_date[real] = [real, int(len(df)), round(tot, 1)]
            ok += 1
        except Exception:
            err += 1
        # 进度
        if i % 50 == 0:
            el = time.time() - t0
            rate = i / el if el > 0 else 0
            eta = (len(days) - i) / rate / 60 if rate > 0 else 0
            print(f"  {i}/{len(days)}  采到 {ok} · 跳过 {skip} · 空 {empty} · 错 {err}  "
                  f"({rate:.1f}/s, 剩余约 {eta:.0f} 分钟)", flush=True)
            # 每 50 次存一次，避免中断全丢
            items = [by_date[k] for k in sorted(by_date)]
            json.dump({"updated": time.strftime("%Y-%m-%d %H:%M:%S"),
                       "n": len(items), "unit": "亿份",
                       "items": items},
                      open(SERIES, "w", encoding="utf-8"), ensure_ascii=False)
        time.sleep(a.sleep)

    items = [by_date[k] for k in sorted(by_date)]
    json.dump({"updated": time.strftime("%Y-%m-%d %H:%M:%S"),
               "n": len(items), "unit": "亿份",
               "items": items},
              open(SERIES, "w", encoding="utf-8"), ensure_ascii=False)

    print(f"\n完成：采到 {ok} · 跳过 {skip} · 空 {empty} · 错 {err}")
    print(f"累计 {len(items)} 天：{items[0][0]} ~ {items[-1][0]}" if items else "无数据")
    if items:
        print(f"  最新 {items[-1][0]}: {items[-1][1]} 只 · {items[-1][2]} 亿份")
    print(f"已存 {SERIES}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
