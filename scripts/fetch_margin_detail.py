# -*- coding: utf-8 -*-
"""两融明细采集器 —— 市场汇总 + 个股融资净买入排名

为什么做这个：
    我们原有的 fetch_margin.py 只采「余额」，看不出「杠杆资金在买什么」。
    同花顺的两融页多给了两个字段：
        ① 融资买入额      —— 当天杠杆资金有多活跃
        ② 个股融资净买入   —— 杠杆资金在买哪些票（这是新的选股线索）

数据源：
    https://data.10jqka.com.cn/market/rzrq/
    ✅ 服务端渲染，直接抓 HTML 就能解析（实测 2026-12-01）
    ❌ 上交所页面 403、深交所页面 404，官方源反而不如这个好用

输出：
    margin_detail/margin_detail.json
    {
      updated, source,
      market: [[日期, 融资余额亿, 融资买入额亿, 融资融券余额亿], ...],   # 近 ~11 天
      stocks: [[代码, 名称, 融资余额亿, 买入额亿, 偿还额亿, 净买入亿], ...]  # 当日排名
    }

用法：
    python fetch_margin_detail.py
    python fetch_margin_detail.py --pages 3   # 多抓几页个股（默认 1 页 50 只）
"""
import argparse
import json
import os
import re
import sys
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "margin_detail")
SERIES = os.path.join(OUT, "margin_detail.json")

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/126.0 Safari/537.36")
BASE = "https://data.10jqka.com.cn/market/rzrq/"
REF = "https://data.10jqka.com.cn/"


def http(u, timeout=25, retries=2, enc="gbk"):
    last = None
    for k in range(retries + 1):
        try:
            req = urllib.request.Request(u, headers={"User-Agent": UA, "Referer": REF})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read().decode(enc, "ignore")
        except Exception as e:
            last = e
            if k < retries:
                time.sleep(1.5)
    raise last


def cells(row):
    return [re.sub(r"<[^>]+>", "", c).strip()
            for c in re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", row, re.S)]


def to_yi(s):
    """'27.06亿' / '105.96万' / '1.2' → 亿元（float）"""
    s = str(s).strip().replace(",", "")
    if not s or s in ("-", "--"):
        return None
    mult = 1.0
    if "亿" in s:
        s = s.replace("亿", "")
    elif "万" in s:
        s = s.replace("万", "")
        mult = 1e-4
    try:
        return round(float(s) * mult, 4)
    except ValueError:
        return None


def parse_market(html):
    """表1：市场汇总（日期 / 融资余额 / 融资买入额 / 两融余额）"""
    tables = re.findall(r"<table[^>]*>(.*?)</table>", html, re.S)
    if not tables:
        return []
    out = []
    for r in re.findall(r"<tr[^>]*>(.*?)</tr>", tables[0], re.S):
        c = cells(r)
        if not c or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", c[0]):
            continue
        # 列：日期 | 融资余额(沪,深,京,合) | 融资买入额(沪,深,京,合) | 融券余额(4) | 两融余额(4)
        nums = [to_yi(x) for x in c[1:]]
        if len(nums) < 16:
            continue
        out.append([
            c[0].replace("-", ""),
            nums[3],    # 融资余额 合计
            nums[7],    # 融资买入额 合计
            nums[15],   # 两融余额 合计
        ])
    return out


def parse_stocks(html):
    """表2：个股两融排名（代码/名称/融资余额/买入额/偿还额/净买入）"""
    tables = re.findall(r"<table[^>]*>(.*?)</table>", html, re.S)
    if len(tables) < 2:
        return []
    out = []
    for r in re.findall(r"<tr[^>]*>(.*?)</tr>", tables[1], re.S):
        c = cells(r)
        if len(c) < 8:
            continue
        if not re.fullmatch(r"\d{6}", c[1] or ""):
            continue
        out.append([
            c[1],                 # 代码
            c[2],                 # 名称
            to_yi(c[3]),          # 融资余额
            to_yi(c[4]),          # 融资买入额
            to_yi(c[5]),          # 融资偿还额
            to_yi(c[6]),          # 融资净买入
        ])
    return out


def main():
    ap = argparse.ArgumentParser(description="两融明细采集")
    ap.add_argument("--pages", type=int, default=2, help="抓几页个股（每页 50）")
    a = ap.parse_args()

    print("抓同花顺两融页…", flush=True)
    try:
        html = http(BASE)
    except Exception as e:
        print(f"  失败：{type(e).__name__} {str(e)[:60]}")
        return 1
    print(f"  {len(html)} 字节", flush=True)

    market = parse_market(html)
    stocks = parse_stocks(html)
    print(f"  市场汇总 {len(market)} 天 · 个股 {len(stocks)} 只", flush=True)

    # 2026-12-21：最新一天的全市场合计如果比前一天骤降 20% 以上，多半是同花顺当天只更新了部分市场
    #   （2026-12-19 就出现过：12-18 只拿到沪市 11528 亿，页面净买入被算成 -10511 亿）。
    #   这种残缺日不写入；保留旧文件，等下一轮重抓。
    # 2026-12-23 修正：① 同花顺的日期顺序会变（现在新→旧），必须按日期排序后再取最新两天；
    #   ② 只比较「融资余额 / 两融余额」（存量，日间变动小）；「融资买入额」是流量，
    #      单日 -20% 很正常，不能拿它当残缺依据（12-23 就因此误拦了 12-22 的数据）。
    market_by_date = sorted(market, key=lambda x: x[0])
    if len(market_by_date) >= 2:
        last, prev = market_by_date[-1], market_by_date[-2]
        try:
            if ((prev[1] and last[1] and last[1] < prev[1] * 0.8)
                    or (prev[3] and last[3] and last[3] < prev[3] * 0.8)):
                print(f"  ⚠ 最新日 {last[0]} 融资余额/两融余额 {last[1]} / {last[3]}，"
                      f"比前日 {prev[0]} 的 {prev[1]} / {prev[3]} 骤降，疑似只抓到部分市场", flush=True)
                print("  → 本次不覆盖已有文件，等下一轮重抓", flush=True)
                return 0
        except (IndexError, TypeError):
            pass

    # 多页个股（同花顺分页 URL 形如 /market/rzrq/board/all/field/rzjmre/order/desc/page/N/）
    for pg in range(2, a.pages + 1):
        u = (f"https://data.10jqka.com.cn/market/rzrq/board/all/"
             f"field/rzjmre/order/desc/page/{pg}/ajax/1/")
        try:
            sub = http(u)
            more = parse_stocks("<table>" + sub + "</table>" if "<table" not in sub else sub)
            if not more:
                # 兜底：直接按行解析
                more = []
                for r in re.findall(r"<tr[^>]*>(.*?)</tr>", sub, re.S):
                    c = cells(r)
                    if len(c) >= 8 and re.fullmatch(r"\d{6}", c[1] or ""):
                        more.append([c[1], c[2], to_yi(c[3]), to_yi(c[4]), to_yi(c[5]), to_yi(c[6])])
            stocks.extend(more)
            print(f"  第 {pg} 页 +{len(more)} 只", flush=True)
        except Exception as e:
            print(f"  第 {pg} 页失败：{type(e).__name__}", flush=True)
        time.sleep(0.8)

    if not market and not stocks:
        print("什么都没解析出来，不覆盖已有文件")
        return 1

    os.makedirs(OUT, exist_ok=True)
    # 合并历史（Actions 每次是全新环境，不合并会把历史冲掉）
    old = {}
    if os.path.exists(SERIES):
        try:
            j = json.load(open(SERIES, encoding="utf-8"))
            for it in (j.get("market") or []):
                old[it[0]] = it
        except Exception:
            pass
    for it in market:
        old[it[0]] = it
    market_all = [old[k] for k in sorted(old)][-120:]

    # 个股按净买入排序
    stocks = [s for s in stocks if s[5] is not None]
    stocks.sort(key=lambda x: -x[5])

    json.dump({
        "updated": time.strftime("%Y-%m-%d"),
        "source": "同花顺两融数据中心（服务端渲染，直接抓 HTML）",
        "market": market_all,
        "stocks": stocks[:80],
    }, open(SERIES, "w", encoding="utf-8"), ensure_ascii=False, indent=1)

    print(f"\n已存 {SERIES}（市场 {len(market_all)} 天 · 个股 {min(len(stocks), 80)} 只）")
    if market_all:
        last, prev = market_all[-1], (market_all[-2] if len(market_all) >= 2 else None)
        print(f"\n  {last[0]}: 融资余额 {last[1]:.2f} 亿 · 买入额 {last[2]:.2f} 亿")
        if prev and prev[1] and last[1]:
            print(f"  相比 {prev[0]}: 融资余额 {last[1]-prev[1]:+.2f} 亿（净买入）")
    if stocks:
        print("\n  融资净买入 TOP 10：")
        for s in stocks[:10]:
            print(f"    {s[0]} {s[1]:<8} {s[5]:>+8.2f} 亿   余额 {s[2]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
