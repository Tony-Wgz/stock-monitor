# -*- coding: utf-8 -*-
"""产业资本增减持比率（纯标准库）

为什么做这个：Lab98 证明「近 20 日净增持 ÷ 近 20 日成交额」在熊市里是正信号
（增持多 → T+20 中位 +1.05%/56%，增持少 +0.37%/52%），在震荡市里是反向信号
（增持多 −0.23%/49%，增持少 +2.02%/62%）。原文声称的 −0.707 是水平值伪相关。

输出写进 data/market.json 的 holdchange 字段：
    { "date": "20261204", "net20": 12.3, "amt20": 38000.5, "bp": 0.32, "days": 20 }
    net20 = 近 20 日净增持（亿元）  amt20 = 近 20 日成交额（亿元）  bp = net20/amt20×1e4

注意：用「公告日」聚合，不用变动截止日 —— 避免未来函数。
"""
import json
import os
import sys
import time
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, "..", "data")
DC = "https://datacenter-web.eastmoney.com/api/data/v1/get"


def http_json(url, tries=3):
    last = None
    for k in range(tries):
        try:
            req = urllib.request.Request(url, headers={
                "User-Agent": "Mozilla/5.0", "Referer": "https://data.eastmoney.com/"})
            return json.loads(urllib.request.urlopen(req, timeout=25).read().decode("utf-8"))
        except Exception as e:
            last = e
            time.sleep(1.5 * (k + 1))
    raise last


def fetch_recent(since):
    """拉 since 之后的增减持公告，返回 {公告日: 净增持万元}"""
    out = {}
    page = 1
    total = None
    while True:
        params = {
            "reportName": "RPT_SHARE_HOLDER_INCREASE",
            "columns": "NOTICE_DATE,CHANGE_NUM_SYMBOL,TRADE_AVERAGE_PRICE",
            "filter": f"(NOTICE_DATE>='{since}')",
            "pageNumber": page, "pageSize": 500,
            "sortColumns": "NOTICE_DATE", "sortTypes": -1,
        }
        j = http_json(DC + "?" + urllib.parse.urlencode(params))
        res = j.get("result") or {}
        if total is None:
            total = res.get("count") or 0
        rows = res.get("data") or []
        if not rows:
            break
        for r in rows:
            d = (r.get("NOTICE_DATE") or "")[:10].replace("-", "")
            num = r.get("CHANGE_NUM_SYMBOL")
            px = r.get("TRADE_AVERAGE_PRICE")
            if not d or num is None or not px:
                continue
            out[d] = out.get(d, 0.0) + float(num) * float(px)   # 万元
        page += 1
        if page * 500 > total + 500:
            break
        time.sleep(0.15)
    return out


def main():
    # 优先读 scripts/market/market_series.json（CI 里 restore 后就在这，早于 collect）
    cands = [os.path.join(HERE, "market", "market_series.json"),
             os.path.join(DATA, "market.json")]
    mpath = next((p for p in cands if os.path.exists(p)), None)
    if not mpath:
        print("找不到市场序列（market_series.json / data/market.json），跳过")
        return 1
    print("读取", mpath)
    m = json.load(open(mpath, encoding="utf-8"))
    items = m.get("items") or []
    if len(items) < 21:
        print("市场序列不足 21 天")
        return 1

    last20 = items[-20:]
    dates = [str(x[0]) for x in last20]
    amt20 = sum(float(x[1] or 0) for x in last20)
    first = dates[0]
    since = f"{first[:4]}-{first[4:6]}-{first[6:]}"

    print(f"近 20 日：{dates[0]} ~ {dates[-1]} · 成交额 {amt20:,.0f} 亿")
    hc = fetch_recent(since)
    print(f"增减持公告日 {len(hc)} 天（自 {since}）")

    # 公告日对齐到 >= 该日的第一个交易日
    def to_trade(dstr):
        di = int(dstr)
        for d in dates:
            if int(d) >= di:
                return d
        return None

    net = 0.0
    for d, v in hc.items():
        td = to_trade(d)
        if td:
            net += v
    net_yi = net / 1e4
    bp = (net_yi / amt20 * 1e4) if amt20 > 0 else None
    print(f"净增持 {net_yi:+,.1f} 亿 · 比率 {bp:+.2f} bp")

    out = {"date": dates[-1], "net20": round(net_yi, 2), "amt20": round(amt20, 1),
           "bp": round(bp, 3) if bp is not None else None, "days": len(last20)}
    odir = os.path.join(HERE, "holdchange")
    os.makedirs(odir, exist_ok=True)
    json.dump(out, open(os.path.join(odir, "holdchange.json"), "w", encoding="utf-8"),
              ensure_ascii=False)
    print("已写 scripts/holdchange/holdchange.json:", out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
