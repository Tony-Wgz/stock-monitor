# -*- coding: utf-8 -*-
"""个股主力净额采集（TQLEX）—— 2026-12-14 新增

为什么要这个：
    我们软件以前只能看到「分笔统计」里单只票的大单分布（还要手动输代码），
    全市场每只票的主力净额从来没有。东财 push2 系列被封之后更拿不到。
    TQLEX 的 NLPSE 一次返回全市场 5,219 只的「主力资金净流入额(逐笔买卖)」，
    一个请求就能给全市场每只票一个主力净额。

数据来源：TQLEX  http://tdxhub.icfqs.com:7615/TQLEX
    POST ?Entry=NLPSE:InfoSelectV2   {"message":"YYYYMMDD主力净额 YYYYMMDD涨跌幅","rang":"AG"}

输出：data/mainflow.json
    {"date":"20261214","updatedAt":"...","src":"TQLEX","unit":"亿元","n":5219,
     "items":{"000001":[-1.23,-1.32, ...]}}     # [主力净额(亿), 涨跌幅(%)]

⚠ 口径：TQLEX 的「逐笔买卖」分类，不是东财的「超大单+大单」。
   实测 20261210 全市场加总 +236.97 亿 vs 东财 +230.22 亿，差 2.9%。
   所以这个文件只用于「同一时点横向比较」，不要和历史东财数据混着看。

用法：
    python fetch_mainflow.py               # 取最近交易日
    python fetch_mainflow.py --date 20261211
"""
import argparse
import json
import os
import sys
import time
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "mainflow")
SERIES = os.path.join(OUT, "mainflow.json")

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/126.0 Safari/537.36")
TQLEX = "http://tdxhub.icfqs.com:7615/TQLEX"


def _bj_now():
    import datetime as _dt
    return _dt.datetime.now(_dt.timezone.utc) + _dt.timedelta(hours=8)


def _day_final(ds):
    now = _bj_now()
    if str(ds) == now.strftime("%Y%m%d") and (now.hour * 60 + now.minute) < 905:
        return False
    return True


def _last_trade_day():
    """最近一个工作日（不含今天未收盘的情况由调用方处理）"""
    import datetime as _dt
    now = _bj_now()
    d = now.date() if (now.hour * 60 + now.minute) >= 905 else (now.date() - _dt.timedelta(days=1))
    while d.weekday() >= 5:
        d -= _dt.timedelta(days=1)
    return d.strftime("%Y%m%d")


def fetch(date, timeout=30, retries=2):
    """返回 {code: [主力净额亿, 涨跌幅%]}，失败返回 None"""
    msg = f"{date}主力净额 {date}涨跌幅"
    body = json.dumps({"message": msg, "rang": "AG"}, ensure_ascii=False).encode("utf-8")
    url = TQLEX + "?Entry=" + urllib.parse.quote("NLPSE:InfoSelectV2", safe=":.")
    last = None
    for k in range(retries + 1):
        try:
            req = urllib.request.Request(url, data=body, method="POST", headers={
                "Content-Type": "application/json", "User-Agent": UA})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                j = json.loads(r.read().decode("utf-8", "replace"))
            if not isinstance(j, list) or len(j) < 1000:
                raise ValueError(f"返回 {len(j) if hasattr(j,'__len__') else '?'} 行，不足以覆盖全市场")
            kn = None
            kp = None
            for key in j[0].keys():
                if "净流入额" in key:
                    kn = key
                elif "涨跌幅" in key:
                    kp = key
            if not kn:
                raise ValueError("返回字段里没有「主力净额」")
            # 确认返回的确实是我们问的那一天
            if date not in str(kn):
                raise ValueError(f"返回的日期不是 {date}：{kn}")
            out = {}
            for row in j:
                code = str(row.get("code") or "")
                if len(code) != 6:
                    continue
                try:
                    net = round(float(row.get(kn) or 0) / 1e8, 3)
                except (TypeError, ValueError):
                    continue
                pct = None
                if kp:
                    try:
                        pct = round(float(row.get(kp) or 0), 3)
                    except (TypeError, ValueError):
                        pct = None
                out[code] = [net, pct]
            if len(out) < 1000:
                raise ValueError(f"有效行只有 {len(out)} 条")
            return out
        except Exception as e:
            last = e
            if k < retries:
                time.sleep(2)
    print(f"  TQLEX {date}: 失败 {type(last).__name__} {str(last)[:70]}")
    return None


def main():
    ap = argparse.ArgumentParser(description="个股主力净额（TQLEX）")
    ap.add_argument("--date", help="YYYYMMDD；默认最近一个已收盘的交易日")
    ap.add_argument("--keep", type=int, default=0, help="保留最近 N 个交易日的历史（默认只留最新一天）")
    a = ap.parse_args()

    date = a.date or _last_trade_day()
    if not _day_final(date):
        print(f"  {date} 还没收盘（北京 15:05 前），不写入")
        return 0

    print(f"  采集 {date} 的个股主力净额…")
    got = fetch(date)
    if not got:
        print("  没取到，保持原文件不动")
        return 1

    hist = {}
    if a.keep > 0 and os.path.exists(SERIES):
        try:
            old = json.load(open(SERIES, encoding="utf-8"))
            hist = old.get("history") or {}
        except Exception:
            hist = {}
    if a.keep > 0:
        hist[date] = got

    payload = {
        "date": date,
        "updatedAt": time.strftime("%Y-%m-%d %H:%M:%S"),
        "src": "TQLEX NLPSE 逐笔买卖",
        "unit": "亿元",
        "note": "口径与东财「超大单+大单」不同，实测差约 3%，只用于同一时点横向比较",
        "n": len(got),
        "items": got,
    }
    if a.keep > 0:
        payload["history"] = {k: hist[k] for k in sorted(hist)[-a.keep:]}

    os.makedirs(OUT, exist_ok=True)
    json.dump(payload, open(SERIES, "w", encoding="utf-8"), ensure_ascii=False)
    tot = sum(v[0] for v in got.values())
    top = sorted(got.items(), key=lambda kv: -kv[1][0])[:5]
    bot = sorted(got.items(), key=lambda kv: kv[1][0])[:5]
    print(f"  {date}: {len(got)} 只 · 合计 {tot:+.2f} 亿")
    print(f"    净流入前 5: " + " ".join(f"{c}({v[0]:+.2f})" for c, v in top))
    print(f"    净流出前 5: " + " ".join(f"{c}({v[0]:+.2f})" for c, v in bot))
    print(f"  已存 {SERIES}（{os.path.getsize(SERIES)//1024} KB）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
