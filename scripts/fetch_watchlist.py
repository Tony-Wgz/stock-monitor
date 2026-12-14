# -*- coding: utf-8 -*-
"""每日候选池筛选器 —— 找「资金刚流入 + 涨幅还不大」的票

筛选逻辑（三个可量化维度，替代模糊的「有潜力」）：
    ① 资金流入明显：净主动强度 > 8% 且 净额 > 0.2 亿
       强度 = (外盘 - 内盘) / (外盘 + 内盘)，衡量主动买占优程度
    ② 涨幅不大：当日 0~5%（不涨停）+ 近 20 日 < 15%（没涨完）
    ③ 流入不久：近 5 日量比 1.1~2.5（刚开始放量）+ 5 日涨幅 > 20 日涨幅

⚠ 重要：这套阈值是「直觉拼出来的」，没有经过回测验证。
   第一个月只记录不操作，攒够数据后回测，再决定是否使用。

输出：watchlist/watchlist.json
    {items: [{d, code, name, pct, strength, net, r5, r20, vr, board}]}

用法：
    python fetch_watchlist.py            # 当日
    python fetch_watchlist.py --min-str 10 --min-net 0.3
"""
import argparse
import json
import re
import os
import sys
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "watchlist")
SERIES = os.path.join(OUT, "watchlist.json")

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/126.0 Safari/537.36")


# ---------- 收盘门槛：当天 15:05 前不把盘中结果当最终选股（2026-12-02 事故） ----------
def _bj_now():
    import datetime as _dt
    return _dt.datetime.now(_dt.timezone.utc) + _dt.timedelta(hours=8)


def _day_final(ds):
    now = _bj_now()
    if str(ds) == now.strftime("%Y%m%d") and (now.hour * 60 + now.minute) < 905:
        return False
    return True

# 固定跟踪：用户点名要看的标的，每天记录表现，用来验证「推荐到底对不对」。
# 2026-11-30 加入：商业航天三只 + 卫星 ETF。
PINNED = {
    "600879": "航天电子",
    "000547": "航天发展",
    "000901": "航天科技",
    "563230": "卫星ETF",
}


def http(u, timeout=20, ref="https://gu.qq.com/", enc="gbk", retries=2):
    last = None
    for k in range(retries + 1):
        try:
            req = urllib.request.Request(u, headers={"User-Agent": UA, "Referer": ref})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read().decode(enc, "ignore")
        except Exception as e:
            last = e
            if k < retries:
                time.sleep(1.0)
    raise last


def px(code):
    """5 开头是沪市 ETF（512480/563230 等），别误判成深市"""
    return ("sh" if code.startswith(("5", "6", "9")) else "sz") + code


def universe():
    """全市场代码：走 datacenter-web（和 push2 不同域名，限流策略不同）

    ⚠ push2 的 clist 接口在本机和 Actions 里都被封（RemoteDisconnected），
      但 datacenter-web 稳定可用。软件里 dcUniverse 用的也是这个。
    """
    out = []
    for page in range(1, 13):
        u = ("https://datacenter-web.eastmoney.com/api/data/v1/get?"
             "reportName=RPT_DMSK_TS_STOCKNEW&columns=SECURITY_CODE"
             f"&pageSize=500&pageNumber={page}"
             "&sortColumns=SECURITY_CODE&sortTypes=1&callback=cb")
        try:
            txt = http(u, ref="https://data.eastmoney.com/", enc="utf-8")
        except Exception as e:
            print(f"  datacenter 第 {page} 页失败：{type(e).__name__}")
            break
        m = re.search(r"cb\((.*)\)\s*;?\s*$", txt, re.S)
        if not m:
            print(f"  datacenter 第 {page} 页解析失败")
            break
        try:
            j = json.loads(m.group(1))
        except Exception:
            break
        rows = (j.get("result") or {}).get("data") or []
        for r in rows:
            c = str(r.get("SECURITY_CODE") or "")
            if len(c) == 6 and c.isdigit():
                out.append(c)
        if len(rows) < 500:
            break
        time.sleep(0.2)
    if len(out) > 3000:
        print(f"  全市场 {len(out)} 只（datacenter）")
        return out
    print(f"  只拿到 {len(out)} 只，不够")
    return []


def quotes(codes, batch=200):
    """批量拉腾讯行情，返回 {code: {...}}"""
    out = {}
    for i in range(0, len(codes), batch):
        part = codes[i:i + batch]
        u = "https://qt.gtimg.cn/q=" + ",".join(px(c) for c in part)
        try:
            raw = http(u)
        except Exception:
            continue
        for line in raw.strip().split("\n"):
            if '="' not in line:
                continue
            f = line.split('"')[1].split("~")
            if len(f) < 40:
                continue
            try:
                outc = float(f[7] or 0)
                inn = float(f[8] or 0)
                amt = float(f[37] or 0) / 1e4      # 万元 → 亿元
                pct = float(f[32])
                last_price = float(f[3] or 0)      # 信号台账的「买入价」
            except (TypeError, ValueError):
                continue
            tot = outc + inn
            if tot <= 0 or amt <= 0:
                continue
            out[f[2]] = {
                "name": f[1], "pct": pct, "amt": amt,
                "out": outc, "inn": inn,
                "strength": (outc - inn) / tot * 100,
                "net": amt * (outc - inn) / tot,
                "price": last_price,
                # 2026-12-14：腾讯行情自带时间戳（f[30] 如 20261214150000）。
                # 周六本地补采时它返回的是周五的数据，脚本却按"今天"写进历史 ——
                # watchlist.json 里就多了一条 20261212（周六）的假记录。
                "d": str(f[30])[:8] if len(f) > 30 else "",
            }
        time.sleep(0.25)
    return out


def daily(code, n=60):
    """拉日 K，返回 [(close, vol)]。腾讯优先，新浪兜底。

    ⚠ 2026-11-30 起腾讯的 web.ifzq 间歇性返回 501（Not Implemented），
      同一天里连续几次成功几次 501。所以必须有备胎，否则候选池整个失效
      （当天就出现过「初筛 122 只，二筛 0 只」——日K全拿不到）。
    """
    # 1) 腾讯（前复权）
    try:
        u = (f"https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?"
             f"param={px(code)},day,,,{n},qfq")
        j = json.loads(http(u, enc="utf-8"))
        d = (j.get("data") or {}).get(px(code)) or {}
        rows = d.get("qfqday") or d.get("day") or []
        out = [(float(r[2]), float(r[5])) for r in rows if len(r) >= 6]
        if len(out) >= 25:
            return out
    except Exception:
        pass
    # 2) 新浪兜底（不复权，但 20 日内的涨幅/量比够用）
    try:
        u = ("http://money.finance.sina.com.cn/quotes_service/api/json_v2.php/"
             f"CN_MarketData.getKLineData?symbol={px(code)}&scale=240&ma=no&datalen={n}")
        arr = json.loads(http(u, ref="https://finance.sina.com.cn/", enc="utf-8"))
        return [(float(x["close"]), float(x["volume"])) for x in arr if x.get("close")]
    except Exception:
        return []


def metrics(rows):
    """5/20 日涨幅 + 量比"""
    if len(rows) < 25:
        return None
    cl = [r[0] for r in rows]
    vol = [r[1] for r in rows]
    n = len(cl)
    r5 = (cl[-1] / cl[-6] - 1) * 100 if n > 6 else None
    r20 = (cl[-1] / cl[-21] - 1) * 100 if n > 21 else None
    v5 = sum(vol[-5:]) / 5
    v20 = sum(vol[-25:-5]) / 20 if n >= 25 else 0
    vr = (v5 / v20) if v20 > 0 else None
    return {"r5": r5, "r20": r20, "vr": vr}


def main():
    ap = argparse.ArgumentParser(description="每日候选池筛选")
    ap.add_argument("--min-str", type=float, default=8.0, help="净主动强度下限 %%")
    ap.add_argument("--min-net", type=float, default=0.2, help="净额下限（亿）")
    ap.add_argument("--max-pct", type=float, default=5.0, help="当日涨幅上限 %%")
    ap.add_argument("--max-r20", type=float, default=15.0, help="20日涨幅上限 %%")
    ap.add_argument("--min-vr", type=float, default=1.1, help="5/20量能下限（近5日均量÷再往前20日均量）")
    ap.add_argument("--max-vr", type=float, default=2.5, help="5/20量能上限")
    ap.add_argument("--limit", type=int, default=40, help="进入日K复核的最大只数")
    a = ap.parse_args()

    print("拉全市场代码…", flush=True)
    codes = universe()
    if not codes:
        return 1

    print(f"拉行情（{len(codes)} 只，约 25 批）…", flush=True)
    q = quotes(codes)
    print(f"  拿到 {len(q)} 只行情\n", flush=True)

    # ① 初筛：强度 + 净额 + 当日涨幅
    stage1 = []
    for c, d in q.items():
        if not (0 < d["pct"] <= a.max_pct):
            continue
        if d["strength"] < a.min_str:
            continue
        if d["net"] < a.min_net:
            continue
        if any(w in str(d["name"]) for w in ("ST", "退", "*")):
            continue
        stage1.append((c, d))
    stage1.sort(key=lambda x: -x[1]["strength"])
    print(f"初筛（强度>{a.min_str}% 净额>{a.min_net}亿 涨幅0~{a.max_pct}%）：{len(stage1)} 只")

    if not stage1:
        print("没有候选")
        return 0

    # ② 对前 N 只拉日K，算涨幅和量比
    print(f"对前 {min(a.limit, len(stage1))} 只拉日K复核…", flush=True)
    picked = []
    for c, d in stage1[:a.limit]:
        rows = daily(c)
        m = metrics(rows)
        if not m:
            continue
        if m["r20"] is None or m["r20"] > a.max_r20:
            continue
        if m["vr"] is None or not (a.min_vr <= m["vr"] <= a.max_vr):
            continue
        picked.append({
            "code": c, "name": d["name"], "pct": round(d["pct"], 2),
            "strength": round(d["strength"], 2), "net": round(d["net"], 2),
            "amt": round(d["amt"], 2),
            "price": round(d.get("price") or 0, 2),
            "r5": round(m["r5"], 2) if m["r5"] is not None else None,
            "r20": round(m["r20"], 2) if m["r20"] is not None else None,
            "vr": round(m["vr"], 2) if m["vr"] is not None else None,
        })
        time.sleep(0.15)

    # 固定跟踪：不问条件，每天都记
    pinned_rows = []
    try:
        pq = quotes(list(PINNED.keys()))
        for code, nm in PINNED.items():
            d = pq.get(code)
            if not d:
                continue
            rows = daily(code, n=30)
            m = None
            if rows and len(rows) >= 6:
                cl = [r[0] for r in rows]
                m = {"r5": (cl[-1] / cl[-6] - 1) * 100 if len(cl) > 6 else None,
                     "r20": (cl[-1] / cl[-21] - 1) * 100 if len(cl) > 21 else None}
            pinned_rows.append({
                "code": code, "name": nm, "pct": round(d["pct"], 2),
                "strength": round(d["strength"], 2), "net": round(d["net"], 2),
                "amt": round(d["amt"], 2),
                "r5": round(m["r5"], 2) if (m and m.get("r5") is not None) else None,
                "r20": round(m["r20"], 2) if (m and m.get("r20") is not None) else None,
            })
            time.sleep(0.15)
        print(f"固定跟踪 {len(pinned_rows)} 只：")
        for x in pinned_rows:
            print(f"  {x['code']:<8}{x['name']:<10}{x['pct']:>+7.2f}%"
                  f"{x['strength']:>+8.1f}%{(x['r5'] or 0):>+8.1f}%{(x['r20'] or 0):>+8.1f}%")
    except Exception as e:
        print(f"  固定跟踪失败：{type(e).__name__}")

    picked.sort(key=lambda x: -x["strength"])
    print(f"二筛（20日涨<{a.max_r20}% 量比{a.min_vr}~{a.max_vr}）：{len(picked)} 只\n")

    today = _bj_now().strftime("%Y%m%d")
    # 2026-12-14：行情日期必须等于今天，否则说明当前不是交易日（周末/节假日），
    # 腾讯返回的是上一个交易日的快照 —— 不能拿它当"今天的候选池"写进历史。
    qdates = {v.get("d") for v in q.values() if v.get("d")}
    if q and today not in qdates:
        print(f"  行情日期 {sorted(qdates)[-3:]} 不是今天 {today}（非交易日或尚未开盘）→ 不写入候选池")
        return 0
    if not _day_final(today):
        print(f"  今天（{today}）还没收盘（北京 15:05 前），候选池不写入，等收盘后再采")
        return 0
    os.makedirs(OUT, exist_ok=True)
    hist = {}
    if os.path.exists(SERIES):
        try:
            old = json.load(open(SERIES, encoding="utf-8"))
            for it in (old.get("items") or []):
                hist[it.get("d")] = it
        except Exception:
            pass
    hist[today] = {"d": today, "picks": picked, "pinned": pinned_rows}
    keep = [hist[k] for k in sorted(hist)][-120:]
    json.dump({"updatedAt": time.strftime("%Y-%m-%d"),
               "rule": {"minStr": a.min_str, "minNet": a.min_net, "maxPct": a.max_pct,
                        "maxR20": a.max_r20, "minVr": a.min_vr, "maxVr": a.max_vr},
               "items": keep},
              open(SERIES, "w", encoding="utf-8"), ensure_ascii=False, indent=1)

    if picked:
        print(f"  {'代码':<8}{'名称':<10}{'当日':>8}{'强度':>9}{'净额':>9}{'5日':>8}{'20日':>8}{'量比':>7}")
        for x in picked:
            print(f"  {x['code']:<8}{x['name']:<10}{x['pct']:>+7.2f}%{x['strength']:>+8.1f}%"
                  f"{x['net']:>+8.2f}亿{(x['r5'] or 0):>+7.1f}%{(x['r20'] or 0):>+7.1f}%{(x['vr'] or 0):>7.2f}")
    else:
        print("  今日无符合条件的标的")
    print(f"\n已存 {SERIES}（累计 {len(keep)} 天）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
