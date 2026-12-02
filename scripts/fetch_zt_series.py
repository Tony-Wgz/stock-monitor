# -*- coding: utf-8 -*-
"""涨停数序列采集器 —— 让「斜率」这个变量能算出来

11-27 复盘视频的五个观察变量里，有两个依赖历史序列：
    ① 涨停家数能不能维持三位数      → 需要历史
    ② 斜率比绝对值重要（斜率掉 = 情绪退潮） → 需要历史

软件原来只能看到「当天涨停多少」，看不到趋势。
这里每天采一条，存成序列，软件就能算斜率。

输出：data/zt_series.json
    {items: [[日期, 涨停数, 炸板数, 最高连板, 最大板块名, 最大板块涨停数], ...]}

用法：
    python fetch_zt_series.py            # 采今天
    python fetch_zt_series.py --backfill 10
"""
import argparse
import datetime
import json
import os
import sys
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "zt_series")
SERIES = os.path.join(OUT, "zt_series.json")

UT = "7eea3edcaed734bea9cbfc24409ed989"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/126.0 Safari/537.36")


# ---------- 收盘门槛：当天 15:05 前不把盘中快照当最终值（2026-12-02 事故） ----------
# 11-30 早盘 80 家 / 收盘 227 家的差异，只靠「今天总是重采」是补不回来的——
# 如果收盘后没有第二次运行，快照就成了最终值。所以干脆不让它在盘中写。
def _bj_now():
    return datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(hours=8)


def _day_final(ds):
    now = _bj_now()
    if str(ds) == now.strftime("%Y%m%d") and (now.hour * 60 + now.minute) < 905:
        return False
    return True


def http_json(url, timeout=20):
    req = urllib.request.Request(url, headers={
        "User-Agent": UA, "Referer": "https://quote.eastmoney.com/"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", "ignore"))


def fetch_pool(kind, date, pages=12, size=100):
    """kind: ZT（涨停池）/ ZB（炸板池）"""
    out = []
    for p in range(pages):
        u = ("https://push2ex.eastmoney.com/getTopic" + kind + "Pool?ut=" + UT
             + f"&dpt=wz.ztzt&Pageindex={p}&pagesize={size}&sort=fbt%3Aasc&date={date}")
        try:
            j = http_json(u)
        except Exception:
            break
        pool = (j.get("data") or {}).get("pool") or []
        if not pool:
            break
        out.extend(pool)
        if len(pool) < size:
            break
        time.sleep(0.25)
    return out


def summarize(zt, zb):
    """从涨停/炸板池算一日的汇总"""
    if not zt:
        return None
    total = len(zt)
    broken = len(zb)
    max_lb = max((x.get("lbc") or 1) for x in zt)
    # 板块集中度
    by = {}
    for x in zt:
        k = x.get("hybk") or "其他"
        by[k] = by.get(k, 0) + 1
    top = max(by.items(), key=lambda kv: kv[1]) if by else ("—", 0)
    return {
        "d": None,               # 由调用方填
        "total": total,
        "broken": broken,
        "maxLb": max_lb,
        "topBoard": top[0],
        "topN": top[1],
    }


def fingerprint(rec):
    """用于识别非交易日回放的重复数据"""
    return f"{rec['total']}|{rec['broken']}|{rec['maxLb']}|{rec['topBoard']}|{rec['topN']}"


def load_series():
    if not os.path.exists(SERIES):
        return {}
    try:
        j = json.load(open(SERIES, encoding="utf-8"))
        return {str(it[0]): it for it in (j.get("items") or []) if it and len(it) >= 6}
    except Exception:
        return {}


def save_series(by_date):
    os.makedirs(OUT, exist_ok=True)
    items = [by_date[k] for k in sorted(by_date)][-250:]   # 保留约一年
    json.dump({"updatedAt": time.strftime("%Y-%m-%d %H:%M:%S"), "items": items},
              open(SERIES, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    return items


def main():
    ap = argparse.ArgumentParser(description="涨停数序列采集（算斜率用）")
    ap.add_argument("--backfill", type=int, default=1, help="往前补几个自然日")
    ap.add_argument("--date")
    a = ap.parse_args()

    if a.date:
        dates = [a.date]
    else:
        base = _bj_now().date()
        dates = [(base - datetime.timedelta(days=i)).strftime("%Y%m%d")
                 for i in range(a.backfill)]

    by_date = load_series()
    before = len(by_date)
    got = dup = empty = 0
    today_str = _bj_now().strftime("%Y%m%d")

    for ds in sorted(dates):
        if not _day_final(ds):
            print(f"  {ds} 还没收盘（北京 15:05 前），不写快照")
            continue
        # ⚠ 今天总是重采：盘中采的数据只是快照（11-30 早盘 80 家 vs 收盘 227 家），
        #   不能当成最终值。历史日期已经有了就跳过，省时间。
        if ds in by_date and ds != today_str:
            continue
        zt = fetch_pool("ZT", ds)
        if not zt:
            empty += 1
            print(f"  {ds}: 无数据（非交易日）")
            continue
        zb = fetch_pool("ZB", ds)
        rec = summarize(zt, zb)
        if not rec:
            empty += 1
            continue
        rec["d"] = ds
        fp = fingerprint(rec)
        # 非交易日会返回最近一个交易日的数据，检查是否和已有记录重复
        dupd = None
        for back in range(1, 5):
            prev = (datetime.datetime.strptime(ds, "%Y%m%d").date()
                    - datetime.timedelta(days=back)).strftime("%Y%m%d")
            if prev in by_date and fingerprint({
                "total": by_date[prev][1], "broken": by_date[prev][2],
                "maxLb": by_date[prev][3], "topBoard": by_date[prev][4],
                "topN": by_date[prev][5]}) == fp:
                dupd = prev
                break
        if dupd:
            dup += 1
            print(f"  {ds}: 与 {dupd} 完全相同（非交易日回放），跳过")
            continue
        by_date[ds] = [ds, rec["total"], rec["broken"], rec["maxLb"],
                       rec["topBoard"], rec["topN"]]
        got += 1
        print(f"  {ds}: 涨停 {rec['total']} · 炸板 {rec['broken']} · "
              f"最高 {rec['maxLb']} 板 · 最大板块 {rec['topBoard']}({rec['topN']})")
        time.sleep(0.3)

    items = save_series(by_date)
    print(f"\n新采 {got} · 跳过 {dup} · 空 {empty} · 累计 {len(items)} 天"
          f"（{'~'.join([items[0][0], items[-1][0]]) if items else '-'}）")

    # 顺便算一下斜率（5 日均值 vs 前 5 日均值）
    if len(items) >= 11:
        tot = [it[1] for it in items]
        last5 = sum(tot[-5:]) / 5
        prev5 = sum(tot[-10:-5]) / 5
        slope = (last5 / prev5 - 1) * 100 if prev5 > 0 else 0
        print(f"  近5日均值 {last5:.0f} · 前5日 {prev5:.0f} · 斜率 {slope:+.1f}%")
    return 0


if __name__ == "__main__":
    sys.exit(main())
