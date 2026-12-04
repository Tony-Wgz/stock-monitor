# -*- coding: utf-8 -*-
"""市场广度采集器（纯标准库）

目的：给「牛熊判定（方案A）」提供两个全市场口径的指标
    ① 站上 250 日线的个股占比（breadth250）—— 防「权重拉指数」骗信号
    ② 60 日新高 / 新低家数（nh / nl）—— 动量验证

为什么这么做：
    浏览器里算不动（5000 只 × 250 根 K 线）。
    所以把「每只股票最近 260 个收盘价」存成状态文件，
    每天只用东财全市场快照追加一天，再算 MA250 与 60 日高低点。

输入：breadth/breadth_state.json.gz（种子由本地通达信数据生成）
输出：breadth/breadth_today.json   → 由 workflow 合并进 data/market.json
      breadth/breadth_state.json.gz（追加后回写）
"""
import gzip
import json
import os
import sys
import time
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
STATE = os.path.join(HERE, "breadth", "breadth_state.json.gz")
OUT = os.path.join(HERE, "breadth", "breadth_today.json")
DC = "https://datacenter-web.eastmoney.com/api/data/v1/get"
NEED = 260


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


def fetch_snapshot():
    """东财全市场快照：代码 + 收盘价 + 交易日"""
    base = (DC + "?reportName=RPT_DMSK_TS_STOCKNEW"
            "&columns=SECURITY_CODE,CLOSE_PRICE,TRADE_DATE"
            "&pageSize=500&sortColumns=SECURITY_CODE&sortTypes=1&pageNumber=")
    first = http_json(base + "1")
    r0 = (first.get("result") or {})
    pages = r0.get("pages") or 1
    rows = list(r0.get("data") or [])
    for p in range(2, pages + 1):
        try:
            rows.extend(((http_json(base + str(p)).get("result") or {}).get("data") or []))
        except Exception:
            pass
        time.sleep(0.25)
    out = {}
    day = None
    for r in rows:
        code = r.get("SECURITY_CODE")
        px = r.get("CLOSE_PRICE")
        td = (r.get("TRADE_DATE") or "")[:10].replace("-", "")
        if not code or not px:
            continue
        # 只留 A 股主板/创业/科创（排除北交所与基金）
        if not code.startswith(("600", "601", "603", "605", "000", "001", "002", "003", "300", "301", "688")):
            continue
        out[code] = round(float(px), 2)
        if td:
            day = td
    return out, day


def main():
    if not os.path.exists(STATE):
        print("缺少 breadth_state.json.gz，先放种子文件")
        return 1
    st = json.loads(gzip.decompress(open(STATE, "rb").read()).decode("utf-8"))
    codes = st["codes"]
    closes = st["closes"]
    last_day = (st.get("dates") or [""])[-1]

    snap, day = fetch_snapshot()
    print(f"快照 {len(snap)} 只 · 日期 {day} · 状态末三天 {last_day}")
    if not day:
        print("拿不到交易日，退出")
        return 1

    idx = {c: i for i, c in enumerate(codes)}
    appended = 0
    if day > last_day:
        for code, px in snap.items():
            i = idx.get(code)
            if i is None:
                # 新股：补 260 个该价格会造出假 K 线，直接不收
                continue
            arr = closes[i]
            arr.append(px)
            if len(arr) > NEED:
                del arr[0:len(arr) - NEED]
            appended += 1
        st["dates"].append(day)
        if len(st["dates"]) > NEED:
            st["dates"] = st["dates"][-NEED:]
        print(f"追加 {appended} 只 · 新日期 {day}")
    else:
        # 同一天重跑：用快照刷新最后一天的价格，不追加
        for code, px in snap.items():
            i = idx.get(code)
            if i is not None and closes[i]:
                closes[i][-1] = px
        print(f"日期未前进（{day}），只刷新当天价格 {len(snap)} 只")

    # 计算广度
    above = tot = 0
    nh = nl = 0
    for arr in closes:
        if len(arr) < 250:
            continue
        ma250 = sum(arr[-250:]) / 250
        tot += 1
        if arr[-1] > ma250:
            above += 1
        if len(arr) >= 60:
            w = arr[-60:]
            if arr[-1] >= max(w):
                nh += 1
            if arr[-1] <= min(w):
                nl += 1
    breadth = round(above / tot * 100, 1) if tot else None
    ratio = round((nh + 1) / (nl + 1), 2) if tot else None
    print(f"站上250日线 {above}/{tot} = {breadth}% · 60日新高 {nh} / 新低 {nl} · 比值 {ratio}")

    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    json.dump({"date": day, "breadth250": breadth, "nh": nh, "nl": nl, "nhnl": ratio},
              open(OUT, "w", encoding="utf-8"), ensure_ascii=False)
    open(STATE, "wb").write(gzip.compress(
        json.dumps(st, separators=(",", ":"), ensure_ascii=False).encode("utf-8"), 6))
    print("已写 breadth_today.json 与状态文件")
    return 0


if __name__ == "__main__":
    sys.exit(main())
