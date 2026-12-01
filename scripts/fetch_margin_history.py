# -*- coding: utf-8 -*-
"""两融历史全量采集器 —— 一次拉 2010 年至今的全部两融数据

数据源（用户给的，实测可用）：
    ① 东财 datacenter-web  RPTA_RZRQ_LSHJ   ← 主源，一次给全量历史
    ② 东财 datacenter      同数据备用主机
    ③ 同花顺 data.10jqka.com.cn/market/rzrq/board/sh/   ← 备用（GBK 表格）

    上交所披露页需要 cookie（403）、深交所 ShowReport 只给单日且只有深市分项，
    硬拼「沪深合计」会造成口径错误 → 不接入。

字段（东财原始名 → 我们的名）：
    DIM_DATE    日期
    RZYE        融资余额（元）
    RZMRE       融资买入额（元）
    RZCHE       融资偿还额（元）
    RZJME       融资净买入（元）
    RQYE        融券余额（元）
    RZRQYE      两融余额（元）
    RZRQYECZ    两融余额差值
    + 3D/5D/10D 的各字段累计值

输出：
    margin_history/margin_history.json
    {updated, source, n, items: [[日期, 融资余额亿, 买入额亿, 偿还额亿, 净买入亿, 两融余额亿], ...]}
    单位统一为「亿元」，按日期升序

用法：
    python fetch_margin_history.py
    python fetch_margin_history.py --merge   # 与已有文件合并（默认就是合并）
"""
import argparse
import json
import os
import re
import sys
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "margin_history")
SERIES = os.path.join(OUT, "margin_history.json")

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/126.0 Safari/537.36")

HOSTS = ["https://datacenter-web.eastmoney.com", "https://datacenter.eastmoney.com"]
REPORT = "RPTA_RZRQ_LSHJ"
PAGE_SIZE = 800          # 实测上限就是 800，再大也只返回 800
MAX_PAGES = 20


def http(u, host, timeout=40, retries=2):
    last = None
    for k in range(retries + 1):
        try:
            req = urllib.request.Request(u, headers={"User-Agent": UA,
                                                    "Referer": "https://data.eastmoney.com/"})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read().decode("utf-8", "ignore")
        except Exception as e:
            last = e
            if k < retries:
                time.sleep(1.5)
    raise last


def fetch_page(host, page):
    u = (f"{host}/api/data/v1/get?reportName={REPORT}&columns=ALL"
         f"&pageSize={PAGE_SIZE}&pageNumber={page}"
         "&sortColumns=DIM_DATE&sortTypes=-1&callback=cb")
    txt = http(u, host)
    m = re.search(r"cb\((.*)\)\s*;?\s*$", txt, re.S)
    if not m:
        return [], 0
    try:
        j = json.loads(m.group(1))
    except Exception:
        return [], 0
    r = j.get("result") or {}
    return (r.get("data") or []), (r.get("pages") or 0)


def yi(v, nd=2):
    """元 → 亿元"""
    if v is None:
        return None
    try:
        return round(float(v) / 1e8, nd)
    except (TypeError, ValueError):
        return None


def main():
    ap = argparse.ArgumentParser(description="两融历史全量采集")
    ap.add_argument("--merge", action="store_true", default=True, help="与已有文件合并（默认开）")
    a = ap.parse_args()

    rows = []
    used_host = None
    pages = 0
    for host in HOSTS:
        try:
            got, pages = fetch_page(host, 1)
            if got:
                used_host = host
                rows.extend(got)
                print(f"主源 {host} · 第 1 页 {len(got)} 条 · 共 {pages} 页", flush=True)
                break
        except Exception as e:
            print(f"  {host} 失败：{type(e).__name__}", flush=True)
    if not used_host:
        print("所有主机都失败，不覆盖已有文件")
        return 1

    for p in range(2, min(pages, MAX_PAGES) + 1):
        try:
            got, _ = fetch_page(used_host, p)
            rows.extend(got)
            print(f"  第 {p} 页 +{len(got)} 条（累计 {len(rows)}）", flush=True)
        except Exception as e:
            print(f"  第 {p} 页失败：{type(e).__name__}", flush=True)
        time.sleep(0.5)

    # 转换成我们的格式
    by_date = {}
    for r in rows:
        d = str(r.get("DIM_DATE") or "")[:10].replace("-", "")
        if len(d) != 8 or not d.isdigit():
            continue
        by_date[d] = [
            d,
            yi(r.get("RZYE")),      # 融资余额
            yi(r.get("RZMRE")),     # 融资买入额
            yi(r.get("RZCHE")),     # 融资偿还额
            yi(r.get("RZJME")),     # 融资净买入
            yi(r.get("RZRQYE")),    # 两融余额
        ]

    # 合并历史（万一某次只拉到一部分）
    if os.path.exists(SERIES):
        try:
            old = json.load(open(SERIES, encoding="utf-8"))
            for it in (old.get("items") or []):
                if it and len(it) >= 6 and it[0] not in by_date:
                    by_date[it[0]] = it
        except Exception:
            pass

    items = [by_date[k] for k in sorted(by_date)]
    if not items:
        print("没解析出数据，不覆盖")
        return 1

    os.makedirs(OUT, exist_ok=True)
    json.dump({
        "updated": time.strftime("%Y-%m-%d %H:%M:%S"),
        "source": f"东财 {REPORT}（{used_host}）",
        "n": len(items),
        "unit": "亿元",
        "fields": ["日期", "融资余额", "融资买入额", "融资偿还额", "融资净买入", "两融余额"],
        "items": items,
    }, open(SERIES, "w", encoding="utf-8"), ensure_ascii=False, indent=0)

    print(f"\n已存 {SERIES}")
    print(f"  {len(items)} 个交易日：{items[0][0]} ~ {items[-1][0]}")
    last = items[-1]
    print(f"  最新 {last[0]}: 融资余额 {last[1]} 亿 · 买入 {last[2]} 亿 · 净买入 {last[4]} 亿")
    return 0


if __name__ == "__main__":
    sys.exit(main())
